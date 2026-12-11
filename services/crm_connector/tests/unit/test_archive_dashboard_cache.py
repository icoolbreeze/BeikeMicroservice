"""Deterministic behavioral tests for vision_status caching, SWR, singleflight, and invalidation."""

from __future__ import annotations

import importlib
import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.application import archive_dashboard as dashboard
from app.application import archive_vision as vision
from app.infrastructure.archive_vision_store import ArchiveVisionStore


@pytest.fixture(autouse=True)
def _clean_vision_cache_state():
    dashboard._wait_for_vision_refresh(timeout=5.0)
    with dashboard._VISION_CACHE_LOCK:
        dashboard._VISION_CACHE.clear()
        dashboard._VISION_INFLIGHT.clear()
        dashboard._VISION_BG_ACTIVE = 0
    with dashboard._CACHE_LOCK:
        dashboard._CACHE.clear()
    yield
    dashboard._wait_for_vision_refresh(timeout=5.0)
    with dashboard._VISION_CACHE_LOCK:
        dashboard._VISION_CACHE.clear()
        dashboard._VISION_INFLIGHT.clear()
        dashboard._VISION_BG_ACTIVE = 0
    with dashboard._CACHE_LOCK:
        dashboard._CACHE.clear()


def _seed_source_db(path: Path, biz: str = "rental", count: int = 3) -> None:
    module = importlib.import_module("app.infrastructure." + biz + "_archive_store")
    now = datetime.now(UTC)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(module._SCHEMA)
        for idx in range(count):
            listing_id = f"{biz}-{idx}"
            payload = {
                "list": {"floor_plan_image_url": f"https://img.ljcdn.com/{listing_id}.jpg"}
            }
            conn.execute(
                "INSERT INTO listing_current(listing_id,district_id,payload_json,content_hash,"
                "detail_status,detail_captured_at,first_seen_at,last_seen_at,is_active) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    listing_id,
                    "510104",
                    json.dumps(payload),
                    f"hash-{listing_id}",
                    "complete",
                    now.isoformat(),
                    now.isoformat(),
                    now.isoformat(),
                    1,
                ),
            )


def _seed_vision_db(path: Path) -> ArchiveVisionStore:
    store = ArchiveVisionStore(str(path))
    store.upsert_observation(
        "https://img.ljcdn.com/rental-0.jpg",
        image_kind="户型图",
        readability="readable",
        status="ok",
        model_id=vision.MODEL_ID,
        prompt_version=vision.PROMPT_VERSION,
        schema_version=vision.SCHEMA_VERSION,
        rules_version=vision.RULES_VERSION,
    )
    store.upsert_listing_vision(
        "rent",
        "rental-0",
        {
            "floor_plan_status": "ok",
            "vision_status": "ready",
            "model_id": vision.MODEL_ID,
            "prompt_version": vision.PROMPT_VERSION,
            "schema_version": vision.SCHEMA_VERSION,
            "rules_version": vision.RULES_VERSION,
        },
    )
    return store


