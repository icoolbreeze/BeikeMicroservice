"""Dashboard boundaries: freshness, unavailable sources, liveness and safe drill-down."""

from __future__ import annotations

import importlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.application import archive_dashboard as dashboard
from app.application import archive_vision as vision
from app.application.archive_telemetry import WorkerTelemetry, new_model_stats, record_usage
from app.infrastructure.archive_vision_store import ArchiveVisionStore
from app.infrastructure.settings import Settings
from app.main import create_app


def source(path, biz="rental", entries=None):
    module = importlib.import_module("app.infrastructure." + biz + "_archive_store")
    now = datetime.now(UTC)
    entries = entries or [
        ("fresh", "complete", 1, 1),
        ("old", "complete", 20, 1),
        ("failure", "failed", 1, 1),
        ("pending", "none", None, 1),
        ("skipped", "skipped_unsupported", 1, 1),
        ("inactive", "complete", 1, 0),
    ]
    with sqlite3.connect(path) as conn:
        conn.executescript(module._SCHEMA)
        for listing_id, status, days, active in entries:
            captured = (now - timedelta(days=days)).isoformat() if days is not None else None
            payload = {
                "list": {"floor_plan_image_url": "https://img.ljcdn.com/" + listing_id + ".jpg"}
            }
            conn.execute(
                "INSERT INTO listing_current(listing_id,district_id,payload_json,content_hash,"
                "detail_status,detail_captured_at,first_seen_at,last_seen_at,is_active) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    listing_id,
                    "510104",
                    json.dumps(payload),
                    "hash-" + listing_id,
                    status,
                    captured,
                    now.isoformat(),
                    now.isoformat(),
                    active,
                ),
            )


@pytest.mark.parametrize("biz", ["rental", "sale"])
def test_active_freshness_is_disjoint_from_history(tmp_path, biz):
    path = tmp_path / (biz + ".db")
    source(path, biz)
    result = dashboard.archive_snapshot(str(path), 14)
    t = result["totals"]
    assert t["total"] == 6 and t["active"] == 5 and t["inactive"] == 1
    assert t["complete"] == 3
    assert [
        t[k]
        for k in (
            "active_fresh",
            "active_stale",
            "active_failed",
            "active_pending",
            "active_skipped",
        )
    ] == [1] * 5
    assert (
        sum(
            t[k]
            for k in (
                "active_fresh",
                "active_stale",
                "active_failed",
                "active_pending",
                "active_skipped",
                "active_unknown",
            )
        )
        == t["active"]
    )


def test_missing_databases_are_unknown_and_never_created(tmp_path):
    src, target = tmp_path / "missing.db", tmp_path / "missing-vision.db"
    assert dashboard.archive_snapshot(str(src), 14)["totals"] is None
    assert (
        dashboard.issues(str(src), status="failed", district_id=None, page=1, page_size=20)["total"]
        is None
    )
    v = dashboard.vision_status(str(target), {"rental": str(src)})
    assert not v["available"] and v["pending_count"] is None and v["worker_state"] == "unknown"
    assert not list(tmp_path.iterdir())


def test_read_connection_rejects_writes(tmp_path):
    path = tmp_path / "source.db"
    source(path)
    with dashboard.readonly(str(path)) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM listing_current")


def test_future_or_missing_capture_time_is_never_fresh(tmp_path):
    path = tmp_path / "source.db"
    source(path, entries=[("future", "complete", -10, 1), ("missing", "complete", None, 1)])
    counts = dashboard.archive_snapshot(str(path), 14)["totals"]
    assert counts["active_fresh"] == 0 and counts["active_stale"] == 2


