"""Read-only archive dashboard queries. No upstream calls and no payload scans."""

from __future__ import annotations

import copy
import json
import math
import re
import sqlite3
import stat
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

_CACHE: OrderedDict[tuple[Any, ...], tuple[float, dict[str, Any]]] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_MAX_ENTRIES: int = 32

_VISION_AGG_TTL_SECONDS: float = 15.0
_VISION_CACHE_MAX_ENTRIES: int = 32
_VISION_MAX_REFRESH_WORKERS: int = 4
_VISION_CACHE: OrderedDict[tuple[Any, ...], _VisionCacheEntry] = OrderedDict()
_VISION_INFLIGHT: dict[tuple[Any, ...], _VisionInflight] = {}
_VISION_BG_ACTIVE: int = 0
_VISION_CACHE_LOCK = threading.Lock()
STATUSES = ("none", "complete", "failed", "skipped_unsupported")

FLOOR_PLAN_FEATURES: tuple[str, ...] = (
    "has_balcony",
    "has_garden",
    "has_terrace",
    "has_study",
    "is_ground_shop",
    "has_walk_in_closet",
    "has_storage_room",
    "has_dining_room",
    "has_open_kitchen",
    "is_duplex",
    "has_basement",
    "has_rooftop",
    "is_street_facing",
    "has_garage",
    "is_warehouse",
    "is_photo_not_plan",
    "rooms_conflict",
    "use_conflict",
)

PHOTO_FEATURES: tuple[str, ...] = (
    "has_smart_toilet",
    "has_wet_dry_separation",
    "has_bright_bathroom",
    "has_bright_kitchen",
    "has_washing_machine",
    "has_fridge",
    "has_floor_to_ceiling_window",
    "has_bathtub",
    "has_bay_window",
    "has_range_hood",
    "has_water_heater",
    "has_wall_boiler",
    "shop_is_street_level",
    "shop_suitable_catering",
    "office_has_workstations",
    "office_has_meeting_room",
    "warehouse_high_ceiling",
    "warehouse_has_roll_door",
)


def _monotonic() -> float:
    return time.monotonic()


def _utc_now() -> datetime:
    return datetime.now(UTC)


def timestamp() -> str:
    return _utc_now().isoformat()


def age_seconds(value: str | None) -> float | None:
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None
        if moment is None or moment.tzinfo is None:
            return None
        return (_utc_now() - moment).total_seconds()
    except (ValueError, TypeError, AttributeError):
        return None


@contextmanager
def readonly(path: str):
    target = Path(path)
    if not target.is_file():
        yield None
        return
    # URI read-only mode never creates a missing database or applies migrations.
    conn = sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA cache_size=-16000")
        yield conn
    finally:
        conn.close()


def _db_stat(path: Path) -> tuple[tuple[int, int], int] | None:
    """Return ((st_dev, st_ino), st_size) for an existing regular DB file, else None."""
    try:
        st = path.stat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return ((st.st_dev, st.st_ino), st.st_size)


def archive_snapshot(path: str, ttl_days: int) -> dict[str, Any]:
    target = Path(path)
    resolved_path = str(target.resolve())
    ident_stat = _db_stat(target)
    key = (resolved_path, ttl_days, ident_stat[0] if ident_stat else None)
    with _CACHE_LOCK:
        if ident_stat is None:
            stale_keys = [k for k in _CACHE if k[0] == resolved_path and k[1] == ttl_days]
            for stale_key in stale_keys:
                _CACHE.pop(stale_key, None)
        else:
            entry = _CACHE.get(key)
            if entry and _monotonic() - entry[0] < 5:
                _CACHE.move_to_end(key)
                return entry[1]
    now = _utc_now()
    cutoff = (now - timedelta(days=ttl_days)).isoformat()
    fields = {
        "total": "COUNT(*)",
        "active": "SUM(is_active = 1)",
        "complete": "SUM(detail_status = 'complete')",
        "pending": "SUM(detail_status = 'none')",
        "failed": "SUM(detail_status = 'failed')",
        "skipped": "SUM(detail_status = 'skipped_unsupported')",
        "active_pending": "SUM(is_active = 1 AND detail_status = 'none')",
        "active_failed": "SUM(is_active = 1 AND detail_status = 'failed')",
        "active_skipped": "SUM(is_active = 1 AND detail_status = 'skipped_unsupported')",
        "active_unknown": "SUM(is_active = 1 AND detail_status NOT IN ('none','complete','failed','skipped_unsupported'))",
    }
    fresh = "(julianday(detail_captured_at) > julianday(:cutoff) AND julianday(detail_captured_at) <= julianday(:now))"
    fields["active_fresh"] = "SUM(is_active = 1 AND detail_status = 'complete' AND " + fresh + ")"
    fields["active_stale"] = (
        "SUM(is_active = 1 AND detail_status = 'complete' AND NOT COALESCE(" + fresh + ", 0))"
    )
    select = ", ".join(f"COALESCE({sql}, 0) AS {name}" for name, sql in fields.items())
    result: dict[str, Any] = {
        "available": False,
        "reason": "source_db_missing",
        "computed_at": now.isoformat(),
        "ttl_days": ttl_days,
        "totals": None,
        "districts": [],
        "history": [],
        "last_progress_at": None,
        "last_success_at": None,
        "coverage_note": "旧归档未记录完整行政区轮次；不依据入库数量或价格分片推断扫描完成。",
    }
    with readonly(path) as conn:
        if conn is None:
            return result
        # All figures in this response use one SQLite read transaction.
        conn.execute("BEGIN")
        rows = conn.execute(
            "SELECT district_id, "
            + select
            + ", MAX(CASE WHEN detail_status = 'complete' THEN detail_captured_at END) AS last_success_at FROM listing_current GROUP BY district_id",
            {"cutoff": cutoff, "now": now.isoformat()},
        ).fetchall()
        districts = [{**dict(row), "inactive": row["total"] - row["active"]} for row in rows]
        totals = {name: sum(row[name] for row in districts) for name in fields}
        totals["inactive"] = totals["total"] - totals["active"]
        cursor = conn.execute("SELECT updated_at FROM district_cursor WHERE id = 1").fetchone()
        success = max(
            (row["last_success_at"] for row in districts if row["last_success_at"]), default=None
        )
        history = [
            dict(row)
            for row in conn.execute(
                "SELECT local_date, request_count, detail_count FROM daily_counters ORDER BY local_date DESC LIMIT 7"
            ).fetchall()
        ][::-1]
        result.update(
            available=True,
            reason=None,
            totals=totals,
            districts=districts,
            last_progress_at=cursor[0] if cursor else None,
            last_success_at=success,
            history=history,
        )
    end_stat = _db_stat(target)
    if end_stat is not None and ident_stat is not None and end_stat[0] == ident_stat[0]:
        with _CACHE_LOCK:
            stale_keys = [
                k for k in _CACHE if k[0] == resolved_path and k[1] == ttl_days and k != key
            ]
            for stale_key in stale_keys:
                _CACHE.pop(stale_key, None)
            _CACHE[key] = (_monotonic(), result)
            _CACHE.move_to_end(key)
            while len(_CACHE) > _CACHE_MAX_ENTRIES:
                _CACHE.popitem(last=False)
    return result