def test_continuous_wal_writes_keep_aggregation_cache_valid_within_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = [1000.0]
    utc_now = [datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: mono[0])
    monkeypatch.setattr(dashboard, "_utc_now", lambda: utc_now[0])

    rental_db = tmp_path / "rental.sqlite3"
    vision_db = tmp_path / "vision.sqlite3"
    _seed_source_db(rental_db, "rental", count=3)
    store = _seed_vision_db(vision_db)

    opened_paths: list[str] = []
    agg_calls = [0]
    orig_readonly = dashboard.readonly
    orig_compute = dashboard._compute_vision_aggregation

    @contextmanager
    def traced_readonly(p: str):
        opened_paths.append(str(Path(p).resolve()))
        with orig_readonly(p) as conn:
            yield conn

    def counted_agg(conn, source_items, config):
        agg_calls[0] += 1
        return orig_compute(conn, source_items, config)

    monkeypatch.setattr(dashboard, "readonly", traced_readonly)
    monkeypatch.setattr(dashboard, "_compute_vision_aggregation", counted_agg)

    first = dashboard.vision_status(str(vision_db), {"rental": str(rental_db)})
    assert first["stale"] is False
    assert first["refreshing"] is False
    assert first["refresh_state"] == "fresh"
    assert first["snapshot_age_seconds"] == 0.0
    assert agg_calls[0] == 1
    assert first["businesses"]["rental"]["source_active"] == 3

    # Hold active WAL writers open on both vision.db and rental.db so -wal mutates continuously.
    with closing(sqlite3.connect(vision_db)) as v_writer, closing(
        sqlite3.connect(rental_db)
    ) as r_writer:
        v_writer.execute("PRAGMA journal_mode=WAL")
        r_writer.execute("PRAGMA journal_mode=WAL")
        for step in range(1, 5):
            mono[0] += 3.0
            utc_now[0] += timedelta(seconds=3)
            v_writer.execute(
                "INSERT OR REPLACE INTO image_observation(image_url, status, model_id) VALUES (?, ?, ?)",
                (f"https://img.ljcdn.com/wal-{step}.jpg", "ok", vision.MODEL_ID),
            )
            v_writer.commit()
            r_writer.execute(
                "INSERT INTO listing_current(listing_id,district_id,payload_json,content_hash,"
                "detail_status,detail_captured_at,first_seen_at,last_seen_at,is_active) "
                "VALUES(?,?,?,?,?,?,?,?,1)",
                (
                    f"rental-wal-{step}",
                    "510104",
                    "{}",
                    f"h-{step}",
                    "complete",
                    utc_now[0].isoformat(),
                    utc_now[0].isoformat(),
                    utc_now[0].isoformat(),
                ),
            )
            r_writer.commit()
            wal_file = tmp_path / "vision.sqlite3-wal"
            assert wal_file.exists() and wal_file.stat().st_size > 0

            opened_paths.clear()
            hit = dashboard.vision_status(str(vision_db), {"rental": str(rental_db)})
            assert agg_calls[0] == 1  # Zero full aggregations re-run!
            assert hit["computed_at"] == first["computed_at"]
            assert hit["stale"] is False
            assert hit["refreshing"] is False
            assert hit["refresh_state"] == "fresh"
            assert hit["snapshot_age_seconds"] == pytest.approx(step * 3.0)
            assert hit["businesses"]["rental"]["source_active"] == 3
            # Source DB is not even opened on warm cache hits.
            assert str(rental_db.resolve()) not in opened_paths

            # Caller mutation must not corrupt cached snapshot.
            hit["businesses"]["rental"]["source_active"] = 99999
            hit["photo_vision"]["listing_total"] = 99999
            next_hit = dashboard.vision_status(str(vision_db), {"rental": str(rental_db)})
            assert next_hit["businesses"]["rental"]["source_active"] == 3
            assert next_hit["photo_vision"]["listing_total"] == 0

    # Even after writers close (SQLite auto-checkpoint updates main DB mtime), cache stays valid within TTL.
    mono[0] += 1.0
    utc_now[0] += timedelta(seconds=1)
    assert store.get_observation("https://img.ljcdn.com/wal-1.jpg") is not None
    post_ckpt = dashboard.vision_status(str(vision_db), {"rental": str(rental_db)})
    assert agg_calls[0] == 1
    assert post_ckpt["computed_at"] == first["computed_at"]