def test_issue_pagination_and_sensitive_error_text(tmp_path):
    path = tmp_path / "source.db"
    source(path, entries=[("f" + str(i), "failed", 1, 1) for i in range(23)])
    secret = "Bearer secret-value https://example.test/?token=private"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO crawl_log(kind, listing_id, status, note, requested_at) VALUES(?,?,?,?,?)",
            ("detail", "f0", "error", secret, datetime.now(UTC).isoformat()),
        )
    first = dashboard.issues(str(path), status="failed", district_id="510104", page=1, page_size=20)
    second = dashboard.issues(
        str(path), status="failed", district_id="510104", page=2, page_size=20
    )
    assert first["total"] == second["total"] == 23
    assert len(first["items"]) == 20 and len(second["items"]) == 3
    assert not (
        {r["listing_id"] for r in first["items"]} & {r["listing_id"] for r in second["items"]}
    )
    assert "secret-value" not in json.dumps([first, second])
    assert "https://" not in json.dumps([first, second])


@pytest.mark.parametrize(
    "state,seconds,expected",
    [
        ("running", 0, "running"),
        ("paused_storage", 0, "paused_storage"),
        ("running", 150, "stale"),
        ("idle", 150, "stale"),
        ("stopped", 150, "stopped"),
    ],
)
def test_vision_heartbeat_requires_recency(tmp_path, state, seconds, expected):
    path = str(tmp_path / "vision.db")
    store = ArchiveVisionStore(path)
    store.set_meta(
        "dashboard:heartbeat",
        json.dumps(
            {
                "state": state,
                "updated_at": (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat(),
            }
        ),
    )
    result = dashboard.vision_status(path, {"rental": str(tmp_path / "missing.db")})
    assert result["worker_state"] == expected


def test_storage_pause_sidecar_does_not_create_vision_db(tmp_path):
    path = str(tmp_path / "vision.db")
    with WorkerTelemetry(path, 2) as telemetry:
        telemetry.state("paused_storage", disk_free_gib=0.5)
        telemetry.batch({"status": "paused_storage", "attempted": 0})
        assert not (tmp_path / "vision.db").exists()
        result = dashboard.vision_status(path, {})
        assert result["worker_state"] == "paused_storage" and not result["available"]
    assert dashboard.vision_status(path, {})["worker_state"] == "stopped"


def test_rental_storage_biz_is_rent_and_sources_are_joined(tmp_path):
    src, target = tmp_path / "rental.db", str(tmp_path / "vision.db")
    source(src)
    store = ArchiveVisionStore(target)
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO listing_vision(biz,listing_id,floor_plan_status,vision_status,"
            "model_id,prompt_version,schema_version,rules_version) VALUES(?,?,?,?,?,?,?,?)",
            (
                "rent",
                "fresh",
                "ok",
                "ready",
                vision.MODEL_ID,
                vision.PROMPT_VERSION,
                vision.SCHEMA_VERSION,
                vision.RULES_VERSION,
            ),
        )
    result = dashboard.vision_status(target, {"rental": str(src)})["businesses"]["rental"]
    assert result["source_active"] == 5 and result["stored_listing_results"] == 1
    assert result["current_version_results"] == 1 and result["source_without_summary"] == 4
    assert result["pending_count"] is None and result["effective_valid_count"] is None


def test_real_model_calls_exclude_sha_and_url_cache_hits(tmp_path):
    src, target = tmp_path / "rental.db", str(tmp_path / "vision.db")
    source(src, entries=[("one", "complete", 1, 1), ("two", "complete", 1, 1)])
    calls = []

    def model(blob):
        calls.append(blob)
        return "户型图", "readable", ["阳台"], {}

    worker = vision.ArchiveVisionRunner(
        str(src),
        None,
        target,
        batch_size=10,
        scan_size=20,
        min_free_gib=0,
        downloader=lambda _: b"\xff\xd8same-image",
        model_caller=model,
    )
    first = worker.run_once()
    assert first["model_calls"] == 1 and first["sha_cache_hit"] == 1
    assert first["url_cache_hit"] == 0 and len(calls) == 1
    assert first["total_tokens"] is None
    second = worker.run_once()
    assert second["model_calls"] == 0 and second["url_cache_hit"] == 2
    status = dashboard.vision_status(target, {"rental": str(src)})
    assert status["worker_state"] == "stopped"
    assert status["metrics"]["model_calls"] == 0


def test_usage_is_only_from_provider_response(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "offline-unit-test")
    stats = new_model_stats()

    class Reply:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            content = json.dumps({"image_kind": "户型图", "readability": "readable", "labels": []})
            return json.dumps(
                {
                    "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
                }
            ).encode()

    monkeypatch.setattr(vision.urllib.request, "urlopen", lambda *a, **kw: Reply())
    assert vision.default_call_model(b"\xff\xd8test", telemetry=stats) is not None
    assert (
        stats["total_tokens"] == 10
        and stats["usage_responses"] == 1
        and stats["http_attempts"] == 1
    )
    record_usage(stats, {"prompt_tokens": True, "total_tokens": -4})
    assert stats["total_tokens"] == 10 and stats["prompt_tokens"] == 7


def test_dashboard_api_is_additive_and_read_only(tmp_path, monkeypatch):
    rental, sale = tmp_path / "rental.db", tmp_path / "sale.db"
    source(rental)
    source(sale, "sale")
    for path in (rental, sale):
        with sqlite3.connect(path) as conn:
            conn.execute(
                "UPDATE listing_current SET district_id='999999' WHERE listing_id='failure'"
            )
    monkeypatch.setenv("CC_ARCHIVE_VISION_DB_PATH", str(tmp_path / "missing-vision.db"))
    app = create_app(
        Settings(
            upstream_profile="unconfigured",
            rental_archive_enabled=False,
            sale_archive_enabled=False,
            session_watchdog_enabled=False,
            rental_archive_db_path=str(rental),
            sale_archive_db_path=str(sale),
        )
    )
    with TestClient(app) as client:
        for biz in ("rental", "sale"):
            legacy = client.get("/api/v1/archive/" + biz + "/status").json()
            response = client.get("/api/v1/archive/" + biz + "/dashboard")
            assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
            body = response.json()
            assert body["listing_total"] == legacy["listing_total"] == 6
            assert body["dashboard"]["totals"]["active_fresh"] == 1
            assert sum(row["total"] for row in body["dashboard"]["districts"]) == 6
            assert any(row["district_id"] == "999999" for row in body["dashboard"]["districts"])
            assert client.get("/api/v1/archive/" + biz + "/issues?page_size=51").status_code == 422
        assert client.get("/api/v1/archive/vision/status").json()["available"] is False
        assert client.get("/api/v1/archive/unknown/dashboard").status_code == 422


def test_manual_disable_and_window_wait_are_not_failures():
    assert dashboard.activity({"enabled": False}, {})["state"] == "inactive"
    result = dashboard.activity(
        {"enabled": True, "within_window": False, "connection_state": "auth_required"}, {}
    )
    assert result["state"] == "waiting" and result["reason"] == "outside_window"


def test_future_progress_does_not_claim_healthy():
    status = {"enabled": True, "running": True, "within_window": True, "connection_state": "ready"}
    snapshot = {"last_progress_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}
    assert dashboard.activity(status, snapshot)["state"] == "unknown"


@pytest.mark.parametrize("biz", ["rental", "sale"])
def test_freshness_query_uses_covering_index_without_payload_reads(tmp_path, monkeypatch, biz):
    from contextlib import contextmanager

    path = tmp_path / (biz + ".db")
    source(path, biz)
    statements = []
    original = dashboard.readonly

    @contextmanager
    def traced(value):
        with original(value) as conn:
            if conn:
                conn.set_trace_callback(statements.append)
            yield conn

    monkeypatch.setattr(dashboard, "readonly", traced)
    dashboard.archive_snapshot(str(path), 14)
    aggregation = next(sql for sql in statements if sql.upper().startswith("SELECT DISTRICT_ID"))
    with sqlite3.connect(path) as conn:
        plan = " ".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + aggregation))
    assert "USING COVERING INDEX" in plan
    assert "idx_listing_current_freshness" in plan
    assert not any(sql.startswith("SELECT MAX(detail_captured_at)") for sql in statements)


