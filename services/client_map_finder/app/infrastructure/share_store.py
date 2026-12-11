"""Isolated runtime writable store for share_collections and poi_geo_cache.

This is the ONLY database writable by the public 8030 runtime (`share_collections.sqlite3`).
Features:
  - `expires_at` enforcement on share collections (returns None for expired shares)
  - `purge_expired_collections()` cleanup helper
  - In-memory buffered & throttled view-count flushing so GET /api/map/collections/{short_id}
    does not serialize every public read on a synchronous SQLite write lock.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.domain.models import ShareCollectionRecord
from app.domain.sanitize import generate_short_id

_SCHEMA = """
CREATE TABLE IF NOT EXISTS share_collections (
    short_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT,
    subtitle TEXT,
    default_biz TEXT NOT NULL DEFAULT 'rental',
    config_json TEXT NOT NULL,
    pinned_codes_json TEXT NOT NULL DEFAULT '[]',
    view_count INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS poi_geo_cache (
    query_norm TEXT PRIMARY KEY,
    raw_query TEXT NOT NULL,
    is_negative INTEGER NOT NULL DEFAULT 0,
    results_json TEXT NOT NULL,
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT
);
"""


def _parse_utc_dt(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _iso_now(now: datetime | None = None) -> str:
    dt = now or datetime.now(UTC)
    return dt.astimezone(UTC).isoformat()


class ShareRuntimeStore:
    """Thread-safe store for share_collections and poi_geo_cache."""

    def __init__(
        self,
        db_path: str,
        *,
        flush_interval_sec: float = 30.0,
        flush_batch_size: int = 10,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._path = Path(db_path)
        self._lock = threading.RLock()
        self._initialized = False
        self._flush_interval_sec = float(flush_interval_sec)
        self._flush_batch_size = max(1, int(flush_batch_size))
        self._clock = clock or time.monotonic
        self._pending_views: dict[str, int] = {}
        self._pending_view_total = 0
        self._last_flush_ts = self._clock()

    @property
    def db_path(self) -> str:
        return str(self._path)

    def exists(self) -> bool:
        return self._path.is_file()

    def _ensure_columns(self, conn: sqlite3.Connection) -> None:
        cols = {
            r[1]
            for r in conn.execute("PRAGMA table_info(share_collections)").fetchall()
        }
        if "expires_at" not in cols:
            conn.execute("ALTER TABLE share_collections ADD COLUMN expires_at TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sc_expires_at ON share_collections(expires_at)"
        )

    @contextmanager
    def _connect(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if readonly:
                if not self._path.is_file():
                    raise FileNotFoundError(f"share runtime db not found: {self._path}")
                conn = sqlite3.connect(
                    self._path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0
                )
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only=ON")
                try:
                    yield conn
                finally:
                    conn.close()
                return

            if not self._initialized:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                if not self._initialized:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_SCHEMA)
                    self._ensure_columns(conn)
                    self._initialized = True
                yield conn
                conn.commit()
            finally:
                conn.close()

    def ensure_schema(self) -> None:
        with self._connect():
            pass

    # -- POI cache ----------------------------------------------------------

    def lookup_poi_cache(
        self, query_norm: str, *, now: datetime | None = None
    ) -> tuple[str, list[dict[str, Any]]]:
        """Return `(status, results)` where status is `'hit' | 'negative' | 'miss'`."""
        if not self.exists():
            return ("miss", [])
        now_dt = (now or datetime.now(UTC)).astimezone(UTC)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT is_negative, results_json, expires_at FROM poi_geo_cache WHERE query_norm = ?",
                (query_norm,),
            ).fetchone()
            if row is None:
                return ("miss", [])
            is_neg = int(row["is_negative"] or 0)
            exp_dt = _parse_utc_dt(row["expires_at"])
            if is_neg:
                if exp_dt is not None and exp_dt <= now_dt:
                    return ("miss", [])
                conn.execute(
                    "UPDATE poi_geo_cache SET hit_count = hit_count + 1 WHERE query_norm = ?",
                    (query_norm,),
                )
                return ("negative", [])
            conn.execute(
                "UPDATE poi_geo_cache SET hit_count = hit_count + 1 WHERE query_norm = ?",
                (query_norm,),
            )
            return ("hit", json.loads(row["results_json"]))

    def put_poi_cache(
        self,
        query_norm: str,
        raw_query: str,
        results: list[dict[str, Any]],
        *,
        now: datetime | None = None,
        negative_ttl_days: int = 7,
    ) -> None:
        now_dt = (now or datetime.now(UTC)).astimezone(UTC)
        stamp = now_dt.isoformat()
        is_neg = 0 if results else 1
        expires_at = (
            None
            if results
            else (now_dt + timedelta(days=negative_ttl_days)).isoformat()
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO poi_geo_cache (
                    query_norm, raw_query, is_negative, results_json, hit_count, created_at, expires_at
                ) VALUES (?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(query_norm) DO UPDATE SET
                    raw_query = excluded.raw_query,
                    is_negative = excluded.is_negative,
                    results_json = excluded.results_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    query_norm,
                    raw_query,
                    is_neg,
                    json.dumps(results, ensure_ascii=False),
                    stamp,
                    expires_at,
                ),
            )

    def list_positive_pois(self) -> list[dict[str, Any]]:
        if not self.exists():
            return []
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                "SELECT query_norm, raw_query, results_json FROM poi_geo_cache WHERE is_negative = 0"
            ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                try:
                    items = json.loads(row["results_json"])
                except Exception:
                    continue
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            out.append(item)
            return out

    # -- share collections --------------------------------------------------

    def create_share_collection(
        self,
        *,
        kind: str,
        title: str | None,
        subtitle: str | None,
        default_biz: str,
        config: dict[str, Any],
        pinned_codes: Sequence[str],
        expires_at: str | None = None,
        now: datetime | None = None,
    ) -> ShareCollectionRecord:
        stamp = _iso_now(now)
        with self._connect() as conn:
            for _ in range(10):
                short_id = generate_short_id()
                exists = conn.execute(
                    "SELECT 1 FROM share_collections WHERE short_id = ?", (short_id,)
                ).fetchone()
                if exists is None:
                    break
            else:
                raise RuntimeError("failed to allocate unique short_id")

            conn.execute(
                """
                INSERT INTO share_collections (
                    short_id, kind, title, subtitle, default_biz,
                    config_json, pinned_codes_json, view_count, is_active,
                    created_at, updated_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 1, ?, ?, ?)
                """,
                (
                    short_id,
                    kind,
                    title,
                    subtitle,
                    default_biz,
                    json.dumps(config, ensure_ascii=False),
                    json.dumps(list(pinned_codes), ensure_ascii=False),
                    stamp,
                    stamp,
                    expires_at,
                ),
            )
            return ShareCollectionRecord(
                short_id=short_id,
                kind=kind,
                title=title,
                subtitle=subtitle,
                default_biz=default_biz,
                config=config,
                pinned_codes=tuple(pinned_codes),
                view_count=0,
                is_active=True,
                created_at=stamp,
                updated_at=stamp,
                expires_at=expires_at,
            )

    def flush_views(self) -> int:
        """Persist buffered view-count increments to SQLite in a single transaction."""
        with self._lock:
            if not self._pending_views:
                self._last_flush_ts = self._clock()
                return 0
            if not self.exists():
                self._pending_views.clear()
                self._pending_view_total = 0
                self._last_flush_ts = self._clock()
                return 0
            snapshot = dict(self._pending_views)
            total_flushed = self._pending_view_total
            with self._connect() as conn:
                conn.executemany(
                    "UPDATE share_collections SET view_count = view_count + ? WHERE short_id = ?",
                    [(delta, sid) for sid, delta in snapshot.items() if delta > 0],
                )
            self._pending_views.clear()
            self._pending_view_total = 0
            self._last_flush_ts = self._clock()
            return total_flushed

    def pending_view_count(self, short_id: str | None = None) -> int:
        with self._lock:
            if short_id is None:
                return self._pending_view_total
            return self._pending_views.get(short_id, 0)

    def get_share_collection(
        self,
        short_id: str,
        *,
        increment_view: bool = True,
        now: datetime | None = None,
    ) -> ShareCollectionRecord | None:
        if not self.exists():
            return None
        now_dt = (now or datetime.now(UTC)).astimezone(UTC)
        with self._lock:
            with self._connect(readonly=True) as conn:
                row = conn.execute(
                    "SELECT * FROM share_collections WHERE short_id = ? AND is_active = 1",
                    (short_id,),
                ).fetchone()
            if row is None:
                return None

            row_dict = dict(row)
            expires_raw = row_dict.get("expires_at")
            exp_dt = _parse_utc_dt(expires_raw)
            if exp_dt is not None and exp_dt <= now_dt:
                return None

            db_views = int(row_dict.get("view_count") or 0)
            pending = self._pending_views.get(short_id, 0)
            if increment_view:
                pending += 1
                self._pending_views[short_id] = pending
                self._pending_view_total += 1
                elapsed = self._clock() - self._last_flush_ts
                if (
                    self._flush_interval_sec <= 0
                    or self._pending_view_total >= self._flush_batch_size
                    or elapsed >= self._flush_interval_sec
                ):
                    self.flush_views()
                    db_views += pending
                    pending = 0

            return ShareCollectionRecord(
                short_id=row_dict["short_id"],
                kind=row_dict["kind"],
                title=row_dict["title"],
                subtitle=row_dict["subtitle"],
                default_biz=row_dict["default_biz"],
                config=json.loads(row_dict.get("config_json") or "{}"),
                pinned_codes=tuple(json.loads(row_dict.get("pinned_codes_json") or "[]")),
                view_count=db_views + pending,
                is_active=bool(row_dict["is_active"]),
                created_at=row_dict["created_at"],
                updated_at=row_dict["updated_at"],
                expires_at=expires_raw,
            )

    def purge_expired_collections(self, *, now: datetime | None = None) -> int:
        """Delete expired share collections (`expires_at IS NOT NULL AND expires_at <= now`)."""
        if not self.exists():
            return 0
        now_dt = (now or datetime.now(UTC)).astimezone(UTC)
        with self._lock:
            self.flush_views()
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT short_id, expires_at FROM share_collections WHERE expires_at IS NOT NULL"
                ).fetchall()
                expired_ids = [
                    r["short_id"]
                    for r in rows
                    if (exp := _parse_utc_dt(r["expires_at"])) is not None and exp <= now_dt
                ]
                if not expired_ids:
                    return 0
                placeholders = ",".join("?" for _ in expired_ids)
                conn.execute(
                    f"DELETE FROM share_collections WHERE short_id IN ({placeholders})",
                    expired_ids,
                )
                return len(expired_ids)

    def stats(self) -> dict[str, int]:
        if not self.exists():
            return {
                "poi_cache_entries": 0,
                "poi_total_hits": 0,
                "share_collections": 0,
                "share_collections_active": 0,
            }
        with self._connect(readonly=True) as conn:
            def _cnt(sql: str) -> int:
                row = conn.execute(sql).fetchone()
                return int(row[0] or 0) if row else 0

            return {
                "poi_cache_entries": _cnt("SELECT COUNT(*) FROM poi_geo_cache"),
                "poi_total_hits": _cnt("SELECT COALESCE(SUM(hit_count), 0) FROM poi_geo_cache"),
                "share_collections": _cnt("SELECT COUNT(*) FROM share_collections"),
                "share_collections_active": _cnt(
                    "SELECT COUNT(*) FROM share_collections WHERE is_active = 1"
                ),
            }