def test_heartbeat_liveness_and_runtime_update_immediately_on_cache_hit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = [200.0]
    utc_now = [datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: mono[0])
    monkeypatch.setattr(dashboard, "_utc_now", lambda: utc_now[0])

    vision_db = tmp_path / "vision.sqlite3"
    store = _seed_vision_db(vision_db)
    store.set_meta(
        "dashboard:heartbeat",
        json.dumps(
            {
                "state": "running",
                "updated_at": utc_now[0].isoformat(),
                "provider": "moma",
                "model_id": vision.MODEL_ID,
                "calls_per_minute": 10.0,
            }
        ),
    )
    store.set_meta(
        "photo_dashboard:heartbeat",
        json.dumps(
            {
                "state": "running",
                "updated_at": utc_now[0].isoformat(),
                "provider": "moma",
                "model_id": vision.MODEL_ID,
                "calls_per_minute": 8.0,
            }
        ),
    )

    agg_calls = [0]
    orig_compute = dashboard._compute_vision_aggregation

    def counted_agg(conn, source_items, config):
        agg_calls[0] += 1
        return orig_compute(conn, source_items, config)

    monkeypatch.setattr(dashboard, "_compute_vision_aggregation", counted_agg)

    first = dashboard.vision_status(str(vision_db), {})
    assert agg_calls[0] == 1
    assert first["worker_state"] == "running"
    assert first["heartbeat_age_seconds"] == pytest.approx(0.0)
    assert first["runtime"]["calls_per_minute"] == 10.0
    assert first["photo_vision"]["worker_state"] == "running"
    assert first["photo_vision"]["runtime"]["calls_per_minute"] == 8.0

    # Update DB heartbeats & batch metrics within TTL -> immediately reflected!
    mono[0] += 2.0
    utc_now[0] += timedelta(seconds=2)
    store.set_meta(
        "dashboard:heartbeat",
        json.dumps(
            {
                "state": "paused_storage",
                "updated_at": utc_now[0].isoformat(),
                "provider": "moma",
                "model_id": vision.MODEL_ID,
                "disk_free_gib": 1.2,
                "calls_per_minute": 12.5,
            }
        ),
    )
    store.set_meta(
        "dashboard:batch",
        json.dumps({"model_calls": 4, "url_cache_hit": 16, "attempted": 4, "calls_per_minute": 12.5}),
    )
    store.set_meta(
        "photo_dashboard:heartbeat",
        json.dumps(
            {
                "state": "outside_window",
                "updated_at": utc_now[0].isoformat(),
                "window_start": "09:00",
                "window_end": "21:00",
                "within_window": False,
            }
        ),
    )

    second = dashboard.vision_status(str(vision_db), {})
    assert agg_calls[0] == 1  # Still cached!
    assert second["computed_at"] == first["computed_at"]
    assert second["worker_state"] == "paused_storage"
    assert second["heartbeat"]["disk_free_gib"] == 1.2
    assert second["runtime"]["calls_per_minute"] == 12.5
    assert second["cache_hit_rate"] == pytest.approx(0.8)
    assert second["photo_vision"]["worker_state"] == "outside_window"
    assert second["photo_vision"]["runtime"]["within_window"] is False

    # Advance wall clock > 90s while keeping mono within TTL -> liveness becomes stale immediately!
    utc_now[0] += timedelta(seconds=95)
    mono[0] += 1.0
    third = dashboard.vision_status(str(vision_db), {})
    assert agg_calls[0] == 1
    assert third["worker_state"] == "stale"
    assert third["heartbeat_age_seconds"] == pytest.approx(95.0)
    assert third["photo_vision"]["worker_state"] == "stale"
    assert third["photo_vision"]["heartbeat_age_seconds"] == pytest.approx(95.0)


