"""Behavioral acceptance for bounded standalone worker (no remote network)."""
import json
import os
import subprocess
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import sqlite3
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from test_archive_vision_boundaries import source, runner, model, av, ArchiveVisionStore
from test_client_rebuild_acceptance import Reply, server


def wait_for_result(worker):
    end = time.monotonic() + 3
    while worker.last_metrics is None and time.monotonic() < end:
        time.sleep(.01)
    assert worker.last_metrics is not None


def test_watch_holds_lock_while_idle_and_rebuild_cannot_write(tmp_path):
    s, v = tmp_path/"s.db", tmp_path/"v.db"
    source(s, "r", 1)
    calls = []
    first = runner(s, None, v, calls, 1)
    first.poll_interval = 60
    first.start()
    try:
        wait_for_result(first)
        with pytest.raises(RuntimeError, match="already running"):
            runner(s, None, v, [], 1).run_once()
        with pytest.raises(RuntimeError, match="already running"):
            av.rebuild_derived(str(s), None, str(v))
        assert len(calls) == 1
    finally:
        first.stop()
    assert not first._thread.is_alive()
    assert runner(s, None, v, [], 1).run_once()["cache_hit"] == 1


def test_storage_pause_never_creates_vision_or_calls_network(tmp_path, monkeypatch):
    s, v = tmp_path/"s.db", tmp_path/"v.db"
    source(s, "r", 1)
    calls = []
    worker = runner(s, None, v, calls, 1)
    monkeypatch.setattr(av.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    result = worker.run_once()
    assert result["status"] == "paused_storage" and result["attempted"] == 0
    assert not v.exists() and not calls


@pytest.mark.parametrize("kind", ["no_source", "missing_source"])
def test_invalid_watch_start_fails_synchronously(tmp_path, kind):
    s = tmp_path/"missing.db" if kind == "missing_source" else None
    worker = av.ArchiveVisionRunner(str(s) if s else None, None, str(tmp_path/"v.db"), model_caller=model)
    with pytest.raises((ValueError, FileNotFoundError)):
        worker.start()
    assert worker._thread is None
    assert not (tmp_path/"v.db").exists()


def test_multi_image_listing_resumes_without_error_for_unattempted_image(tmp_path):
    s, v = tmp_path/"s.db", tmp_path/"v.db"
    source(s, "r", 1)
    payload = {"listing_id":"r000000","list":{"floor_plan_image_url":"https://img.ljcdn.com/a.jpg"},
               "detail":{"prospect":{"floor_plan_url":"https://img.ljcdn.com/b.jpg"}}}
    with sqlite3.connect(s) as conn:
        conn.execute("UPDATE listing_current SET payload_json=?", (json.dumps(payload),))
    calls = []
    worker = runner(s, None, v, calls, 1)
    one = worker.run_once()
    st = ArchiveVisionStore(str(v))
    assert one["attempted"] == 1 and one["pending"] == 1
    assert st.get_observation("https://img.ljcdn.com/b.jpg") is None
    assert st.get_listing_vision("rent", "r000000")["vision_status"] == "stale"
    two = worker.run_once()
    assert two["attempted"] == 1 and len(set(calls)) == 2
    assert st.get_listing_vision("rent", "r000000")["vision_status"] == "ready"


def test_shared_request_spacing_applies_to_retry(monkeypatch):
    clock, sent = [100.], []
    monkeypatch.setenv("VISION_PROVIDER", "nim")
    monkeypatch.setenv("NVIDIA_API_KEY", "offline-dummy")
    monkeypatch.setattr(av, "_MODEL_LAST_REQUEST", 0.)
    monkeypatch.setattr(av.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(av.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0]+seconds))
    def request(*args, **kwargs):
        sent.append(clock[0])
        assert kwargs["timeout"] == 22.
        if len(sent) == 1:
            raise urllib.error.HTTPError("http://127.0.0.1/model", 429, "rate", {"Retry-After":".25"}, None)
        return Reply(model(None)[3])
    monkeypatch.setattr(urllib.request, "urlopen", request)
    assert av.default_call_model(b"\xff\xd8fake", min_request_interval=4.) is not None
    assert sent == [100., 104.]

