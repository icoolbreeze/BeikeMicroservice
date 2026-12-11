"""Unit tests for Moma gateway vision backend and legacy NIM cache transition."""

from __future__ import annotations

import dataclasses
import hashlib
import hmac
import http.server
import io
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from app.application import archive_dashboard as dashboard
from app.application import archive_photo_vision as apv
from app.application import archive_vision as av
from app.application import archive_vision_backend as backend
from app.infrastructure.archive_vision_store import ArchiveVisionStore


def _make_jpeg_bytes() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(out, format="JPEG")
    return out.getvalue()


def _seed_source(
    path: Path,
    listing_id: str,
    payload: dict,
    *,
    district_id: str = "510104",
) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS listing_current ("
            "listing_id TEXT PRIMARY KEY, district_id TEXT, payload_json TEXT, "
            "content_hash TEXT, is_active INTEGER DEFAULT 1)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO listing_current (listing_id, district_id, payload_json, content_hash, is_active) "
            "VALUES (?, ?, ?, ?, 1)",
            (listing_id, district_id, json.dumps(payload), f"hash-{listing_id}"),
        )


def test_provider_resolution_defaults_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VISION_PROVIDER", raising=False)
    monkeypatch.delenv("NVIDIA_API_BASE", raising=False)
    assert backend.resolve_vision_provider() == "moma"

    monkeypatch.setenv("NVIDIA_API_BASE", "http://127.0.0.1:9999/v1/chat/completions")
    assert backend.resolve_vision_provider() == "nim"

    monkeypatch.setenv("VISION_PROVIDER", "moma")
    assert backend.resolve_vision_provider() == "moma"

    monkeypatch.delenv("NVIDIA_API_BASE", raising=False)
    monkeypatch.setenv("VISION_PROVIDER", "nim")
    assert backend.resolve_vision_provider() == "nim"

    monkeypatch.setenv("VISION_PROVIDER", "invalid-provider")
    with pytest.raises(ValueError, match="Unsupported VISION_PROVIDER"):
        backend.resolve_vision_provider()


def test_moma_signed_headers_and_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MOMA_APP_ID", raising=False)
    monkeypatch.delenv("MOMA_HMAC_SECRET", raising=False)
    monkeypatch.delenv("MOMA_API_KEY", raising=False)
    monkeypatch.delenv("MOMA_AI_BASE", raising=False)

    url = backend.resolve_moma_chat_url()
    assert url == "https://app-moma.ke.com/falcon/ai_endpoints/v1/chat/completions"

    headers = backend.build_moma_headers("POST", url, timestamp=1700000000, nonce="deadbeefcafebabe")
    expected_msg = b"POST/falcon/ai_endpoints/v1/chat/completions1700000000deadbeefcafebabe"
    expected_sig = hmac.new(
        backend.DEFAULT_MOMA_HMAC_SECRET.encode("utf-8"),
        expected_msg,
        hashlib.sha256,
    ).hexdigest()
    assert headers["X-Signature"] == expected_sig
    assert headers["X-Timestamp"] == "1700000000"
    assert headers["X-Nonce"] == "deadbeefcafebabe"
    assert headers["X-App-Id"] == backend.DEFAULT_MOMA_APP_ID
    assert headers["Authorization"] == f"Bearer {backend.DEFAULT_MOMA_API_KEY}"

    monkeypatch.setenv("MOMA_AI_BASE", "http://127.0.0.1:18080/custom/v1")
    monkeypatch.setenv("MOMA_APP_ID", "custom-app-id")
    monkeypatch.setenv("MOMA_HMAC_SECRET", "custom-secret")
    monkeypatch.setenv("MOMA_API_KEY", "custom-key")
    custom_url = backend.resolve_moma_chat_url()
    assert custom_url == "http://127.0.0.1:18080/custom/v1/chat/completions"
    custom_headers = backend.build_moma_headers("POST", custom_url, timestamp=1700000123, nonce="00112233")
    custom_sig = hmac.new(
        b"custom-secret",
        b"POST/custom/v1/chat/completions170000012300112233",
        hashlib.sha256,
    ).hexdigest()
    assert custom_headers["X-Signature"] == custom_sig
    assert custom_headers["X-App-Id"] == "custom-app-id"
    assert custom_headers["Authorization"] == "Bearer custom-key"