def test_stale_while_revalidate_honestly_marks_stale_and_updates_next_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = [500.0]
    utc_now = [datetime(2026, 12, 2, 10, 0, 0, tzinfo=UTC)]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: mono[0])
    monkeypatch.setattr(dashboard, "_utc_now", lambda: utc_now[0])

    vision_db = tmp_path / "vision.sqlite3"
    store = _seed_vision_db(vision_db)

    first = dashboard.vision_status(str(vision_db), {})
    t0_iso = utc_now[0].isoformat()
    assert first["computed_at"] == t0_iso
    assert first["image_observation_counts"] == {"ok": 1}
    assert first["stale"] is False
    assert first["refreshing"] is False
    assert first["refresh_state"] == "fresh"

    # Write a new observation and advance beyond TTL.
    store.upsert_observation("https://img.ljcdn.com/new-err.jpg", status="error", error="e404", model_id="m1")
    mono[0] += dashboard._VISION_AGG_TTL_SECONDS + 2.0
    utc_now[0] += timedelta(seconds=int(dashboard._VISION_AGG_TTL_SECONDS) + 2)
    t1_iso = utc_now[0].isoformat()

    bg_entered = threading.Event()
    bg_release = threading.Event()
    orig_compute = dashboard._compute_vision_aggregation
    calls = [0]

    def gated_agg(conn, source_items, config):
        calls[0] += 1
        bg_entered.set()
        assert bg_release.wait(timeout=5.0)
        return orig_compute(conn, source_items, config)

    monkeypatch.setattr(dashboard, "_compute_vision_aggregation", gated_agg)

    # Expired request returns immediately with old snapshot, honest computed_at, and refreshing=True.
    stale_resp = dashboard.vision_status(str(vision_db), {})
    assert stale_resp["computed_at"] == t0_iso  # Old stats are NEVER disguised with t1_iso!
    assert stale_resp["image_observation_counts"] == {"ok": 1}
    assert stale_resp["stale"] is True
    assert stale_resp["refreshing"] is True
    assert stale_resp["refresh_state"] == "refreshing"
    assert stale_resp["snapshot_age_seconds"] == pytest.approx(dashboard._VISION_AGG_TTL_SECONDS + 2.0)

    assert bg_entered.wait(timeout=5.0)

    # A concurrent request while refresh is in flight must NOT spawn a duplicate refresh.
    concurrent_stale = dashboard.vision_status(str(vision_db), {})
    assert concurrent_stale["computed_at"] == t0_iso
    assert concurrent_stale["stale"] is True
    assert concurrent_stale["refreshing"] is True
    assert calls[0] == 1

    bg_release.set()
    assert dashboard._wait_for_vision_refresh(timeout=5.0)
    assert calls[0] == 1

    # Next request sees the refreshed aggregation with the new computed_at!
    mono[0] += 1.0
    fresh_resp = dashboard.vision_status(str(vision_db), {})
    assert fresh_resp["computed_at"] == t1_iso
    assert fresh_resp["image_observation_counts"] == {"ok": 1, "error": 1}
    assert fresh_resp["stale"] is False
    assert fresh_resp["refreshing"] is False
    assert fresh_resp["refresh_state"] == "fresh"
    assert fresh_resp["snapshot_age_seconds"] == pytest.approx(1.0)


def test_singleflight_cold_and_expired_concurrent_requests_aggregate_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = [10.0]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: mono[0])

    vision_db = tmp_path / "vision.sqlite3"
    store = _seed_vision_db(vision_db)

    entered = threading.Event()
    release = threading.Event()
    calls = [0]
    count_lock = threading.Lock()
    orig_compute = dashboard._compute_vision_aggregation

    def slow_agg(conn, source_items, config):
        with count_lock:
            calls[0] += 1
        entered.set()
        assert release.wait(timeout=5.0)
        return orig_compute(conn, source_items, config)

    monkeypatch.setattr(dashboard, "_compute_vision_aggregation", slow_agg)

    results: list[dict] = []
    errors: list[BaseException] = []

    def worker():
        try:
            results.append(dashboard.vision_status(str(vision_db), {}))
        except sqlite3.Error as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    assert entered.wait(timeout=5.0)
    # Wait briefly until other threads are queued on the singleflight event.
    deadline = threading.Event()
    deadline.wait(0.05)
    release.set()
    for t in threads:
        t.join(timeout=5.0)

    assert not errors
    assert len(results) == 6
    assert calls[0] == 1
    assert all(r["available"] is True and r["image_observation_counts"] == {"ok": 1} for r in results)
    assert len({r["computed_at"] for r in results}) == 1

    # Now test 6 concurrent expired requests -> only 1 background refresh!
    store.upsert_observation("https://img.ljcdn.com/2.jpg", status="miss", model_id="m1")
    mono[0] += dashboard._VISION_AGG_TTL_SECONDS + 1.0
    entered.clear()
    release.clear()
    results.clear()

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert not errors
    assert len(results) == 6
    assert all(r["stale"] is True and r["refreshing"] is True for r in results)
    assert entered.wait(timeout=5.0)
    assert calls[0] == 2  # Exactly one more aggregation (background singleflight)!
    release.set()
    assert dashboard._wait_for_vision_refresh(timeout=5.0)

    after = dashboard.vision_status(str(vision_db), {})
    assert after["stale"] is False
    assert after["image_observation_counts"] == {"ok": 1, "miss": 1}