def test_vision_status_rich_metrics_models_errors_features_and_photo(tmp_path):
    from app.application import archive_photo_vision as photo_vision

    rental, sale = tmp_path / "rental.db", tmp_path / "sale.db"
    target = str(tmp_path / "vision.db")
    source(rental, "rental")
    source(sale, "sale")
    store = ArchiveVisionStore(target)
    store.upsert_observation(
        "https://img.ljcdn.com/doubao-ok.jpg",
        image_kind="户型图",
        readability="readable",
        status="ok",
        model_id="doubao-seed-1.6-251015",
        prompt_version=vision.PROMPT_VERSION,
        schema_version=vision.SCHEMA_VERSION,
        rules_version=vision.RULES_VERSION,
    )
    store.upsert_observation(
        "https://img.ljcdn.com/nim-miss.jpg",
        image_kind="实拍",
        readability="readable",
        status="miss",
        model_id=vision.NIM_MODEL_ID,
        prompt_version=vision.PROMPT_VERSION,
        schema_version=vision.SCHEMA_VERSION,
        rules_version=vision.RULES_VERSION,
    )
    store.upsert_observation(
        "https://img.ljcdn.com/err-1.jpg",
        status="error",
        error="download_http_404",
        model_id="doubao-seed-1.6-251015",
    )
    store.upsert_observation(
        "https://img.ljcdn.com/err-secret.jpg",
        status="error",
        error="https://internal.example.test/?token=super-secret-value",
        model_id="doubao-seed-1.6-251015",
    )
    store.upsert_listing_vision(
        "rent",
        "fresh",
        {
            "floor_plan_status": "ok",
            "vision_status": "ready",
            "use_kind": "住宅",
            "has_balcony": 1,
            "has_garden": 1,
            "has_walk_in_closet": 1,
            "is_duplex": 1,
            "model_id": "doubao-seed-1.6-251015",
            "prompt_version": vision.PROMPT_VERSION,
            "schema_version": vision.SCHEMA_VERSION,
            "rules_version": vision.RULES_VERSION,
        },
    )
    store.upsert_listing_vision(
        "sale",
        "old",
        {
            "floor_plan_status": "conflict",
            "vision_status": "ready",
            "use_kind": "商铺",
            "is_ground_shop": 1,
            "is_street_facing": 1,
            "rooms_conflict": 1,
            "use_conflict": 1,
            "is_photo_not_plan": 1,
            "model_id": vision.NIM_MODEL_ID,
            "prompt_version": vision.PROMPT_VERSION,
            "schema_version": vision.SCHEMA_VERSION,
            "rules_version": vision.RULES_VERSION,
        },
    )
    store.upsert_photo_observation(
        "https://img.ljcdn.com/photo-1.jpg",
        room_hint="卫生间",
        scene="bathroom",
        status="ok",
        model_id="doubao-seed-1.6-251015",
        prompt_version=photo_vision.PHOTO_PROMPT_VERSION,
        schema_version=photo_vision.PHOTO_SCHEMA_VERSION,
        rules_version=photo_vision.PHOTO_RULES_VERSION,
    )
    store.upsert_photo_observation(
        "https://img.ljcdn.com/photo-err.jpg",
        status="error",
        error="download_http_410",
        model_id="doubao-seed-1.6-251015",
    )
    store.upsert_listing_photo_vision(
        "rent",
        "fresh",
        {
            "photo_status": "ready",
            "photo_count": 2,
            "analyzed_photo_count": 2,
            "property_type": "residential",
            "decoration_level": "fine",
            "toilet_type": "sitting",
            "has_smart_toilet": 1,
            "has_wet_dry_separation": 1,
            "has_bright_bathroom": 1,
            "has_washing_machine": 1,
        },
    )
    now_iso = datetime.now(UTC).isoformat()
    store.set_meta(
        "dashboard:heartbeat",
        json.dumps(
            {
                "state": "running",
                "updated_at": now_iso,
                "provider": "moma",
                "model_id": "doubao-seed-1.6-251015",
                "rules_version": vision.RULES_VERSION,
                "prompt_version": vision.PROMPT_VERSION,
                "min_request_interval": 4.0,
                "calls_per_minute": 14.5,
                "disk_free_gib": 12.5,
            }
        ),
    )
    store.set_meta(
        "dashboard:batch",
        json.dumps(
            {
                "computed_at": now_iso,
                "model_calls": 10,
                "url_cache_hit": 30,
                "sha_cache_hit": 5,
                "cache_hit": 35,
                "attempted": 15,
                "batch_elapsed_seconds": 40.0,
                "calls_per_minute": 15.0,
            }
        ),
    )
    store.set_meta(
        "photo_dashboard:heartbeat",
        json.dumps(
            {
                "state": "idle",
                "updated_at": now_iso,
                "provider": "moma",
                "model_id": "doubao-seed-1.6-251015",
                "rules_version": photo_vision.PHOTO_RULES_VERSION,
                "prompt_version": photo_vision.PHOTO_PROMPT_VERSION,
                "min_request_interval": 3.5,
                "calls_per_minute": 12.0,
            }
        ),
    )

    result = dashboard.vision_status(target, {"rental": str(rental), "sale": str(sale)})
    assert result["available"] is True
    assert result["worker_state"] == "running"
    assert result["runtime"]["provider"] == "moma"
    assert result["runtime"]["model_id"] == "doubao-seed-1.6-251015"
    assert result["runtime"]["calls_per_minute"] == 15.0
    assert result["runtime"]["min_request_interval"] == 4.0
    assert result["cache_hit_rate"] == pytest.approx(35 / 45, abs=1e-4)

    models = {m["model_id"]: m for m in result["model_breakdown"]}
    assert models["doubao-seed-1.6-251015"]["total"] == 3
    assert models["doubao-seed-1.6-251015"]["ok"] == 1
    assert models["doubao-seed-1.6-251015"]["error"] == 2
    assert models[vision.NIM_MODEL_ID]["miss"] == 1

    err_json = json.dumps(result["error_breakdown"])
    assert "super-secret-value" not in err_json
    assert "https://" not in err_json
    errs = {e["error"]: e["count"] for e in result["error_breakdown"]}
    assert errs["download_http_404"] == 1
    assert errs["redacted_error"] == 1

    assert result["floor_plan_status_counts"] == {"ok": 1, "conflict": 1}
    assert result["use_kind_counts"] == {"住宅": 1, "商铺": 1}
    assert result["feature_highlights"]["has_balcony"] == 1
    assert result["feature_highlights"]["has_walk_in_closet"] == 1
    assert result["feature_highlights"]["is_ground_shop"] == 1
    assert result["feature_highlights"]["rooms_conflict"] == 1
    assert result["feature_highlights"]["is_warehouse"] == 0

    rent_biz = result["businesses"]["rental"]
    assert rent_biz["ready_count"] == 1
    assert rent_biz["summary_coverage_pct"] == 20.0
    assert rent_biz["ready_rate_pct"] == 20.0
    assert rent_biz["photo_results_count"] == 1
    assert rent_biz["pending_count"] is None and rent_biz["effective_valid_count"] is None

    pv = result["photo_vision"]
    assert pv["available"] is True
    assert pv["worker_state"] == "idle"
    assert pv["observation_counts"] == {"ok": 1, "error": 1}
    assert pv["listing_status_counts"] == {"ready": 1}
    assert pv["property_type_counts"] == {"residential": 1}
    assert pv["decoration_level_counts"] == {"fine": 1}
    assert pv["toilet_type_counts"] == {"sitting": 1}
    assert pv["feature_highlights"]["has_smart_toilet"] == 1
    assert pv["feature_highlights"]["has_wet_dry_separation"] == 1
    assert pv["feature_highlights"]["shop_is_street_level"] == 0