def test_moma_payload_timeout_fence_stripping_and_retry_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VISION_PROVIDER", raising=False)
    monkeypatch.delenv("NVIDIA_API_BASE", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.setenv("MOMA_AI_BASE", "http://127.0.0.1:18888/falcon/ai_endpoints/v1")
    monkeypatch.setenv("MOMA_REQUEST_MODEL", "gpt-4-turbo")

    seen: list[tuple[dict[str, str], dict, float]] = []
    monkeypatch.setattr(av.time, "sleep", lambda _: None)

    class _Reply(io.BytesIO):
        status = 200
        headers = {}

        def __init__(self, body: dict) -> None:
            super().__init__(json.dumps(body).encode("utf-8"))

    def fake_urlopen(req, timeout=None):
        req_headers = {k.lower(): v for k, v in req.header_items()}
        req_body = json.loads(req.data.decode("utf-8"))
        seen.append((req_headers, req_body, timeout))
        if len(seen) == 1:
            raise urllib.error.HTTPError(req.full_url, 429, "limit", {"Retry-After": "0.1"}, None)
        fenced = '```json\n{"image_kind":"户型图","readability":"readable","labels":["阳台","卧室"]}\n```'
        return _Reply(
            {
                "model": "doubao-seed-1.6-251015",
                "choices": [{"finish_reason": "stop", "message": {"content": fenced}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 9, "total_tokens": 20},
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    stats = av.new_model_stats()
    res = av.default_call_model(b"\xff\xd8fake", telemetry=stats)
    assert res is not None
    assert res[:3] == ("户型图", "readable", ["阳台", "卧室"])
    assert len(seen) == 2
    assert seen[0][2] == 30.0
    assert seen[1][2] == 30.0
    assert "chat_template_kwargs" not in seen[0][1]
    assert seen[0][1]["model"] == "gpt-4-turbo"
    assert seen[0][0]["x-nonce"] != seen[1][0]["x-nonce"]
    assert stats["total_tokens"] == 20


@pytest.fixture
def moma_mock_server():
    blob = _make_jpeg_bytes()
    requests_log: list[dict] = []
    response_mode = {"include_model": True}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests_log.append({"method": "GET", "path": self.path})
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.end_headers()
            self.wfile.write(blob)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            body = json.loads(raw_body.decode("utf-8"))
            hdrs = {k.lower(): v for k, v in self.headers.items()}

            # Verify Moma HMAC signature matches ke_round2_lib contract
            ts = hdrs.get("x-timestamp", "")
            nc = hdrs.get("x-nonce", "")
            sig = hdrs.get("x-signature", "")
            expected_sig = hmac.new(
                backend.DEFAULT_MOMA_HMAC_SECRET.encode("utf-8"),
                f"POST{self.path}{ts}{nc}".encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            assert sig == expected_sig
            assert hdrs.get("x-app-id") == backend.DEFAULT_MOMA_APP_ID
            assert "chat_template_kwargs" not in body
            assert body["model"] == "gpt-4-turbo"

            requests_log.append({"method": "POST", "path": self.path, "headers": hdrs, "body": body})

            if "photo" in self.path or any(
                isinstance(p, dict) and p.get("type") == "text" and "实拍图" in p.get("text", "")
                for p in (body["messages"][1]["content"] if isinstance(body["messages"][1]["content"], list) else [])
            ):
                content_obj = {
                    "property_type": "residential",
                    "scene": "bathroom",
                    "toilet_type": "sitting",
                    "has_smart_toilet": True,
                    "has_wet_dry_separation": True,
                    "has_window": True,
                    "decoration_level": "fine",
                    "condition": "new_clean",
                    "lighting": "bright",
                    "floor_material": "tile",
                    "features": ["坐便器", "智能马桶", "淋浴房"],
                }
            else:
                content_obj = {
                    "image_kind": "户型图",
                    "readability": "readable",
                    "labels": ["阳台", "卧室", "客厅"],
                }

            reply: dict = {
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content_obj, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            }
            if response_mode["include_model"]:
                reply["model"] = "doubao-seed-1.6-251015"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(reply).encode("utf-8"))

        def log_message(self, *args) -> None:
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_port}", requests_log, response_mode
    finally:
        srv.shutdown()
        srv.server_close()


def test_archive_vision_moma_end_to_end_and_no_secret_logs(
    tmp_path: Path,
    moma_mock_server,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    endpoint, requests_log, response_mode = moma_mock_server
    rental_db = tmp_path / "rental.db"
    vision_db = tmp_path / "vision.db"
    _seed_source(
        rental_db,
        "r-moma-1",
        {"listing_id": "r-moma-1", "list": {"floor_plan_image_url": f"{endpoint}/fp1.jpg"}},
    )
    _seed_source(
        rental_db,
        "r-moma-2",
        {"listing_id": "r-moma-2", "list": {"floor_plan_image_url": f"{endpoint}/fp2.jpg"}},
    )

    monkeypatch.delenv("VISION_PROVIDER", raising=False)
    monkeypatch.delenv("NVIDIA_API_BASE", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NIM_API_KEY", raising=False)
    monkeypatch.setenv("MOMA_AI_BASE", f"{endpoint}/falcon/ai_endpoints/v1")

    with caplog.at_level(logging.INFO):
        runner = av.ArchiveVisionRunner(
            str(rental_db),
            None,
            str(vision_db),
            batch_size=10,
            min_free_gib=0.0,
        )
        metrics = runner.run(watch=False)

    assert metrics["success"] == 2
    assert metrics["cache_hit"] == 1
    assert metrics["error"] == 0

    store = ArchiveVisionStore(str(vision_db))
    obs = store.get_observation(f"{endpoint}/fp1.jpg")
    assert obs is not None
    assert obs["model_id"] == "doubao-seed-1.6-251015"
    lv = store.get_listing_vision("rent", "r-moma-1")
    assert lv is not None
    assert lv["model_id"] == "doubao-seed-1.6-251015"
    assert lv["has_balcony"] == 1

    # Also test CLI works without NVIDIA_API_KEY and falls back to doubao-seed-1.6-251015 when response omits model
    response_mode["include_model"] = False
    rental_db2 = tmp_path / "rental2.db"
    vision_db2 = tmp_path / "vision2.db"
    _seed_source(
        rental_db2,
        "r-cli-1",
        {"listing_id": "r-cli-1", "list": {"floor_plan_image_url": f"{endpoint}/fp_cli.jpg"}},
    )
    env = os.environ.copy()
    for key in ("VISION_PROVIDER", "NVIDIA_API_BASE", "NVIDIA_API_KEY", "NIM_API_KEY"):
        env.pop(key, None)
    env["MOMA_AI_BASE"] = f"{endpoint}/falcon/ai_endpoints/v1"
    service_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.application.archive_vision",
            "--rental-db",
            str(rental_db2),
            "--vision-db",
            str(vision_db2),
            "--backfill",
            "--min-free-gib",
            "0",
        ],
        cwd=service_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert ArchiveVisionStore(str(vision_db2)).get_observation(f"{endpoint}/fp_cli.jpg")["model_id"] == "doubao-seed-1.6-251015"

    # Logs must never contain signature, HMAC secret, bearer key, or base64 image data
    combined_logs = caplog.text + proc.stdout + proc.stderr
    post_reqs = [r for r in requests_log if r["method"] == "POST"]
    assert post_reqs
    for req in post_reqs:
        assert req["headers"]["x-signature"] not in combined_logs
    assert backend.DEFAULT_MOMA_HMAC_SECRET not in combined_logs
    assert backend.DEFAULT_MOMA_API_KEY not in combined_logs
    assert "data:image/jpeg;base64" not in combined_logs


def test_archive_photo_vision_moma_e2e_and_no_nim_reuse(
    tmp_path: Path,
    moma_mock_server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint, requests_log, _ = moma_mock_server
    rental_db = tmp_path / "rental.db"
    vision_db = tmp_path / "vision.db"
    photo_url = f"{endpoint}/room_bath.jpg"
    _seed_source(
        rental_db,
        "r-photo-moma",
        {
            "listing_id": "r-photo-moma",
            "detail": {"prospect": {"photos": [{"url": photo_url, "room_name": "卫生间"}]}},
        },
    )

    # Seed a legacy NIM photo observation: photo pipeline must NOT reuse it
    store = ArchiveVisionStore(str(vision_db))
    store.upsert_photo_observation(
        photo_url,
        image_sha256="old-nim-sha",
        room_hint="卫生间",
        scene="bathroom",
        status="ok",
        raw_json=json.dumps({"property_type": "residential", "scene": "bathroom", "features": ["蹲便器"]}),
        derived_json=json.dumps({"property_type": "residential", "scene": "bathroom", "status": "ok"}),
        model_id=backend.NIM_MODEL_ID,
        prompt_version=apv.PHOTO_PROMPT_VERSION,
        schema_version=apv.PHOTO_SCHEMA_VERSION,
        rules_version=apv.PHOTO_RULES_VERSION,
        labeled_at="2026-11-20T00:00:00+00:00",
    )

    monkeypatch.delenv("VISION_PROVIDER", raising=False)
    monkeypatch.delenv("NVIDIA_API_BASE", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.setenv("MOMA_AI_BASE", f"{endpoint}/falcon/ai_endpoints/v1")

    runner = apv.ArchivePhotoVisionRunner(
        str(rental_db),
        None,
        str(vision_db),
        batch_size=10,
        min_free_gib=0.0,
        min_request_interval=0.0,
    )
    metrics = runner.run(watch=False)
    assert metrics["success"] == 1
    assert metrics["cache_hit"] == 0
    assert len([r for r in requests_log if r["method"] == "POST"]) == 1

    pobs = store.get_photo_observation(photo_url)
    assert pobs is not None
    assert pobs["model_id"] == "doubao-seed-1.6-251015"
    lpv = store.get_listing_photo_vision("rent", "r-photo-moma")
    assert lpv is not None
    assert lpv["model_id"] == "doubao-seed-1.6-251015"
    assert lpv["toilet_type"] == "sitting"
    assert lpv["has_smart_toilet"] == 1


def test_legacy_nim_floor_plan_cache_reused_and_invalidated_on_model_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VISION_PROVIDER", raising=False)
    monkeypatch.delenv("NVIDIA_API_BASE", raising=False)

    rental_db = tmp_path / "rental.db"
    vision_db = tmp_path / "vision.db"
    url_ok = "https://img.ljcdn.com/nim_ok.jpg"
    url_miss = "https://img.ljcdn.com/nim_miss.jpg"
    url_sha_dup = "https://img.ljcdn.com/nim_sha_dup.jpg"
    url_err = "https://img.ljcdn.com/nim_err.jpg"

    _seed_source(rental_db, "L1", {"listing_id": "L1", "list": {"floor_plan_image_url": url_ok}})
    _seed_source(rental_db, "L2", {"listing_id": "L2", "list": {"floor_plan_image_url": url_miss}})
    _seed_source(rental_db, "L3", {"listing_id": "L3", "list": {"floor_plan_image_url": url_sha_dup}})
    _seed_source(rental_db, "L4", {"listing_id": "L4", "list": {"floor_plan_image_url": url_err}})

    shared_blob = b"\xff\xd8legacy-nim-blob"
    shared_sha = hashlib.sha256(shared_blob).hexdigest()
    derived_ok = av.derive_labels("户型图", "readable", ["阳台", "卧室"])
    derived_miss = av.derive_labels("实拍", "readable", [])

    store = ArchiveVisionStore(str(vision_db))
    store.upsert_observation(
        url_ok,
        image_sha256=shared_sha,
        image_kind="户型图",
        readability="readable",
        status="ok",
        labels_json=json.dumps(["阳台", "卧室"], ensure_ascii=False),
        derived_json=json.dumps(dataclasses.asdict(derived_ok), ensure_ascii=False),
        model_id=backend.NIM_MODEL_ID,
        prompt_version=av.PROMPT_VERSION,
        schema_version=av.SCHEMA_VERSION,
        rules_version=av.RULES_VERSION,
        labeled_at="2026-11-20T00:00:00+00:00",
    )
    store.upsert_observation(
        url_miss,
        image_sha256="miss-sha",
        image_kind="实拍",
        readability="readable",
        status="miss",
        labels_json="[]",
        derived_json=json.dumps(dataclasses.asdict(derived_miss), ensure_ascii=False),
        model_id=backend.NIM_MODEL_ID,
        prompt_version=av.PROMPT_VERSION,
        schema_version=av.SCHEMA_VERSION,
        rules_version=av.RULES_VERSION,
        labeled_at="2026-11-20T00:00:00+00:00",
    )
    store.upsert_observation(
        url_err,
        status="error",
        error="model_call_failed",
        model_id=backend.NIM_MODEL_ID,
        prompt_version=av.PROMPT_VERSION,
        schema_version=av.SCHEMA_VERSION,
        rules_version=av.RULES_VERSION,
        labeled_at="2026-11-26T23:59:59+00:00",
    )

    calls: list[bytes] = []

    def fake_caller(blob: bytes):
        calls.append(blob)
        return ("户型图", "readable", ["客厅"], {"image_kind": "户型图", "readability": "readable", "labels": ["客厅"]})

    def fake_downloader(url: str) -> bytes:
        if url in (url_ok, url_sha_dup):
            return shared_blob
        return b"\xff\xd8err-blob-" + url.encode()

    runner = av.ArchiveVisionRunner(
        str(rental_db),
        None,
        str(vision_db),
        batch_size=10,
        min_free_gib=0.0,
        downloader=fake_downloader,
        model_caller=fake_caller,
    )
    metrics = runner.run_once()
    # L1 (url_ok) & L2 (url_miss) -> url_cache_hit == 2; L3 (url_sha_dup) -> sha_cache_hit == 1; L4 (nim error) -> model call == 1
    assert metrics["url_cache_hit"] == 2
    assert metrics["sha_cache_hit"] == 1
    assert metrics["model_calls"] == 1
    assert len(calls) == 1
    assert store.get_observation(url_ok)["model_id"] == backend.NIM_MODEL_ID
    assert store.get_observation(url_err)["model_id"] == "doubao-seed-1.6-251015"

    # Dashboard version_count includes both legacy NIM listings and new doubao listings
    status = dashboard.vision_status(str(vision_db), {"rental": str(rental_db)})["businesses"]["rental"]
    assert status["current_version_results"] == 4

    # Monkeypatching av.MODEL_ID to an unknown value MUST invalidate even legacy NIM observations!
    monkeypatch.setattr(av, "MODEL_ID", "different-model-for-audit")
    metrics2 = runner.run_once()
    assert metrics2["cache_hit"] == 1  # L3 hits SHA cache of L1's new different-model-for-audit run
    assert metrics2["url_cache_hit"] == 0
    assert len(calls) == 4  # L1, L2, L4 call model