def test_cold_failure_and_async_refresh_failure_recover_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = [100.0]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: mono[0])

    vision_db = tmp_path / "vision.sqlite3"
    store = _seed_vision_db(vision_db)

    orig_compute = dashboard._compute_vision_aggregation
    fail_mode = [True]
    attempts = [0]

    def flaky_agg(conn, source_items, config):
        attempts[0] += 1
        if fail_mode[0]:
            raise sqlite3.OperationalError("simulated transient lock")
        return orig_compute(conn, source_items, config)

    monkeypatch.setattr(dashboard, "_compute_vision_aggregation", flaky_agg)

    # 1. Cold-start failure must propagate, leave cache/inflight clean, and allow immediate recovery.
    with pytest.raises(sqlite3.OperationalError, match="simulated transient lock"):
        dashboard.vision_status(str(vision_db), {})
    assert attempts[0] == 1
    assert len(dashboard._VISION_CACHE) == 0
    assert len(dashboard._VISION_INFLIGHT) == 0

    fail_mode[0] = False
    ok_resp = dashboard.vision_status(str(vision_db), {})
    assert attempts[0] == 2
    assert ok_resp["available"] is True
    assert ok_resp["image_observation_counts"] == {"ok": 1}
    assert ok_resp["refresh_error"] is None

    # 2. Expired background refresh failure keeps valid old snapshot, marks error, and retries on next call.
    store.upsert_observation("https://img.ljcdn.com/recovered.jpg", status="error", error="e1", model_id="m1")
    fail_mode[0] = True
    mono[0] += dashboard._VISION_AGG_TTL_SECONDS + 1.0

    stale_trigger = dashboard.vision_status(str(vision_db), {})
    assert stale_trigger["stale"] is True
    assert stale_trigger["refreshing"] is True
    assert dashboard._wait_for_vision_refresh(timeout=5.0)
    assert attempts[0] == 3

    # Next call sees the sanitized refresh_error and triggers a retry refresh.
    fail_mode[0] = False
    mono[0] += 1.0
    retry_trigger = dashboard.vision_status(str(vision_db), {})
    assert retry_trigger["stale"] is True
    assert retry_trigger["refreshing"] is True
    assert retry_trigger["refresh_error"] == "OperationalError"
    assert retry_trigger["image_observation_counts"] == {"ok": 1}
    assert dashboard._wait_for_vision_refresh(timeout=5.0)
    assert attempts[0] == 4

    recovered = dashboard.vision_status(str(vision_db), {})
    assert recovered["stale"] is False
    assert recovered["refreshing"] is False
    assert recovered["refresh_state"] == "fresh"
    assert recovered["refresh_error"] is None
    assert recovered["image_observation_counts"] == {"ok": 1, "error": 1}