def test_real_cli_limit_is_whole_invocation_cap(tmp_path, server):
    endpoint, calls = server
    src, target = tmp_path/"source.db", tmp_path/"target.db"
    source(src, "r", 3)
    with sqlite3.connect(src) as conn:
        for i in range(3):
            payload = {"listing_id": f"r{i:06d}", "list": {"floor_plan_image_url": endpoint+f"/p{i}.jpg"}}
            conn.execute("UPDATE listing_current SET payload_json=? WHERE listing_id=?", (json.dumps(payload), f"r{i:06d}"))
    env = os.environ.copy()
    env["NVIDIA_API_KEY"] = "offline-contract-dummy"
    env["NVIDIA_API_BASE"] = endpoint+"/v1/chat/completions"
    p = subprocess.run([sys.executable, "-m", "app.application.archive_vision", "--rental-db", str(src),
                        "--vision-db", str(target), "--backfill", "--limit", "1", "--batch-size", "20",
                        "--min-free-gib", "0"], cwd=Path(__file__).resolve().parents[2],
                       env=env, capture_output=True, text=True, timeout=15)
    assert p.returncode == 0, p.stderr
    assert len([c for c in calls if c[0] == "GET"]) == 1
    assert len([c for c in calls if c[0] == "POST"]) == 1
    assert json.loads(p.stdout)["attempted"] == 1
    with sqlite3.connect(target) as conn:
        assert conn.execute("SELECT COUNT(*) FROM image_observation WHERE status='error'").fetchone()[0] == 0


@pytest.mark.parametrize("status", ["paused_storage", "ok"])
def test_main_returns_success_when_signal_requests_shutdown(tmp_path, monkeypatch, status):
    import signal
    import threading
    handlers = {}
    def register(sig, handler):
        previous = handlers.get(sig, signal.SIG_DFL)
        handlers[sig] = handler
        return previous
    monkeypatch.setattr(av.signal, "signal", register)
    class Worker:
        def __init__(self, *args, **kwargs):
            self._stop_event = threading.Event()
        def run(self, **kwargs):
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            return {"status": status, "has_failure": False}
    monkeypatch.setattr(av, "ArchiveVisionRunner", Worker)
    monkeypatch.setattr(sys, "argv", ["archive_vision", "--vision-db", str(tmp_path/"v.db"), "--watch"])
    assert av.main() is None