def test_vision_status_empty_and_legacy_schema_without_creating_db(tmp_path):
    empty_target = str(tmp_path / "empty-vision.db")
    ArchiveVisionStore(empty_target).set_meta("init", "1")
    empty_res = dashboard.vision_status(empty_target, {})
    assert empty_res["available"] is True
    assert empty_res["model_breakdown"] == []
    assert empty_res["error_breakdown"] == []
    assert empty_res["feature_highlights"]["has_balcony"] == 0
    assert empty_res["photo_vision"]["available"] is True
    assert empty_res["photo_vision"]["worker_state"] == "not_started"

    legacy_db = tmp_path / "legacy-vision.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.execute(
            "CREATE TABLE image_observation (image_url TEXT PRIMARY KEY, status TEXT, model_id TEXT, error TEXT)"
        )
        conn.execute(
            "CREATE TABLE image_link (biz TEXT NOT NULL, listing_id TEXT NOT NULL, image_url TEXT NOT NULL, source TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE listing_vision (biz TEXT NOT NULL, listing_id TEXT NOT NULL, "
            "floor_plan_status TEXT NOT NULL, vision_status TEXT NOT NULL, has_balcony INTEGER, use_kind TEXT, "
            "model_id TEXT, prompt_version TEXT, schema_version TEXT, rules_version TEXT)"
        )
        conn.execute("CREATE TABLE archive_vision_meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute(
            "INSERT INTO listing_vision VALUES ('rent','r1','ok','ready',1,'住宅','m','p','s','r')"
        )
    legacy_res = dashboard.vision_status(str(legacy_db), {})
    assert legacy_res["available"] is True
    assert legacy_res["feature_highlights"]["has_balcony"] == 1
    assert legacy_res["feature_highlights"]["has_walk_in_closet"] is None
    assert legacy_res["feature_highlights"]["is_warehouse"] is None
    assert legacy_res["photo_vision"]["available"] is False
    assert legacy_res["photo_vision"]["worker_state"] == "not_started"

    missing_db = tmp_path / "never-created.db"
    missing_res = dashboard.vision_status(str(missing_db), {})
    assert missing_res["available"] is False
    assert missing_res["photo_vision"]["available"] is False
    assert missing_res["photo_vision"]["worker_state"] == "not_started"
    assert not missing_db.exists()