def test_source_disappear_appear_replace_and_config_changes_never_mix_caches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = [300.0]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: mono[0])

    rental_db = tmp_path / "rental.sqlite3"
    sale_db = tmp_path / "sale.sqlite3"
    vision_db = tmp_path / "vision.sqlite3"
    _seed_source_db(rental_db, "rental", count=4)
    _seed_vision_db(vision_db)

    # 1. Source exists -> cached source_active == 4; sale missing -> None.
    res1 = dashboard.vision_status(str(vision_db), {"rental": str(rental_db), "sale": str(sale_db)})
    assert res1["businesses"]["rental"]["source_active"] == 4
    assert res1["businesses"]["sale"]["source_active"] is None

    # 2. Source disappears -> MUST NOT serve stale cached 4 within TTL!
    rental_db.unlink()
    for suffix in ("-wal", "-shm"):
        p = tmp_path / f"rental.sqlite3{suffix}"
        if p.exists():
            p.unlink()
    res_missing_src = dashboard.vision_status(
        str(vision_db), {"rental": str(rental_db), "sale": str(sale_db)}
    )
    assert res_missing_src["businesses"]["rental"]["source_active"] is None
    assert res_missing_src["businesses"]["rental"]["stored_listing_results"] is None
    assert res_missing_src["businesses"]["rental"]["ready_count"] is None

    # 3. Source recreated with different row count (and missing sale created) -> immediately observed!
    _seed_source_db(rental_db, "rental", count=2)
    _seed_source_db(sale_db, "sale", count=5)
    res_recreated = dashboard.vision_status(
        str(vision_db), {"rental": str(rental_db), "sale": str(sale_db)}
    )
    assert res_recreated["businesses"]["rental"]["source_active"] == 2
    assert res_recreated["businesses"]["sale"]["source_active"] == 5

    # 4. Source configuration dict changed (rental-only vs rental+sale) -> never mixes caches!
    res_subset = dashboard.vision_status(str(vision_db), {"rental": str(rental_db)})
    assert set(res_subset["businesses"].keys()) == {"rental"}
    res_both = dashboard.vision_status(str(vision_db), {"rental": str(rental_db), "sale": str(sale_db)})
    assert set(res_both["businesses"].keys()) == {"rental", "sale"}

    # 5. Model / provider / window config change -> uses distinct cache key and updates immediately!
    assert res_both["businesses"]["rental"]["current_version_results"] == 1
    monkeypatch.setattr(vision, "MODEL_ID", "audit-model-v2")
    res_new_model = dashboard.vision_status(
        str(vision_db), {"rental": str(rental_db), "sale": str(sale_db)}
    )
    assert res_new_model["businesses"]["rental"]["current_version_results"] == 0
    assert res_new_model["runtime"]["model_id"] == "audit-model-v2"

    monkeypatch.setenv("VISION_WINDOW_START", "08:30")
    monkeypatch.setenv("VISION_WINDOW_END", "20:30")
    res_new_win = dashboard.vision_status(
        str(vision_db), {"rental": str(rental_db), "sale": str(sale_db)}
    )
    assert res_new_win["runtime"]["window_start"] == "08:30"
    assert res_new_win["runtime"]["window_end"] == "20:30"

    # 6. Vision DB deleted -> immediately unavailable, never serves old cached snapshot!
    vision_db.unlink()
    for suffix in ("-wal", "-shm"):
        p = tmp_path / f"vision.sqlite3{suffix}"
        if p.exists():
            p.unlink()
    res_no_vision = dashboard.vision_status(
        str(vision_db), {"rental": str(rental_db), "sale": str(sale_db)}
    )
    assert res_no_vision["available"] is False
    assert res_no_vision["reason"] == "vision_db_missing"
    assert res_no_vision["refresh_state"] == "unavailable"
    assert res_no_vision["businesses"] == {}


def test_bounded_cache_lru_and_bounded_refresh_threads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = [100.0]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: mono[0])
    monkeypatch.setattr(dashboard, "_VISION_CACHE_MAX_ENTRIES", 4)
    monkeypatch.setattr(dashboard, "_VISION_MAX_REFRESH_WORKERS", 2)

    dbs = []
    for i in range(6):
        db = tmp_path / f"v_{i}.sqlite3"
        store = ArchiveVisionStore(str(db))
        store.upsert_observation(f"https://img.ljcdn.com/{i}.jpg", status="ok", model_id="m1")
        dbs.append(str(db))

    # Populate 6 distinct DBs with max entries = 4 -> cache remains bounded at 4 (LRU kept 2..5).
    for db in dbs:
        dashboard.vision_status(db, {})
    assert len(dashboard._VISION_CACHE) == 4

    # Touch db[2] so it moves to MRU before inserting db[0] again.
    dashboard.vision_status(dbs[2], {})
    dashboard.vision_status(dbs[0], {})
    assert len(dashboard._VISION_CACHE) == 4
    cached_paths = {entry.vision_path_str for entry in dashboard._VISION_CACHE.values()}
    assert str(Path(dbs[2]).resolve()) in cached_paths
    assert str(Path(dbs[0]).resolve()) in cached_paths

    # Expire all cached entries and hold background refreshes on a gate to verify thread cap = 2.
    mono[0] += dashboard._VISION_AGG_TTL_SECONDS + 5.0
    bg_gate = threading.Event()
    max_concurrent = [0]
    active_now = [0]
    lock = threading.Lock()
    orig_compute = dashboard._compute_vision_aggregation

    def bounded_agg(conn, source_items, config):
        with lock:
            active_now[0] += 1
            max_concurrent[0] = max(max_concurrent[0], active_now[0])
        try:
            assert bg_gate.wait(timeout=5.0)
            return orig_compute(conn, source_items, config)
        finally:
            with lock:
                active_now[0] -= 1

    monkeypatch.setattr(dashboard, "_compute_vision_aggregation", bounded_agg)

    r_first = dashboard.vision_status(dbs[0], {})
    r_second = dashboard.vision_status(dbs[2], {})
    r_capped = dashboard.vision_status(dbs[4], {})
    assert r_first["refreshing"] is True and r_first["refresh_state"] == "refreshing"
    assert r_second["refreshing"] is True and r_second["refresh_state"] == "refreshing"
    # Third distinct key while 2 workers are busy must NOT exceed worker cap!
    assert r_capped["stale"] is True
    assert r_capped["refreshing"] is False
    assert r_capped["refresh_state"] == "stale"
    assert dashboard._VISION_BG_ACTIVE <= 2

    bg_gate.set()
    assert dashboard._wait_for_vision_refresh(timeout=5.0)
    assert max_concurrent[0] <= 2
    assert dashboard._VISION_BG_ACTIVE == 0
    assert len(dashboard._VISION_INFLIGHT) == 0

    # Now slot is free, so dbs[4] can refresh cleanly!
    r_retry = dashboard.vision_status(dbs[4], {})
    assert r_retry["refreshing"] is True
    assert dashboard._wait_for_vision_refresh(timeout=5.0)
    assert dashboard.vision_status(dbs[4], {})["stale"] is False