def test_parse_window_clock_and_within_work_window_boundaries(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.application import archive_vision_backend as backend

    sh = ZoneInfo("Asia/Shanghai")
    assert backend.parse_window_clock("09:00").hour == 9
    assert backend.parse_window_clock("21:00").minute == 0
    assert backend.parse_window_clock("9:00").hour == 9
    for bad in (None, "", "  ", "24:00", "09:60", "09:00:00", "abc", "-1:00"):
        assert backend.parse_window_clock(bad) is None

    # Empty / None means unrestricted
    night = datetime(2026, 11, 26, 23, 30, 0, tzinfo=sh)
    assert backend.within_work_window(None, None, now=night) is True
    assert backend.within_work_window("", "21:00", now=night) is True
    assert backend.within_work_window("09:00", None, now=night) is True

    # Daytime window [09:00, 21:00) Asia/Shanghai
    assert backend.within_work_window("09:00", "21:00", now=datetime(2026, 11, 26, 8, 59, 59, tzinfo=sh)) is False
    assert backend.within_work_window("09:00", "21:00", now=datetime(2026, 11, 26, 9, 0, 0, tzinfo=sh)) is True
    assert backend.within_work_window("09:00", "21:00", now=datetime(2026, 11, 26, 20, 59, 59, tzinfo=sh)) is True
    assert backend.within_work_window("09:00", "21:00", now=datetime(2026, 11, 26, 21, 0, 0, tzinfo=sh)) is False

    # Overnight window [21:00, 09:00) and [09:00, 01:00)
    assert backend.within_work_window("21:00", "09:00", now=datetime(2026, 11, 26, 20, 59, 59, tzinfo=sh)) is False
    assert backend.within_work_window("21:00", "09:00", now=datetime(2026, 11, 26, 21, 0, 0, tzinfo=sh)) is True
    assert backend.within_work_window("21:00", "09:00", now=datetime(2026, 11, 27, 8, 59, 59, tzinfo=sh)) is True
    assert backend.within_work_window("21:00", "09:00", now=datetime(2026, 11, 27, 9, 0, 0, tzinfo=sh)) is False
    assert backend.within_work_window("09:00", "01:00", now=datetime(2026, 11, 27, 0, 59, 59, tzinfo=sh)) is True
    assert backend.within_work_window("09:00", "01:00", now=datetime(2026, 11, 27, 1, 0, 0, tzinfo=sh)) is False

    # Env fallback and explicit overrides
    monkeypatch.delenv("VISION_WINDOW_START", raising=False)
    monkeypatch.delenv("VISION_WINDOW_END", raising=False)
    assert backend.resolve_vision_window() == (None, None)
    monkeypatch.setenv("VISION_WINDOW_START", "09:00")
    monkeypatch.setenv("VISION_WINDOW_END", "21:00")
    assert backend.resolve_vision_window() == ("09:00", "21:00")
    assert backend.resolve_vision_window("08:00", None) == ("08:00", "21:00")
    assert backend.resolve_vision_window("", "") == (None, None)


def test_archive_vision_runner_outside_window_zero_network_and_preserves_history(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.application import archive_dashboard as dashboard

    sh = ZoneInfo("Asia/Shanghai")
    s, v = tmp_path / "s.db", tmp_path / "v.db"
    source(s, "r", 1)

    downloads = []
    model_calls = []

    def down(url):
        downloads.append(url)
        return b"\xff\xd8" + url.encode()

    def mod(blob):
        model_calls.append(blob)
        return model(blob)

    # 1. Missing vision DB outside window: zero network calls, no DB created, exits 0 status
    outside_now = datetime(2026, 11, 26, 21, 0, 0, tzinfo=sh)
    w_out = av.ArchiveVisionRunner(
        str(s), None, str(v),
        batch_size=5, min_free_gib=0,
        downloader=down, model_caller=mod,
        window_start="09:00", window_end="21:00",
        now=lambda: outside_now,
    )
    res_out = w_out.run(watch=False)
    assert res_out["status"] == "outside_window"
    assert res_out["attempted"] == 0
    assert res_out["within_window"] is False
    assert downloads == [] and model_calls == []
    assert not v.exists()
    assert (tmp_path / "v.db.status.json").exists()

    # 2. Run inside window to populate DB and last_success_at
    inside_now = datetime(2026, 11, 26, 14, 0, 0, tzinfo=sh)
    w_in = av.ArchiveVisionRunner(
        str(s), None, str(v),
        batch_size=5, min_free_gib=0,
        downloader=down, model_caller=mod,
        window_start="09:00", window_end="21:00",
        now=lambda: inside_now,
    )
    res_in = w_in.run(watch=False)
    assert res_in["status"] == "ok" and res_in["attempted"] == 1
    assert res_in["within_window"] is True
    hb_before = json.loads(ArchiveVisionStore(str(v)).get_meta("dashboard:heartbeat"))
    saved_success = hb_before["last_success_at"]
    assert saved_success is not None

    # 3. Watch mode outside window reports outside_window, preserves last_success_at, and stops promptly
    w_watch = av.ArchiveVisionRunner(
        str(s), None, str(v),
        batch_size=5, poll_interval=60, min_free_gib=0,
        downloader=down, model_caller=mod,
        window_start="09:00", window_end="21:00",
        now=lambda: outside_now,
    )
    w_watch.start()
    try:
        deadline = time.monotonic() + 3.0
        st = None
        while time.monotonic() < deadline:
            st = dashboard.vision_status(str(v), {"rental": str(s)})
            if st["worker_state"] == "outside_window":
                break
            time.sleep(0.02)
        assert st is not None and st["worker_state"] == "outside_window"
        assert st["runtime"]["window_start"] == "09:00"
        assert st["runtime"]["window_end"] == "21:00"
        assert st["runtime"]["within_window"] is False
        assert st["heartbeat"]["last_success_at"] == saved_success
        assert len(downloads) == 1 and len(model_calls) == 1
    finally:
        started_stop = time.monotonic()
        w_watch.stop()
        assert time.monotonic() - started_stop < 2.0


def test_archive_vision_cli_window_flags_exit_zero_outside_window(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    sh = ZoneInfo("Asia/Shanghai")
    # Pick a 1-minute window guaranteed NOT to contain current Asia/Shanghai time
    now_sh = datetime.now(sh)
    bad_hour = (now_sh.hour + 12) % 24
    win_start = f"{bad_hour:02d}:00"
    win_end = f"{bad_hour:02d}:05"

    s, v = tmp_path / "s.db", tmp_path / "v.db"
    source(s, "r", 1)
    env = os.environ.copy()
    env.pop("NVIDIA_API_KEY", None)
    env.pop("NIM_API_KEY", None)
    p = subprocess.run(
        [
            sys.executable, "-m", "app.application.archive_vision",
            "--rental-db", str(s), "--vision-db", str(v),
            "--backfill", "--min-free-gib", "0",
            "--window-start", win_start, "--window-end", win_end,
        ],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["status"] == "outside_window"
    assert out["attempted"] == 0
    assert not v.exists()