def activity(
    status: dict[str, Any], snapshot: dict[str, Any], max_pause: float = 360
) -> dict[str, Any]:
    counts = status.get("counters") or {}
    reason = None
    if not status.get("enabled"):
        reason = "disabled"
    elif (
        status.get("daily_request_cap", 0) > 0
        and counts.get("request_count", 0) >= status["daily_request_cap"]
    ):
        reason = "request_cap"
    elif not status.get("within_window"):
        reason = "outside_window"
    elif status.get("connection_state") not in ("ready", "expiring"):
        reason = "auth_required"
    elif not status.get("running"):
        reason = "thread_stopped"
    cursor = status.get("cursor") or {}
    progress_age = age_seconds(snapshot.get("last_progress_at"))
    threshold = max(900, max_pause + 180)
    if reason:
        state = (
            "inactive"
            if reason == "disabled"
            else "waiting"
            if reason in ("outside_window", "request_cap")
            else "attention"
        )
    elif progress_age is None or progress_age < -30:
        state = "unknown"
    elif progress_age > threshold:
        state, reason = "attention", "no_recent_progress"
    else:
        state = "alive_with_recent_progress"
    detail_cap = status.get("daily_detail_cap", 0)
    detail_capped = detail_cap > 0 and counts.get("detail_count", 0) >= detail_cap
    return {
        "state": state,
        "reason": reason,
        "thread_alive": bool(status.get("running")),
        "last_progress_at": snapshot.get("last_progress_at"),
        "last_success_at": snapshot.get("last_success_at"),
        "progress_age_seconds": progress_age,
        "stale_after_seconds": threshold,
        "current_action": "list_scan"
        if detail_capped or not cursor.get("pending_detail_count")
        else "detail_backfill",
        "detail_cap_reached": detail_capped,
        "note": "线程存活与业务进展分别判断；限速及短暂休息不会立即判为停滞。",
    }


def issues(
    path: str, *, status: str, district_id: str | None, page: int, page_size: int
) -> dict[str, Any]:
    with readonly(path) as conn:
        if conn is None:
            return {
                "available": False,
                "items": [],
                "total": None,
                "page": page,
                "page_size": page_size,
            }
        where = "detail_status = ?"
        params: list[Any] = [status]
        if district_id:
            where += " AND district_id = ?"
            params.append(district_id)
        conn.execute("BEGIN")
        total = conn.execute(
            "SELECT COUNT(*) FROM listing_current WHERE " + where, params
        ).fetchone()[0]
        # Source detail status and its capture time are authoritative. Never return
        # raw upstream errors/stack traces. crawl_log IDs can be correlated privately.
        rows = conn.execute(
            "SELECT listing_id, district_id, community, detail_status, detail_captured_at, is_active "
            "FROM listing_current WHERE "
            + where
            + " ORDER BY detail_captured_at DESC, listing_id LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
        items = []
        has_index = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_crawl_log_listing_id'"
        ).fetchone()
        for row in rows:
            item = dict(row)
            log = (
                conn.execute(
                    "SELECT id, note, requested_at FROM crawl_log WHERE listing_id = ? "
                    "AND status IN ('error','skipped') ORDER BY id DESC LIMIT 1",
                    (row["listing_id"],),
                ).fetchone()
                if has_index
                else None
            )
            code = log["note"] if log else None
            # Uppercase fixed codes only; messages, URLs and tokens are not exposed.
            code = (
                code
                if isinstance(code, str)
                and re.fullmatch(r"(?:CRM_|UPSTREAM_)[A-Z0-9_]{1,64}", code)
                else None
            )
            item.update(
                error_code=code
                or ("UNSUPPORTED_TYPE" if status == "skipped_unsupported" else "DETAIL_FAILED"),
                summary="类型暂不支持"
                if status == "skipped_unsupported"
                else "详情处理失败；可按关联日志编号排查",
                log_id=log["id"] if log else None,
                attempted_at=log["requested_at"] if log else row["detail_captured_at"],
            )
            items.append(item)
        return {
            "available": True,
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }


def _read_sidecar(path: Path) -> dict[str, Any] | None:
    try:
        if path.is_file() and path.stat().st_size <= 16384:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            return parsed if isinstance(parsed, dict) else None
    except (OSError, ValueError):
        pass
    return None