def test_in_place_schema_reset_and_truncation_invalidate_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = [100.0]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: mono[0])

    vision_db = tmp_path / "vision.sqlite3"
    _seed_vision_db(vision_db)
    first = dashboard.vision_status(str(vision_db), {})
    assert first["image_observation_counts"] == {"ok": 1}

    # In-place DDL reset (same inode!) must invalidate immediately via PRAGMA schema_version.
    with closing(sqlite3.connect(vision_db)) as conn, conn:
        conn.execute("DROP TABLE image_observation")
        conn.execute(
            "CREATE TABLE image_observation (image_url TEXT PRIMARY KEY, status TEXT, model_id TEXT, error TEXT)"
        )
        conn.execute(
            "INSERT INTO image_observation(image_url, status, model_id) VALUES ('https://img.ljcdn.com/x.jpg', 'miss', 'm1')"
        )
    after_ddl = dashboard.vision_status(str(vision_db), {})
    assert after_ddl["image_observation_counts"] == {"miss": 1}

    # In-place truncation / smaller DB overwrite (same inode!) invalidates via min_size guard.
    smaller_db = tmp_path / "smaller.sqlite3"
    ArchiveVisionStore(str(smaller_db)).set_meta("init", "1")
    vision_db.write_bytes(smaller_db.read_bytes())
    after_shrink = dashboard.vision_status(str(vision_db), {})
    assert after_shrink["image_observation_counts"] == {}

    # Verify read-only cache never writes or creates missing DBs, and sidecars update immediately.
    missing_v = tmp_path / "never_created" / "vision.sqlite3"
    missing_s = tmp_path / "never_created" / "rental.sqlite3"
    res_missing = dashboard.vision_status(str(missing_v), {"rental": str(missing_s)})
    assert res_missing["available"] is False
    assert res_missing["refresh_state"] == "unavailable"
    assert not (tmp_path / "never_created").exists()