def test_vision_status_cache_invalidates_on_db_and_sidecar_change(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(dashboard, "_monotonic", lambda: clock[0])

    target = str(tmp_path / "cached-vision.db")
    store = ArchiveVisionStore(target)
    store.upsert_observation("https://img.ljcdn.com/1.jpg", status="ok", model_id="m1")

    first = dashboard.vision_status(target, {})
    second = dashboard.vision_status(target, {})
    assert first["computed_at"] == second["computed_at"]
    assert first["image_observation_counts"] == second["image_observation_counts"] == {"ok": 1}
    assert second["stale"] is False and second["refresh_state"] == "fresh"

    # Normal incremental DB/WAL write within TTL keeps cached aggregation valid,
    # while heartbeat/sidecar changes reflect immediately.
    store.upsert_observation("https://img.ljcdn.com/2.jpg", status="error", error="e1", model_id="m1")
    store.set_meta(
        "dashboard:heartbeat",
        json.dumps({"state": "running", "updated_at": datetime.now(UTC).isoformat()}),
    )
    within_ttl = dashboard.vision_status(target, {})
    assert within_ttl["computed_at"] == first["computed_at"]
    assert within_ttl["image_observation_counts"] == {"ok": 1}
    assert within_ttl["worker_state"] == "running"
    assert within_ttl["stale"] is False

    # After TTL expires, stale snapshot returns honestly and refreshes asynchronously.
    clock[0] += dashboard._VISION_AGG_TTL_SECONDS + 1.0
    expired = dashboard.vision_status(target, {})
    assert expired["computed_at"] == first["computed_at"]
    assert expired["stale"] is True
    assert expired["refreshing"] is True
    assert expired["refresh_state"] == "refreshing"
    assert dashboard._wait_for_vision_refresh(timeout=5.0)

    refreshed = dashboard.vision_status(target, {})
    assert refreshed["stale"] is False
    assert refreshed["refresh_state"] == "fresh"
    assert refreshed["image_observation_counts"]["error"] == 1

    # Full DB replacement/reset invalidates immediately without waiting for TTL.
    (tmp_path / "cached-vision.db").unlink()
    for suffix in ("-wal", "-shm"):
        side = tmp_path / f"cached-vision.db{suffix}"
        if side.exists():
            side.unlink()
    missing = dashboard.vision_status(target, {})
    assert missing["available"] is False and missing["reason"] == "vision_db_missing"

    recreated = ArchiveVisionStore(target)
    recreated.upsert_observation("https://img.ljcdn.com/3.jpg", status="miss", model_id="m1")
    after_reset = dashboard.vision_status(target, {})
    assert after_reset["available"] is True
    assert after_reset["image_observation_counts"] == {"miss": 1}


def test_photo_worker_telemetry_isolated_from_floor_plan(tmp_path):
    from app.application import archive_photo_vision as photo_vision

    missing_target = str(tmp_path / "photo-sidecar.db")
    with WorkerTelemetry(
        missing_target,
        2.0,
        prefix="photo_dashboard",
        sidecar_suffix=".photo.status.json",
        runtime={"provider": "moma", "model_id": "doubao-seed-1.6-251015", "min_request_interval": 3.5},
    ) as photo_tel:
        photo_tel.state("paused_storage", disk_free_gib=0.4)
        photo_tel.batch({"status": "paused_storage", "attempted": 0})
        assert not (tmp_path / "photo-sidecar.db").exists()
        assert not (tmp_path / "photo-sidecar.db.status.json").exists()
        assert (tmp_path / "photo-sidecar.db.photo.status.json").exists()
        st = dashboard.vision_status(missing_target, {})
        assert st["worker_state"] == "unknown"
        assert st["photo_vision"]["worker_state"] == "paused_storage"
    assert dashboard.vision_status(missing_target, {})["photo_vision"]["worker_state"] == "stopped"

    rental = tmp_path / "rental.db"
    target = str(tmp_path / "shared-vision.db")
    with sqlite3.connect(rental) as conn:
        conn.execute(
            "CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, district_id TEXT, payload_json TEXT, is_active INTEGER DEFAULT 1)"
        )
        payload = {
            "listing_id": "r-both-1",
            "list": {"floor_plan_image_url": "https://img.ljcdn.com/fp.jpg"},
            "detail": {"prospect": {"photos": [{"url": "https://img.ljcdn.com/ph.jpg", "room_name": "客厅"}]}},
        }
        conn.execute("INSERT INTO listing_current VALUES ('r-both-1', '510104', ?, 1)", (json.dumps(payload),))

    fp_worker = vision.ArchiveVisionRunner(
        str(rental),
        None,
        target,
        batch_size=5,
        min_free_gib=0,
        downloader=lambda _: b"\xff\xd8fp",
        model_caller=lambda _: ("户型图", "readable", ["阳台", "卧室"], {}),
    )
    fp_worker.run_once()

    ph_worker = photo_vision.ArchivePhotoVisionRunner(
        str(rental),
        None,
        target,
        batch_size=5,
        min_free_gib=0,
        min_request_interval=3.5,
        downloader=lambda _: b"\xff\xd8ph",
        model_caller=lambda _b, _r: {"property_type": "residential", "scene": "living", "features": ["落地窗"]},
    )
    ph_worker.run(watch=False)

    store = ArchiveVisionStore(target)
    fp_batch = json.loads(store.get_meta("dashboard:batch"))
    ph_batch = json.loads(store.get_meta("photo_dashboard:batch"))
    assert fp_batch["prompt_version"] == vision.PROMPT_VERSION
    assert ph_batch["prompt_version"] == photo_vision.PHOTO_PROMPT_VERSION
    assert fp_batch["min_request_interval"] == 4.0
    assert ph_batch["min_request_interval"] == 3.5
    assert "calls_per_minute" in fp_batch and "calls_per_minute" in ph_batch

    status = dashboard.vision_status(target, {"rental": str(rental)})
    assert status["worker_state"] == "stopped"
    assert status["photo_vision"]["worker_state"] == "stopped"
    assert status["feature_highlights"]["has_balcony"] == 1
    assert status["photo_vision"]["feature_highlights"]["has_floor_to_ceiling_window"] == 1


def test_vision_status_recognizes_outside_window_and_exposes_window_runtime(tmp_path):
    target = str(tmp_path / "window-vision.db")
    store = ArchiveVisionStore(target)
    now_iso = datetime.now(UTC).isoformat()
    store.set_meta(
        "dashboard:heartbeat",
        json.dumps(
            {
                "state": "outside_window",
                "updated_at": now_iso,
                "window_start": "09:00",
                "window_end": "21:00",
                "within_window": False,
                "last_success_at": "2026-11-26T10:00:00+00:00",
            }
        ),
    )
    store.set_meta(
        "photo_dashboard:heartbeat",
        json.dumps(
            {
                "state": "outside_window",
                "updated_at": now_iso,
                "window_start": "09:00",
                "window_end": "21:00",
                "within_window": False,
                "last_success_at": "2026-11-26T10:05:00+00:00",
            }
        ),
    )
    result = dashboard.vision_status(target, {})
    assert result["worker_state"] == "outside_window"
    assert result["runtime"]["window_start"] == "09:00"
    assert result["runtime"]["window_end"] == "21:00"
    assert result["runtime"]["within_window"] is False
    assert result["photo_vision"]["worker_state"] == "outside_window"
    assert result["photo_vision"]["runtime"]["window_start"] == "09:00"
    assert result["photo_vision"]["runtime"]["window_end"] == "21:00"
    assert result["photo_vision"]["runtime"]["within_window"] is False

    # Stale outside_window heartbeat (>90s) must still degrade to stale
    stale_iso = (datetime.now(UTC) - timedelta(seconds=150)).isoformat()
    store.set_meta(
        "dashboard:heartbeat",
        json.dumps({"state": "outside_window", "updated_at": stale_iso}),
    )
    stale_result = dashboard.vision_status(target, {})
    assert stale_result["worker_state"] == "stale"

def test_linked_image_counts_deduplicate_shared_images_and_isolate_businesses(tmp_path):
    target = str(tmp_path / "vision.db")
    store = ArchiveVisionStore(target)
    with store._connect() as conn:
        conn.executemany("INSERT INTO image_observation(image_url,status) VALUES(?,?)",
                         [("shared", "ok"), ("other", "error")])
        conn.executemany("INSERT INTO image_link(biz,listing_id,image_url,source) VALUES(?,?,?,?)",
                         [("rent","a","shared","detail"),("rent","b","shared","detail"),
                          ("sale","c","other","detail")])
        conn.execute("INSERT INTO listing_vision(biz,listing_id,floor_plan_status,vision_status) VALUES(?,?,?,?)",
                     ("rent","a","ok","ready"))
    src = tmp_path / "source.db"
    source(src)
    result = dashboard.vision_status(target, {"rental": str(src)})
    assert result["businesses"]["rental"]["linked_image_status_counts"] == {"ok": 1}
    with store._connect() as conn:
        indexes = {r[1] for r in conn.execute("pragma index_list(image_observation)")}
        assert "idx_observation_url_status" in indexes
        indexes = {r[1] for r in conn.execute("pragma index_list(image_link)")}
        assert "idx_image_link_biz_url" in indexes