def _read_meta_dict(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT value FROM archive_vision_meta WHERE key = ?", (key,)).fetchone()
    if not row:
        return None
    try:
        parsed = json.loads(row[0])
        return parsed if isinstance(parsed, dict) else None
    except (TypeError, ValueError):
        return None


def _worker_liveness(
    heartbeat: dict[str, Any] | None, *, default_state: str = "unknown"
) -> tuple[str, float | None]:
    if not heartbeat:
        return default_state, None
    age = age_seconds(heartbeat.get("updated_at"))
    state = heartbeat.get("state")
    if state in ("stopped", "error"):
        return str(state), age
    if age is None or age < -30:
        return "unknown", age
    if age > 90:
        return "stale", age
    if state in ("running", "idle", "paused_storage", "outside_window"):
        return str(state), age
    return "unknown", age


def _compute_cache_hit_rate(metrics: dict[str, Any] | None) -> float | None:
    if not isinstance(metrics, dict):
        return None
    url_hit = metrics.get("url_cache_hit") or 0
    attempted = metrics.get("attempted") or 0
    cache_hit = metrics.get("cache_hit")
    if cache_hit is None:
        cache_hit = url_hit + (metrics.get("sha_cache_hit") or 0)
    total_ops = url_hit + attempted
    if not isinstance(total_ops, (int, float)) or total_ops <= 0:
        return None
    return round(max(0.0, min(1.0, float(cache_hit) / float(total_ops))), 4)


def _compute_calls_per_minute(
    heartbeat: dict[str, Any] | None, metrics: dict[str, Any] | None
) -> float | None:
    for source in (metrics, heartbeat):
        if isinstance(source, dict) and source.get("calls_per_minute") is not None:
            val = source.get("calls_per_minute")
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return round(float(val), 2)
    if isinstance(metrics, dict):
        calls = metrics.get("model_calls")
        elapsed = metrics.get("batch_elapsed_seconds") or metrics.get("model_seconds")
        if (
            isinstance(calls, (int, float))
            and not isinstance(calls, bool)
            and isinstance(elapsed, (int, float))
            and not isinstance(elapsed, bool)
            and elapsed > 0
        ):
            return round(float(calls) / float(elapsed) * 60.0, 2)
    return None


def _build_runtime(
    heartbeat: dict[str, Any] | None,
    metrics: dict[str, Any] | None,
    *,
    fallback_provider: str,
    fallback_model_id: str,
    fallback_prompt_version: str,
    fallback_rules_version: str,
    fallback_min_request_interval: float,
    fallback_window_start: str | None = None,
    fallback_window_end: str | None = None,
) -> dict[str, Any]:
    from app.application.archive_vision_backend import within_work_window

    def pick(key: str, default: Any) -> Any:
        for source in (heartbeat, metrics):
            if isinstance(source, dict) and source.get(key) is not None:
                return source[key]
        return default

    elapsed = None
    for source in (metrics, heartbeat):
        if isinstance(source, dict) and source.get("batch_elapsed_seconds") is not None:
            elapsed = source.get("batch_elapsed_seconds")
            break
    window_start = pick("window_start", fallback_window_start)
    window_end = pick("window_end", fallback_window_end)
    within_window = pick("within_window", None)
    if within_window is None:
        if isinstance(heartbeat, dict) and heartbeat.get("state") == "outside_window":
            within_window = False
        elif window_start and window_end:
            within_window = within_work_window(window_start, window_end)
    return {
        "provider": pick("provider", fallback_provider),
        "model_id": pick("model_id", fallback_model_id),
        "prompt_version": pick("prompt_version", fallback_prompt_version),
        "rules_version": pick("rules_version", fallback_rules_version),
        "calls_per_minute": _compute_calls_per_minute(heartbeat, metrics),
        "batch_elapsed_seconds": elapsed,
        "min_request_interval": pick("min_request_interval", fallback_min_request_interval),
        "window_start": window_start,
        "window_end": window_end,
        "within_window": within_window,
    }


def _sanitize_error_code(raw: str | None) -> str:
    if not raw or not isinstance(raw, str):
        return "unknown_error"
    val = raw.strip()
    if not val:
        return "unknown_error"
    lower = val.lower()
    if (
        "://" in val
        or "http://" in lower
        or "https://" in lower
        or "token=" in lower
        or "bearer" in lower
        or "/" in val
        or "\\" in val
        or " " in val
    ):
        return "redacted_error"
    if re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", val):
        return val
    return "redacted_error"


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    if not _table_exists(conn, table):
        return set()
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _query_observations(
    conn: sqlite3.Connection, table: str
) -> tuple[dict[str, int], list[dict[str, Any]], list[dict[str, Any]]]:
    if not _table_exists(conn, table):
        return {}, [], []
    rows = conn.execute(
        f"SELECT COALESCE(model_id, 'unknown') AS model_id, "
        f"COALESCE(status, 'unknown') AS status, error, COUNT(*) AS n "
        f"FROM {table} GROUP BY 1, 2, 3"
    ).fetchall()
    obs_counts: dict[str, int] = {}
    by_model: dict[str, dict[str, Any]] = {}
    err_counts: dict[str, int] = {}
    for row in rows:
        model_id = row["model_id"] or "unknown"
        st = row["status"] or "unknown"
        cnt = int(row["n"] or 0)
        obs_counts[st] = obs_counts.get(st, 0) + cnt
        entry = by_model.setdefault(
            model_id, {"model_id": model_id, "total": 0, "ok": 0, "miss": 0, "error": 0}
        )
        entry["total"] += cnt
        if st in ("ok", "miss", "error"):
            entry[st] += cnt
        if st == "error":
            code = _sanitize_error_code(row["error"])
            err_counts[code] = err_counts.get(code, 0) + cnt
    model_breakdown = sorted(by_model.values(), key=lambda item: (-item["total"], item["model_id"]))
    error_breakdown = [
        {"error": code, "count": count}
        for code, count in sorted(err_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]
    return obs_counts, model_breakdown, error_breakdown


def _floor_pct(part: int | None, total: int | None) -> float | None:
    if part is None or total is None or total <= 0:
        return None
    if part >= total:
        return 100.0
    return math.floor(max(0, part) / total * 10000) / 100.0


def _query_floor_plan_rollups(
    conn: sqlite3.Connection,
) -> tuple[dict[str, int], dict[str, int], dict[str, int | None]]:
    lv_cols = _table_columns(conn, "listing_vision")
    present_features = [col for col in FLOOR_PLAN_FEATURES if col in lv_cols]
    feature_highlights: dict[str, int | None] = {
        col: (0 if col in lv_cols else None) for col in FLOOR_PLAN_FEATURES
    }
    fp_status_counts: dict[str, int] = {}
    use_kind_counts: dict[str, int] = {}
    if not lv_cols:
        return fp_status_counts, use_kind_counts, feature_highlights
    select_parts = [
        "floor_plan_status" if "floor_plan_status" in lv_cols else "NULL AS floor_plan_status",
        "use_kind" if "use_kind" in lv_cols else "NULL AS use_kind",
        "COUNT(*) AS n",
    ]
    for col in present_features:
        select_parts.append(f"COALESCE(SUM(CASE WHEN {col} = 1 THEN 1 ELSE 0 END), 0) AS {col}")
    rows = conn.execute(
        f"SELECT {', '.join(select_parts)} FROM listing_vision GROUP BY 1, 2"
    ).fetchall()
    for row in rows:
        cnt = int(row["n"] or 0)
        fps = row["floor_plan_status"] or "unknown"
        fp_status_counts[fps] = fp_status_counts.get(fps, 0) + cnt
        uk = row["use_kind"]
        if uk:
            use_kind_counts[uk] = use_kind_counts.get(uk, 0) + cnt
        for col in present_features:
            feature_highlights[col] = (feature_highlights[col] or 0) + int(row[col] or 0)
    return fp_status_counts, use_kind_counts, feature_highlights


@dataclass(frozen=True)
class _VisionConfig:
    """Resolved model, rules, provider, and work-window configuration identity."""

    model_id: str
    nim_model_id: str
    prompt_version: str
    schema_version: str
    rules_version: str
    photo_prompt_version: str
    photo_rules_version: str
    fallback_provider: str
    fallback_model_id: str
    fallback_window_start: str | None
    fallback_window_end: str | None

    def key(self) -> tuple[Any, ...]:
        return (
            self.model_id,
            self.nim_model_id,
            self.prompt_version,
            self.schema_version,
            self.rules_version,
            self.photo_prompt_version,
            self.photo_rules_version,
            self.fallback_provider,
            self.fallback_model_id,
            self.fallback_window_start,
            self.fallback_window_end,
        )


@dataclass(frozen=True)
class _VisionLiveState:
    """Fast O(1) liveness, runtime, and schema state read fresh on every request."""

    exists: bool
    schema_version: int | None
    sidecar: dict[str, Any] | None
    photo_sidecar: dict[str, Any] | None
    db_heartbeat: dict[str, Any] | None
    db_metrics: dict[str, Any] | None
    photo_db_heartbeat: dict[str, Any] | None
    photo_db_metrics: dict[str, Any] | None


@dataclass
class _VisionCacheEntry:
    """Cached multi-DB vision aggregation snapshot keyed by stable path/inode/config."""

    logical_key: tuple[Any, ...]
    ident_key: tuple[Any, ...]
    vision_path_str: str
    schema_version: int
    vision_min_size: int
    source_min_sizes: dict[str, int]
    computed_at: str
    computed_mono: float
    fetched_at: float
    agg: dict[str, Any]
    last_error: str | None = None


@dataclass
class _VisionInflight:
    """Singleflight coordination state for one cache key."""

    event: threading.Event
    is_background: bool
    result: _VisionCacheEntry | None = None
    live_state: _VisionLiveState | None = None
    error: BaseException | None = None


def _resolve_vision_config() -> _VisionConfig:
    from app.application.archive_photo_vision import (
        PHOTO_PROMPT_VERSION,
        PHOTO_RULES_VERSION,
    )
    from app.application.archive_vision import (
        MODEL_ID,
        NIM_MODEL_ID,
        PROMPT_VERSION,
        RULES_VERSION,
        SCHEMA_VERSION,
    )
    from app.application.archive_vision_backend import (
        active_model_id_for,
        resolve_vision_provider,
        resolve_vision_window,
    )

    try:
        fallback_provider = resolve_vision_provider()
    except ValueError:
        fallback_provider = "moma"
    fallback_model_id = active_model_id_for(MODEL_ID, fallback_provider)
    fallback_window_start, fallback_window_end = resolve_vision_window()
    return _VisionConfig(
        model_id=MODEL_ID,
        nim_model_id=NIM_MODEL_ID,
        prompt_version=PROMPT_VERSION,
        schema_version=SCHEMA_VERSION,
        rules_version=RULES_VERSION,
        photo_prompt_version=PHOTO_PROMPT_VERSION,
        photo_rules_version=PHOTO_RULES_VERSION,
        fallback_provider=fallback_provider,
        fallback_model_id=fallback_model_id,
        fallback_window_start=fallback_window_start,
        fallback_window_end=fallback_window_end,
    )


def _read_live_meta_from_conn(
    conn: sqlite3.Connection,
) -> tuple[
    int,
    dict[str, Any] | None,
    dict[str, Any] | None,
    dict[str, Any] | None,
    dict[str, Any] | None,
]:
    schema_row = conn.execute("PRAGMA schema_version").fetchone()
    schema_version = int(schema_row[0]) if schema_row is not None else 0
    if not _table_exists(conn, "archive_vision_meta"):
        return schema_version, None, None, None, None
    return (
        schema_version,
        _read_meta_dict(conn, "dashboard:heartbeat"),
        _read_meta_dict(conn, "dashboard:batch"),
        _read_meta_dict(conn, "photo_dashboard:heartbeat"),
        _read_meta_dict(conn, "photo_dashboard:batch"),
    )


def _read_vision_live_state(
    vision_path: Path, sidecar_path: Path, photo_sidecar_path: Path, *, read_db: bool = True
) -> _VisionLiveState:
    sidecar = _read_sidecar(sidecar_path)
    photo_sidecar = _read_sidecar(photo_sidecar_path)
    if not read_db:
        return _VisionLiveState(
            exists=False,
            schema_version=None,
            sidecar=sidecar,
            photo_sidecar=photo_sidecar,
            db_heartbeat=None,
            db_metrics=None,
            photo_db_heartbeat=None,
            photo_db_metrics=None,
        )
    with readonly(str(vision_path)) as conn:
        if conn is None:
            return _VisionLiveState(
                exists=False,
                schema_version=None,
                sidecar=sidecar,
                photo_sidecar=photo_sidecar,
                db_heartbeat=None,
                db_metrics=None,
                photo_db_heartbeat=None,
                photo_db_metrics=None,
            )
        schema_version, db_hb, db_batch, photo_hb, photo_batch = _read_live_meta_from_conn(conn)
    return _VisionLiveState(
        exists=True,
        schema_version=schema_version,
        sidecar=sidecar,
        photo_sidecar=photo_sidecar,
        db_heartbeat=db_hb,
        db_metrics=db_batch,
        photo_db_heartbeat=photo_hb,
        photo_db_metrics=photo_batch,
    )


def _query_photo_vision_agg(conn: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, int]]:
    """Aggregate photo observation and listing rollup tables without heartbeat/metrics."""
    empty_features: dict[str, int | None] = {col: None for col in PHOTO_FEATURES}
    has_obs = _table_exists(conn, "photo_observation")
    lpv_cols = _table_columns(conn, "listing_photo_vision")
    if not has_obs and not lpv_cols:
        return {
            "available": False,
            "has_agg_history": False,
            "observation_counts": {},
            "model_breakdown": [],
            "error_breakdown": [],
            "listing_total": 0,
            "listing_status_counts": {},
            "property_type_counts": {},
            "decoration_level_counts": {},
            "toilet_type_counts": {},
            "feature_highlights": empty_features,
        }, {}

    obs_counts, model_breakdown, error_breakdown = _query_observations(conn, "photo_observation")
    present_features = [col for col in PHOTO_FEATURES if col in lpv_cols]
    feature_highlights: dict[str, int | None] = {
        col: (0 if col in lpv_cols else None) for col in PHOTO_FEATURES
    }
    listing_status_counts: dict[str, int] = {}
    property_type_counts: dict[str, int] = {}
    decoration_level_counts: dict[str, int] = {}
    toilet_type_counts: dict[str, int] = {}
    biz_counts: dict[str, int] = {}
    listing_total = 0

    if lpv_cols:
        select_parts = [
            "biz" if "biz" in lpv_cols else "NULL AS biz",
            "photo_status" if "photo_status" in lpv_cols else "NULL AS photo_status",
            "property_type" if "property_type" in lpv_cols else "NULL AS property_type",
            "decoration_level" if "decoration_level" in lpv_cols else "NULL AS decoration_level",
            "toilet_type" if "toilet_type" in lpv_cols else "NULL AS toilet_type",
            "COUNT(*) AS n",
        ]
        for col in present_features:
            select_parts.append(f"COALESCE(SUM(CASE WHEN {col} = 1 THEN 1 ELSE 0 END), 0) AS {col}")
        rows = conn.execute(
            f"SELECT {', '.join(select_parts)} FROM listing_photo_vision GROUP BY 1, 2, 3, 4, 5"
        ).fetchall()
        for row in rows:
            cnt = int(row["n"] or 0)
            listing_total += cnt
            b = row["biz"]
            pst = row["photo_status"] or "unknown"
            if b and pst in ("ready", "partial"):
                biz_counts[b] = biz_counts.get(b, 0) + cnt
            listing_status_counts[pst] = listing_status_counts.get(pst, 0) + cnt
            pt = row["property_type"]
            if pt:
                property_type_counts[pt] = property_type_counts.get(pt, 0) + cnt
            dl = row["decoration_level"]
            if dl:
                decoration_level_counts[dl] = decoration_level_counts.get(dl, 0) + cnt
            tt = row["toilet_type"]
            if tt:
                toilet_type_counts[tt] = toilet_type_counts.get(tt, 0) + cnt
            for col in present_features:
                feature_highlights[col] = (feature_highlights[col] or 0) + int(row[col] or 0)

    has_agg_history = bool(sum(obs_counts.values()) > 0 or listing_total > 0)
    return {
        "available": True,
        "has_agg_history": has_agg_history,
        "observation_counts": obs_counts,
        "model_breakdown": model_breakdown,
        "error_breakdown": error_breakdown,
        "listing_total": listing_total,
        "listing_status_counts": listing_status_counts,
        "property_type_counts": property_type_counts,
        "decoration_level_counts": decoration_level_counts,
        "toilet_type_counts": toilet_type_counts,
        "feature_highlights": feature_highlights,
    }, biz_counts


def _assemble_photo_vision(
    photo_agg: dict[str, Any], live: _VisionLiveState, config: _VisionConfig
) -> dict[str, Any]:
    """Merge cached photo aggregations with live photo heartbeat, liveness, and runtime."""
    heartbeat = (
        copy.deepcopy(live.photo_db_heartbeat)
        if live.photo_db_heartbeat is not None
        else copy.deepcopy(live.photo_sidecar)
    )
    metrics = copy.deepcopy(live.photo_db_metrics)
    if not photo_agg["available"]:
        default_st = "stopped" if metrics is not None else "not_started"
    else:
        has_history = bool(metrics is not None or photo_agg["has_agg_history"])
        default_st = "stopped" if has_history else "not_started"
    state, age = _worker_liveness(heartbeat, default_state=default_st)
    return {
        "available": bool(photo_agg["available"]),
        "worker_state": state,
        "heartbeat": heartbeat,
        "heartbeat_age_seconds": age,
        "metrics": metrics,
        "runtime": _build_runtime(
            heartbeat,
            metrics,
            fallback_provider=config.fallback_provider,
            fallback_model_id=config.fallback_model_id,
            fallback_prompt_version=config.photo_prompt_version,
            fallback_rules_version=config.photo_rules_version,
            fallback_min_request_interval=3.5,
            fallback_window_start=config.fallback_window_start,
            fallback_window_end=config.fallback_window_end,
        ),
        "cache_hit_rate": _compute_cache_hit_rate(metrics),
        "observation_counts": copy.deepcopy(photo_agg["observation_counts"]),
        "model_breakdown": copy.deepcopy(photo_agg["model_breakdown"]),
        "error_breakdown": copy.deepcopy(photo_agg["error_breakdown"]),
        "listing_total": int(photo_agg["listing_total"]),
        "listing_status_counts": copy.deepcopy(photo_agg["listing_status_counts"]),
        "property_type_counts": copy.deepcopy(photo_agg["property_type_counts"]),
        "decoration_level_counts": copy.deepcopy(photo_agg["decoration_level_counts"]),
        "toilet_type_counts": copy.deepcopy(photo_agg["toilet_type_counts"]),
        "feature_highlights": copy.deepcopy(photo_agg["feature_highlights"]),
    }


def _compute_vision_aggregation(
    conn: sqlite3.Connection,
    source_items: tuple[tuple[str, str], ...],
    config: _VisionConfig,
) -> dict[str, Any]:
    """Run all read-only full-table and cross-DB vision aggregations."""
    obs_counts, model_breakdown, error_breakdown = _query_observations(conn, "image_observation")
    fp_status_counts, use_kind_counts, feature_highlights = _query_floor_plan_rollups(conn)
    photo_agg, photo_biz_counts = _query_photo_vision_agg(conn)

    accepted_models = tuple(dict.fromkeys((config.model_id, config.nim_model_id)))
    model_placeholders = ",".join("?" for _ in accepted_models)
    businesses: dict[str, dict[str, Any]] = {}
    for biz, path in source_items:
        storage_biz = "rent" if biz == "rental" else biz
        active = None
        known_active = None
        with readonly(path) as source:
            if source is not None:
                active = source.execute(
                    "SELECT COUNT(*) FROM listing_current WHERE is_active = 1"
                ).fetchone()[0]
        counts: dict[str, int] = {}
        biz_fp_counts: dict[str, int] = {}
        version_count: int | None = None
        # Source membership is checked by an indexed join; no payload parsing.
        if Path(path).is_file():
            conn.execute(
                "ATTACH DATABASE ? AS source_db", (Path(path).resolve().as_uri() + "?mode=ro",)
            )
            try:
                rows = conn.execute(
                    "SELECT v.vision_status, v.floor_plan_status, COUNT(*) AS n, "
                    "COALESCE(SUM(CASE WHEN v.model_id IN ("
                    + model_placeholders
                    + ") AND v.prompt_version=? AND v.schema_version=? AND v.rules_version=? THEN 1 ELSE 0 END), 0) AS cur_n "
                    "FROM listing_vision v JOIN source_db.listing_current s ON s.listing_id = v.listing_id "
                    "WHERE v.biz = ? AND s.is_active = 1 GROUP BY v.vision_status, v.floor_plan_status",
                    (
                        *accepted_models,
                        config.prompt_version,
                        config.schema_version,
                        config.rules_version,
                        storage_biz,
                    ),
                ).fetchall()
                version_count = 0
                for row in rows:
                    vs = row["vision_status"]
                    fps = row["floor_plan_status"]
                    n = int(row["n"] or 0)
                    counts[vs] = counts.get(vs, 0) + n
                    if fps:
                        biz_fp_counts[fps] = biz_fp_counts.get(fps, 0) + n
                    version_count += int(row["cur_n"] or 0)
                known_active = sum(counts.values())
            finally:
                conn.execute("DETACH DATABASE source_db")
        image_counts = {
            row["status"] or "unknown": row["n"]
            for row in conn.execute(
                "SELECT o.status, COUNT(*) AS n FROM "
                "(SELECT DISTINCT image_url FROM image_link WHERE biz = ?) l "
                "JOIN image_observation o ON o.image_url = l.image_url GROUP BY o.status",
                (storage_biz,),
            ).fetchall()
        }
        source_kinds = {
            row["source"]: row["n"]
            for row in conn.execute(
                "SELECT source, COUNT(*) AS n FROM image_link WHERE biz=? GROUP BY source",
                (storage_biz,),
            ).fetchall()
        }
        ready_count = counts.get("ready", 0) if known_active is not None else None
        partial_count = counts.get("partial", 0) if known_active is not None else None
        stale_count = counts.get("stale", 0) if known_active is not None else None
        none_count = counts.get("none", 0) if known_active is not None else None
        businesses[biz] = {
            "source_active": active,
            "stored_listing_results": known_active,
            "source_without_summary": max(0, active - known_active)
            if active is not None and known_active is not None
            else None,
            "stored_status_counts": counts,
            "floor_plan_status_counts": biz_fp_counts,
            "current_version_results": version_count,
            "linked_image_status_counts": image_counts,
            "image_link_sources": source_kinds,
            "ready_count": ready_count,
            "partial_count": partial_count,
            "stale_count": stale_count,
            "none_count": none_count,
            "summary_coverage_pct": _floor_pct(known_active, active),
            "ready_rate_pct": _floor_pct(ready_count, active),
            "current_version_pct": _floor_pct(version_count, active),
            "photo_results_count": photo_biz_counts.get(storage_biz, 0),
            "pending_count": None,
            "effective_valid_count": None,
        }

    return {
        "businesses": businesses,
        "image_observation_counts": obs_counts,
        "model_breakdown": model_breakdown,
        "error_breakdown": error_breakdown,
        "floor_plan_status_counts": fp_status_counts,
        "use_kind_counts": use_kind_counts,
        "feature_highlights": feature_highlights,
        "photo_agg": photo_agg,
    }


def _collect_source_stats(
    source_items: tuple[tuple[str, str], ...],
) -> tuple[tuple[tuple[str, str, tuple[int, int] | None], ...], dict[str, int]]:
    idents = []
    sizes: dict[str, int] = {}
    for biz, path_str in source_items:
        st = _db_stat(Path(path_str))
        idents.append((biz, path_str, st[0] if st is not None else None))
        if st is not None:
            sizes[biz] = st[1]
    return tuple(idents), sizes


def _identities_still_match(
    vision_path: Path,
    source_items: tuple[tuple[str, str], ...],
    expected_ident_key: tuple[Any, ...],
    min_vision_size: int,
    min_source_sizes: dict[str, int],
) -> bool:
    v_stat = _db_stat(vision_path)
    if v_stat is None or v_stat[1] < min_vision_size:
        return False
    source_idents, source_sizes = _collect_source_stats(source_items)
    if (v_stat[0], source_idents) != expected_ident_key:
        return False
    return all(source_sizes.get(biz, -1) >= min_sz for biz, min_sz in min_source_sizes.items())


def _execute_aggregation(
    vision_path: Path,
    sidecar_path: Path,
    photo_sidecar_path: Path,
    source_items: tuple[tuple[str, str], ...],
    config: _VisionConfig,
    logical_key: tuple[Any, ...],
    ident_key: tuple[Any, ...],
    start_vision_size: int,
    start_source_sizes: dict[str, int],
) -> tuple[_VisionCacheEntry | None, _VisionLiveState, bool]:
    """Execute one full aggregation and check DB identity stability across the run."""
    with readonly(str(vision_path)) as conn:
        if conn is None:
            missing_live = _read_vision_live_state(
                vision_path, sidecar_path, photo_sidecar_path, read_db=False
            )
            return None, missing_live, False
        agg = _compute_vision_aggregation(conn, source_items, config)
        schema_version, db_hb, db_batch, photo_hb, photo_batch = _read_live_meta_from_conn(conn)

    end_v_stat = _db_stat(vision_path)
    end_source_idents, end_source_sizes = _collect_source_stats(source_items)
    still_matches = (
        end_v_stat is not None
        and end_v_stat[1] >= start_vision_size
        and (end_v_stat[0], end_source_idents) == ident_key
        and all(
            end_source_sizes.get(biz, -1) >= min_sz
            for biz, min_sz in start_source_sizes.items()
        )
    )
    computed_at = timestamp()
    computed_mono = _monotonic()
    live_state = _VisionLiveState(
        exists=True,
        schema_version=schema_version,
        sidecar=_read_sidecar(sidecar_path),
        photo_sidecar=_read_sidecar(photo_sidecar_path),
        db_heartbeat=db_hb,
        db_metrics=db_batch,
        photo_db_heartbeat=photo_hb,
        photo_db_metrics=photo_batch,
    )
    entry = _VisionCacheEntry(
        logical_key=logical_key,
        ident_key=ident_key,
        vision_path_str=str(vision_path.resolve()),
        schema_version=schema_version,
        vision_min_size=end_v_stat[1] if end_v_stat is not None else start_vision_size,
        source_min_sizes=end_source_sizes if still_matches else dict(start_source_sizes),
        computed_at=computed_at,
        computed_mono=computed_mono,
        fetched_at=computed_mono,
        agg=agg,
        last_error=None,
    )
    return entry, live_state, still_matches


def _evict_vision_path_locked(resolved_vision: str) -> None:
    stale_keys = [k for k, v in _VISION_CACHE.items() if v.vision_path_str == resolved_vision]
    for k in stale_keys:
        _VISION_CACHE.pop(k, None)


def _evict_obsolete_logical_locked(logical_key: tuple[Any, ...], keep_key: tuple[Any, ...]) -> None:
    stale_keys = [
        k for k, v in _VISION_CACHE.items() if v.logical_key == logical_key and k != keep_key
    ]
    for k in stale_keys:
        _VISION_CACHE.pop(k, None)


def _store_cache_entry_locked(cache_key: tuple[Any, ...], entry: _VisionCacheEntry) -> None:
    _evict_obsolete_logical_locked(entry.logical_key, cache_key)
    _VISION_CACHE[cache_key] = entry
    _VISION_CACHE.move_to_end(cache_key)
    while len(_VISION_CACHE) > _VISION_CACHE_MAX_ENTRIES:
        _VISION_CACHE.popitem(last=False)


def _entry_sizes_valid(
    entry: _VisionCacheEntry, vision_size: int, source_sizes: dict[str, int]
) -> bool:
    if vision_size < entry.vision_min_size:
        return False
    return all(
        source_sizes.get(biz, -1) >= min_sz for biz, min_sz in entry.source_min_sizes.items()
    )


def _build_vision_response(
    *,
    entry: _VisionCacheEntry | None,
    live: _VisionLiveState,
    config: _VisionConfig,
    now_mono: float,
    stale: bool,
    refreshing: bool,
    refresh_state: str,
    refresh_error: str | None,
) -> dict[str, Any]:
    if not live.exists or entry is None:
        heartbeat = copy.deepcopy(live.sidecar)
        worker_state, hb_age = _worker_liveness(heartbeat, default_state="unknown")
        runtime = _build_runtime(
            heartbeat,
            None,
            fallback_provider=config.fallback_provider,
            fallback_model_id=config.fallback_model_id,
            fallback_prompt_version=config.prompt_version,
            fallback_rules_version=config.rules_version,
            fallback_min_request_interval=4.0,
            fallback_window_start=config.fallback_window_start,
            fallback_window_end=config.fallback_window_end,
        )
        missing_photo_agg = {
            "available": False,
            "has_agg_history": False,
            "observation_counts": {},
            "model_breakdown": [],
            "error_breakdown": [],
            "listing_total": 0,
            "listing_status_counts": {},
            "property_type_counts": {},
            "decoration_level_counts": {},
            "toilet_type_counts": {},
            "feature_highlights": {col: None for col in PHOTO_FEATURES},
        }
        return {
            "computed_at": timestamp(),
            "available": False,
            "reason": "vision_db_missing",
            "worker_state": worker_state,
            "heartbeat": heartbeat,
            "heartbeat_age_seconds": hb_age,
            "metrics": None,
            "runtime": runtime,
            "businesses": {},
            "total_listings_with_plan": None,
            "pending_count": None,
            "cache_hit_rate": None,
            "model_breakdown": [],
            "error_breakdown": [],
            "floor_plan_status_counts": {},
            "use_kind_counts": {},
            "feature_highlights": {col: None for col in FLOOR_PLAN_FEATURES},
            "coverage_reason": "全库有图房源数量尚未完成核对，待识别数量和完成率暂不可确认。",
            "validity_note": "以下为存储结果快照；版本匹配不代表已重新核对所有源图片变更。",
            "photo_vision": _assemble_photo_vision(missing_photo_agg, live, config),
            "snapshot_age_seconds": None,
            "stale": False,
            "refreshing": False,
            "refresh_state": "unavailable",
            "refresh_error": None,
        }

    heartbeat = (
        copy.deepcopy(live.db_heartbeat)
        if live.db_heartbeat is not None
        else copy.deepcopy(live.sidecar)
    )
    metrics = copy.deepcopy(live.db_metrics)
    worker_state, hb_age = _worker_liveness(heartbeat, default_state="unknown")
    runtime = _build_runtime(
        heartbeat,
        metrics,
        fallback_provider=config.fallback_provider,
        fallback_model_id=config.fallback_model_id,
        fallback_prompt_version=config.prompt_version,
        fallback_rules_version=config.rules_version,
        fallback_min_request_interval=4.0,
        fallback_window_start=config.fallback_window_start,
        fallback_window_end=config.fallback_window_end,
    )
    agg = entry.agg
    snapshot_age = round(max(0.0, now_mono - entry.computed_mono), 3)
    return {
        "computed_at": entry.computed_at,
        "available": True,
        "worker_state": worker_state,
        "heartbeat": heartbeat,
        "heartbeat_age_seconds": hb_age,
        "metrics": metrics,
        "runtime": runtime,
        "businesses": copy.deepcopy(agg["businesses"]),
        "total_listings_with_plan": None,
        "pending_count": None,
        "cache_hit_rate": _compute_cache_hit_rate(metrics),
        "image_observation_counts": copy.deepcopy(agg["image_observation_counts"]),
        "model_breakdown": copy.deepcopy(agg["model_breakdown"]),
        "error_breakdown": copy.deepcopy(agg["error_breakdown"]),
        "floor_plan_status_counts": copy.deepcopy(agg["floor_plan_status_counts"]),
        "use_kind_counts": copy.deepcopy(agg["use_kind_counts"]),
        "feature_highlights": copy.deepcopy(agg["feature_highlights"]),
        "coverage_reason": "全库有图房源数量尚未完成核对，待识别数量和完成率暂不可确认。",
        "validity_note": "以下为存储结果快照；版本匹配不代表已重新核对所有源图片变更。",
        "photo_vision": _assemble_photo_vision(agg["photo_agg"], live, config),
        "snapshot_age_seconds": snapshot_age,
        "stale": stale,
        "refreshing": refreshing,
        "refresh_state": refresh_state,
        "refresh_error": refresh_error,
    }


def _run_background_refresh(
    cache_key: tuple[Any, ...],
    logical_key: tuple[Any, ...],
    ident_key: tuple[Any, ...],
    vision_path: Path,
    sidecar_path: Path,
    photo_sidecar_path: Path,
    source_items: tuple[tuple[str, str], ...],
    config: _VisionConfig,
    start_vision_size: int,
    start_source_sizes: dict[str, int],
    inflight: _VisionInflight,
) -> None:
    global _VISION_BG_ACTIVE
    entry: _VisionCacheEntry | None = None
    live_state: _VisionLiveState | None = None
    still_matches = False
    err: BaseException | None = None
    try:
        entry, live_state, still_matches = _execute_aggregation(
            vision_path,
            sidecar_path,
            photo_sidecar_path,
            source_items,
            config,
            logical_key,
            ident_key,
            start_vision_size,
            start_source_sizes,
        )
    except BaseException as exc:  # noqa: BLE001 — propagate/record any failure so waiters and inflight never hang
        err = exc
    finally:
        with _VISION_CACHE_LOCK:
            if err is not None:
                existing = _VISION_CACHE.get(cache_key)
                if existing is not None:
                    # Keep the existing snapshot and expired fetched_at so future requests retry.
                    existing.last_error = _sanitize_error_code(type(err).__name__)
                inflight.error = err
            elif entry is None:
                _evict_vision_path_locked(str(vision_path.resolve()))
            elif still_matches:
                _store_cache_entry_locked(cache_key, entry)
            if _VISION_INFLIGHT.get(cache_key) is inflight:
                _VISION_INFLIGHT.pop(cache_key, None)
            _VISION_BG_ACTIVE = max(0, _VISION_BG_ACTIVE - 1)
            inflight.result = entry
            inflight.live_state = live_state
            inflight.event.set()


def _wait_for_vision_refresh(timeout: float = 5.0) -> bool:
    """Wait for any currently in-flight vision refreshes (primarily for deterministic tests)."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        with _VISION_CACHE_LOCK:
            pending = [inflight.event for inflight in _VISION_INFLIGHT.values()]
        if not pending:
            return True
        for ev in pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not ev.wait(timeout=remaining):
                return False


def vision_status(vision_db: str, source_paths: dict[str, str]) -> dict[str, Any]:
    config = _resolve_vision_config()
    vision_path = Path(vision_db)
    resolved_vision = str(vision_path.resolve())
    sidecar_path = Path(vision_db + ".status.json")
    photo_sidecar_path = Path(vision_db + ".photo.status.json")
    source_items = tuple((biz, str(Path(p).resolve())) for biz, p in sorted(source_paths.items()))
    logical_key = (resolved_vision, source_items, config.key())

    v_stat = _db_stat(vision_path)
    if v_stat is None:
        with _VISION_CACHE_LOCK:
            _evict_vision_path_locked(resolved_vision)
        live_missing = _read_vision_live_state(
            vision_path, sidecar_path, photo_sidecar_path, read_db=False
        )
        return _build_vision_response(
            entry=None,
            live=live_missing,
            config=config,
            now_mono=_monotonic(),
            stale=False,
            refreshing=False,
            refresh_state="unavailable",
            refresh_error=None,
        )

    vision_ident, vision_size = v_stat
    source_idents, source_sizes = _collect_source_stats(source_items)
    ident_key = (vision_ident, source_idents)
    cache_key = (logical_key, ident_key)

    has_cached = False
    with _VISION_CACHE_LOCK:
        _evict_obsolete_logical_locked(logical_key, cache_key)
        cached = _VISION_CACHE.get(cache_key)
        if cached is not None:
            if _entry_sizes_valid(cached, vision_size, source_sizes):
                has_cached = True
            else:
                _VISION_CACHE.pop(cache_key, None)

    if has_cached:
        # Read only live liveness/metrics/schema_version outside the lock.
        live = _read_vision_live_state(vision_path, sidecar_path, photo_sidecar_path, read_db=True)
        if not live.exists:
            with _VISION_CACHE_LOCK:
                _evict_vision_path_locked(resolved_vision)
            return _build_vision_response(
                entry=None,
                live=live,
                config=config,
                now_mono=_monotonic(),
                stale=False,
                refreshing=False,
                refresh_state="unavailable",
                refresh_error=None,
            )

        spawn_bg = False
        bg_inflight: _VisionInflight | None = None
        selected_entry: _VisionCacheEntry | None = None
        stale = False
        refreshing = False
        refresh_state = "fresh"
        refresh_error: str | None = None

        with _VISION_CACHE_LOCK:
            global _VISION_BG_ACTIVE
            now_mono = _monotonic()
            entry = _VISION_CACHE.get(cache_key)
            if (
                entry is not None
                and entry.schema_version == live.schema_version
                and _entry_sizes_valid(entry, vision_size, source_sizes)
            ):
                _VISION_CACHE.move_to_end(cache_key)
                selected_entry = entry
                refresh_error = entry.last_error
                inflight = _VISION_INFLIGHT.get(cache_key)
                if now_mono - entry.fetched_at < _VISION_AGG_TTL_SECONDS:
                    stale = False
                    refreshing = inflight is not None
                    refresh_state = "refreshing" if refreshing else "fresh"
                else:
                    stale = True
                    if inflight is not None:
                        refreshing = True
                        refresh_state = "refreshing"
                    elif _VISION_BG_ACTIVE < _VISION_MAX_REFRESH_WORKERS:
                        bg_inflight = _VisionInflight(event=threading.Event(), is_background=True)
                        _VISION_INFLIGHT[cache_key] = bg_inflight
                        _VISION_BG_ACTIVE += 1
                        spawn_bg = True
                        refreshing = True
                        refresh_state = "refreshing"
                    else:
                        refreshing = False
                        refresh_state = "stale"
            elif entry is not None:
                _VISION_CACHE.pop(cache_key, None)

        if selected_entry is not None:
            if spawn_bg and bg_inflight is not None:
                try:
                    thread = threading.Thread(
                        target=_run_background_refresh,
                        args=(
                            cache_key,
                            logical_key,
                            ident_key,
                            vision_path,
                            sidecar_path,
                            photo_sidecar_path,
                            source_items,
                            config,
                            vision_size,
                            source_sizes,
                            bg_inflight,
                        ),
                        name="vision-dashboard-refresh",
                        daemon=True,
                    )
                    thread.start()
                except RuntimeError:
                    with _VISION_CACHE_LOCK:
                        if _VISION_INFLIGHT.get(cache_key) is bg_inflight:
                            _VISION_INFLIGHT.pop(cache_key, None)
                        _VISION_BG_ACTIVE = max(0, _VISION_BG_ACTIVE - 1)
                        bg_inflight.event.set()
                    refreshing = False
                    refresh_state = "stale"
            return _build_vision_response(
                entry=selected_entry,
                live=live,
                config=config,
                now_mono=now_mono,
                stale=stale,
                refreshing=refreshing,
                refresh_state=refresh_state,
                refresh_error=refresh_error,
            )

    # Cold miss (or invalidated cache): synchronous exact aggregation with singleflight.
    is_leader = False
    with _VISION_CACHE_LOCK:
        _evict_obsolete_logical_locked(logical_key, cache_key)
        inflight = _VISION_INFLIGHT.get(cache_key)
        if inflight is None:
            inflight = _VisionInflight(event=threading.Event(), is_background=False)
            _VISION_INFLIGHT[cache_key] = inflight
            is_leader = True

    if is_leader:
        try:
            entry, live_state, still_matches = _execute_aggregation(
                vision_path,
                sidecar_path,
                photo_sidecar_path,
                source_items,
                config,
                logical_key,
                ident_key,
                vision_size,
                source_sizes,
            )
        except BaseException as exc:
            with _VISION_CACHE_LOCK:
                if _VISION_INFLIGHT.get(cache_key) is inflight:
                    _VISION_INFLIGHT.pop(cache_key, None)
                inflight.error = exc
                inflight.event.set()
            raise

        with _VISION_CACHE_LOCK:
            if entry is None:
                _evict_vision_path_locked(resolved_vision)
            elif still_matches:
                _store_cache_entry_locked(cache_key, entry)
            if _VISION_INFLIGHT.get(cache_key) is inflight:
                _VISION_INFLIGHT.pop(cache_key, None)
            inflight.result = entry
            inflight.live_state = live_state
            inflight.event.set()

        if not still_matches and not vision_path.is_file():
            live_missing = _read_vision_live_state(
                vision_path, sidecar_path, photo_sidecar_path, read_db=False
            )
            return _build_vision_response(
                entry=None,
                live=live_missing,
                config=config,
                now_mono=_monotonic(),
                stale=False,
                refreshing=False,
                refresh_state="unavailable",
                refresh_error=None,
            )

        return _build_vision_response(
            entry=entry,
            live=live_state,
            config=config,
            now_mono=_monotonic(),
            stale=False,
            refreshing=False,
            refresh_state="fresh" if entry is not None else "unavailable",
            refresh_error=None,
        )

    inflight.event.wait()
    if inflight.error is not None:
        raise inflight.error
    if inflight.result is None or inflight.live_state is None:
        live_missing = _read_vision_live_state(
            vision_path, sidecar_path, photo_sidecar_path, read_db=False
        )
        return _build_vision_response(
            entry=None,
            live=live_missing,
            config=config,
            now_mono=_monotonic(),
            stale=False,
            refreshing=False,
            refresh_state="unavailable",
            refresh_error=None,
        )
    return _build_vision_response(
        entry=inflight.result,
        live=inflight.live_state,
        config=config,
        now_mono=_monotonic(),
        stale=False,
        refreshing=False,
        refresh_state="fresh",
        refresh_error=None,
    )