def test_concurrent_cold_failure_singleflight_and_midflight_db_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mono = [100.0]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: mono[0])

    vision_db = tmp_path / "vision.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"
    _seed_source_db(rental_db, "rental", count=3)
    store = _seed_vision_db(vision_db)

    # 1. Concurrent cold-start failure runs once, fails all waiters cleanly, and recovers next call.
    entered = threading.Event()
    release = threading.Event()
    calls = [0]
    lock = threading.Lock()
    orig_compute = dashboard._compute_vision_aggregation
    should_fail = [True]

    def gated_flaky(conn, source_items, config):
        with lock:
            calls[0] += 1
        entered.set()
        assert release.wait(timeout=5.0)
        if should_fail[0]:
            raise sqlite3.OperationalError("cold failure")
        return orig_compute(conn, source_items, config)

    monkeypatch.setattr(dashboard, "_compute_vision_aggregation", gated_flaky)

    errs: list[BaseException] = []
    out: list[dict] = []

    def call():
        try:
            out.append(dashboard.vision_status(str(vision_db), {"rental": str(rental_db)}))
        except sqlite3.Error as exc:
            errs.append(exc)

    threads = [threading.Thread(target=call) for _ in range(4)]
    for t in threads:
        t.start()
    assert entered.wait(timeout=5.0)
    threading.Event().wait(0.05)
    release.set()
    for t in threads:
        t.join(timeout=5.0)

    assert len(errs) == 4
    assert calls[0] == 1
    assert len(dashboard._VISION_CACHE) == 0
    assert len(dashboard._VISION_INFLIGHT) == 0

    should_fail[0] = False
    ok = dashboard.vision_status(str(vision_db), {"rental": str(rental_db)})
    assert ok["available"] is True and ok["businesses"]["rental"]["source_active"] == 3
    assert calls[0] == 2

    # 2. If source DB is replaced while background refresh is in flight, old refresh does not poison new cache.
    store.upsert_observation("https://img.ljcdn.com/mid.jpg", status="error", error="e1", model_id="m1")
    mono[0] += dashboard._VISION_AGG_TTL_SECONDS + 1.0
    entered.clear()
    release.clear()

    stale_res = dashboard.vision_status(str(vision_db), {"rental": str(rental_db)})
    assert stale_res["stale"] is True and stale_res["refreshing"] is True
    assert entered.wait(timeout=5.0)

    # Replace rental.db with a 1-row DB while old background refresh is paused!
    rental_db.unlink()
    for suffix in ("-wal", "-shm"):
        p = tmp_path / f"rental.sqlite3{suffix}"
        if p.exists():
            p.unlink()
    _seed_source_db(rental_db, "rental", count=1)

    release.set()
    assert dashboard._wait_for_vision_refresh(timeout=5.0)

    after_replace = dashboard.vision_status(str(vision_db), {"rental": str(rental_db)})
    assert after_replace["businesses"]["rental"]["source_active"] == 1
    assert after_replace["image_observation_counts"]["error"] == 1


def test_vision_status_http_contract_and_transient_503_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.infrastructure.settings import Settings
    from app.main import create_app
    from fastapi.testclient import TestClient

    rental_db = tmp_path / "rental.sqlite3"
    sale_db = tmp_path / "sale.sqlite3"
    vision_db = tmp_path / "vision.sqlite3"
    _seed_source_db(rental_db, "rental", count=2)
    _seed_source_db(sale_db, "sale", count=1)
    _seed_vision_db(vision_db)
    monkeypatch.setenv("CC_ARCHIVE_VISION_DB_PATH", str(vision_db))

    app = create_app(
        Settings(
            upstream_profile="unconfigured",
            rental_archive_enabled=False,
            sale_archive_enabled=False,
            session_watchdog_enabled=False,
            rental_archive_db_path=str(rental_db),
            sale_archive_db_path=str(sale_db),
        )
    )

    fail_first = [True]
    orig_compute = dashboard._compute_vision_aggregation

    def fail_once(conn, source_items, config):
        if fail_first[0]:
            fail_first[0] = False
            raise sqlite3.OperationalError("transient busy")
        return orig_compute(conn, source_items, config)

    monkeypatch.setattr(dashboard, "_compute_vision_aggregation", fail_once)

    with TestClient(app) as client:
        err_resp = client.get("/api/v1/archive/vision/status")
        assert err_resp.status_code == 503
        assert err_resp.json()["detail"]["code"] == "VISION_DASHBOARD_UNAVAILABLE"

        ok_resp = client.get("/api/v1/archive/vision/status")
        assert ok_resp.status_code == 200
        assert ok_resp.headers["cache-control"] == "no-store"
        body = ok_resp.json()
        assert body["available"] is True
        assert body["stale"] is False
        assert body["refreshing"] is False
        assert body["refresh_state"] == "fresh"
        assert body["refresh_error"] is None
        assert body["businesses"]["rental"]["source_active"] == 2
        assert body["businesses"]["sale"]["source_active"] == 1

