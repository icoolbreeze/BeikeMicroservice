"""Integration, security-boundary, and UI tests for the unified BeikeMicroservice management workbench."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import enterprise_launcher as el  # noqa: E402
from scripts import generate_architecture_dashboard as gen  # noqa: E402


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_req(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: float = 3.0,
) -> tuple[int, dict[str, str], bytes]:
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def _http_get(url: str, headers: dict[str, str] | None = None, timeout: float = 3.0) -> tuple[int, dict[str, str], bytes]:
    return _http_req(url, method="GET", headers=headers, timeout=timeout)


@contextmanager
def _run_uvicorn_app(app: Any):
    import uvicorn

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = int(sock.getsockname()[1])
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            code, _, _ = _http_get(f"http://127.0.0.1:{port}/api/v1/health", timeout=0.5)
            if code in (200, 404):
                break
        except Exception:
            pass
        time.sleep(0.05)
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        try:
            sock.close()
        except OSError:
            pass


@contextmanager
def _import_service_isolated(service_rel: str):
    svc_dir = str((REPO_ROOT / service_rel).resolve())
    saved_modules = {
        k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")
    }
    for k in list(saved_modules):
        sys.modules.pop(k, None)
    sys.path.insert(0, svc_dir)
    try:
        yield
    finally:
        for k in [m for m in sys.modules if m == "app" or m.startswith("app.")]:
            sys.modules.pop(k, None)
        sys.modules.update(saved_modules)
        try:
            sys.path.remove(svc_dir)
        except ValueError:
            pass


def _create_minimal_client_map_dbs(base_dir: Path) -> dict[str, Path]:
    geo = base_dir / "geo_master.sqlite3"
    idx = base_dir / "public_map_index.sqlite3"
    icm = base_dir / "internal_code_map.sqlite3"
    share = base_dir / "share_collections.sqlite3"
    with sqlite3.connect(geo) as c:
        c.executescript(
            """
            CREATE TABLE geo_districts (district_id TEXT PRIMARY KEY, name TEXT NOT NULL, center_lat REAL, center_lng REAL, border_text TEXT, updated_at TEXT NOT NULL);
            CREATE TABLE geo_bizcircles (bizcircle_id TEXT PRIMARY KEY, district_id TEXT, name TEXT NOT NULL, center_lat REAL, center_lng REAL, border_text TEXT, updated_at TEXT NOT NULL);
            CREATE TABLE geo_subway_lines (line_id TEXT PRIMARY KEY, name TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
            CREATE TABLE geo_subway_stations (station_id TEXT PRIMARY KEY, line_id TEXT NOT NULL, name TEXT NOT NULL, lat REAL NOT NULL, lng REAL NOT NULL, seq INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
            CREATE TABLE geo_communities (community_key TEXT PRIMARY KEY, resblock_id TEXT, name TEXT NOT NULL, alias TEXT, district_id TEXT, district_name TEXT, biz_circle TEXT, lat REAL, lng REAL, source TEXT, updated_at TEXT NOT NULL);
            CREATE TABLE community_profiles (community_key TEXT PRIMARY KEY, updated_at TEXT NOT NULL);
            CREATE TABLE community_subway_edges (community_key TEXT NOT NULL, station_id TEXT NOT NULL, line_id TEXT NOT NULL, line_name TEXT NOT NULL, station_name TEXT NOT NULL, distance_m INTEGER NOT NULL, walk_minutes INTEGER NOT NULL, PRIMARY KEY (community_key, station_id));
            CREATE TABLE geo_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO geo_districts VALUES ('510104', '锦江', 30.65, 104.08, NULL, '2026-12-01T00:00:00Z');
            INSERT INTO geo_subway_lines VALUES ('line1', '1号线', 1, '2026-12-01T00:00:00Z');
            INSERT INTO geo_meta VALUES ('static_synced_at', '2026-12-01T00:00:00Z');
            """
        )
    with sqlite3.connect(idx) as c:
        c.executescript(
            """
            CREATE TABLE public_listings (
                public_code TEXT PRIMARY KEY, biz_type TEXT NOT NULL, community_key TEXT, community_name TEXT,
                district_id TEXT, district_name TEXT, biz_circle TEXT, lat REAL, lng REAL,
                price_num REAL, area_sqm REAL, layout_text TEXT, floor_band TEXT, total_floors INTEGER,
                decoration TEXT, orientation TEXT, title TEXT, cover_url TEXT, tags_json TEXT,
                vision_json TEXT, is_active INTEGER NOT NULL DEFAULT 1, is_publishable INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO index_meta VALUES ('built_at', '2026-12-01T00:00:00Z');
            INSERT INTO index_meta VALUES ('publishable_ready', '1');
            """
        )
    with sqlite3.connect(icm) as c:
        c.executescript(
            """
            CREATE TABLE public_code_map (
                public_code TEXT PRIMARY KEY, biz_type TEXT NOT NULL, raw_listing_id TEXT NOT NULL,
                created_at TEXT NOT NULL, UNIQUE(biz_type, raw_listing_id)
            );
            """
        )
    with sqlite3.connect(share) as c:
        c.executescript(
            """
            CREATE TABLE share_collections (
                short_id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT, subtitle TEXT,
                default_biz TEXT NOT NULL DEFAULT 'rental', config_json TEXT NOT NULL,
                pinned_codes_json TEXT NOT NULL DEFAULT '[]', view_count INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, expires_at TEXT
            );
            CREATE TABLE poi_geo_cache (
                query_norm TEXT PRIMARY KEY, raw_query TEXT NOT NULL, is_negative INTEGER NOT NULL DEFAULT 0,
                results_json TEXT NOT NULL, hit_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, last_hit_at TEXT
            );
            INSERT INTO share_collections VALUES (
                'DEMO1234', 'agent_custom', '演示方案', NULL, 'rental', '{}', '[]', 0, 1,
                '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z', NULL
            );
            """
        )
    return {"geo": geo, "idx": idx, "icm": icm, "share": share}


class ManagementWorkbenchTests(unittest.TestCase):
    def test_prober_fixed_origins_fallback_18020_and_proxy_isolation(self) -> None:
        # Reject non-127.0.0.1 URLs and invalid port overrides
        with self.assertRaises(ValueError):
            el._loopback_http_get("http://example.com/api/v1/health", 0.5)
        with self.assertRaises(ValueError):
            el.ServiceStatusProber(port_overrides={"unknown_key": 9000})
        with self.assertRaises(ValueError):
            el.ServiceStatusProber(port_overrides={"crm_primary": 70000})

        # Case 1: 8020 occupied by unrelated service, 18020 has crm_connector, 8010 store_media, 8030 map
        def fake_fetch_fallback(url: str, _timeout: float) -> tuple[int, bytes]:
            if url == "http://127.0.0.1:8020/api/v1/health":
                return 200, json.dumps({"status": "ok", "service": "other-app"}).encode()
            if url == "http://127.0.0.1:18020/api/v1/health":
                return 200, json.dumps(
                    {"status": "ok", "service": "crm_connector", "connection_state": "ready", "credential_valid": True}
                ).encode()
            if url == "http://127.0.0.1:8010/api/v1/health":
                return 200, json.dumps({"status": "ok", "service": "store_media"}).encode()
            if url == "http://127.0.0.1:8030/api/v1/health":
                return 200, json.dumps(
                    {"code": 0, "message": "ok", "data": {"status": "ok", "mode": "offline", "availability": "ready"}}
                ).encode()
            raise ConnectionRefusedError("down")

        prober1 = el.ServiceStatusProber(fetcher=fake_fetch_fallback)
        res1 = prober1.probe_all()
        self.assertTrue(res1["ports"]["crm_primary"]["occupied"])
        self.assertFalse(res1["ports"]["crm_primary"]["reachable"])
        self.assertEqual(res1["resolved"]["crm_direct_base"], "http://127.0.0.1:18020")
        self.assertEqual(res1["resolved"]["crm_direct_kind"], "fallback_18020")
        self.assertEqual(res1["resolved"]["client_map_admin_base"], "http://127.0.0.1:18020")
        self.assertEqual(res1["resolved"]["store_media_base"], "http://127.0.0.1:8010")
        self.assertEqual(res1["resolved"]["client_map_public_base"], "http://127.0.0.1:8030")
        self.assertIsNone(res1["resolved"]["property_verification_base"])

        # Case 2: 8020 and 18020 are BOTH offline; only 8080 store_media proxy is online with healthy CRM upstream
        def fake_fetch_proxy_only(url: str, _timeout: float) -> tuple[int, bytes]:
            if url == "http://127.0.0.1:8080/api/v1/health":
                return 200, json.dumps({"status": "ok", "service": "store_media"}).encode()
            if url == "http://127.0.0.1:8080/api/v1/archive/rental/status":
                return 200, json.dumps({"enabled": True, "listing_total": 10}).encode()
            raise ConnectionRefusedError("down")

        prober2 = el.ServiceStatusProber(fetcher=fake_fetch_proxy_only)
        res2 = prober2.probe_all()
        self.assertIsNone(res2["resolved"]["crm_direct_base"])
        # CRITICAL SECURITY BOUNDARY: client_map_admin_base must NEVER fall back to 8080/store_media
        self.assertIsNone(res2["resolved"]["client_map_admin_base"])
        self.assertEqual(res2["resolved"]["store_media_base"], "http://127.0.0.1:8080")
        self.assertTrue(res2["resolved"]["store_crm_proxy_ready"])
        self.assertEqual(res2["resolved"]["archive_embed_base"], "http://127.0.0.1:8080")
        self.assertTrue(res2["resolved"]["archive_via_proxy"])
        self.assertEqual(res2["resolved"]["crm_login_base"], "http://127.0.0.1:8080")

        # Case 3: 18080 SSH store tunnel online while 8020/18020/8010/8080 offline -> isolation still holds
        def fake_fetch_store_tunnel(url: str, _timeout: float) -> tuple[int, bytes]:
            if url == "http://127.0.0.1:18080/api/v1/health":
                return 200, json.dumps({"status": "ok", "service": "store_media"}).encode()
            if url == "http://127.0.0.1:18080/api/v1/archive/rental/status":
                return 200, json.dumps({"enabled": True, "listing_total": 5}).encode()
            raise ConnectionRefusedError("down")

        prober3 = el.ServiceStatusProber(fetcher=fake_fetch_store_tunnel)
        res3 = prober3.probe_all()
        self.assertEqual(res3["resolved"]["store_media_base"], "http://127.0.0.1:18080")
        self.assertEqual(res3["resolved"]["store_media_kind"], "tunnel_18080")
        self.assertIsNone(res3["resolved"]["client_map_admin_base"])
        self.assertIsNone(res3["resolved"]["crm_direct_base"])
        self.assertEqual(res3["resolved"]["archive_embed_base"], "http://127.0.0.1:18080")
        self.assertTrue(res3["resolved"]["archive_via_proxy"])

        # Case 4: _loopback_http_get never follows redirects and rejects userinfo trick URLs
        with self.assertRaises(ValueError):
            el._loopback_http_get("http://127.0.0.1:80@evil.example/api/v1/health", 0.5)

        class _RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "https://evil.example/exfil")
                self.end_headers()

        redir_srv = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        redir_port = redir_srv.server_address[1]
        threading.Thread(target=redir_srv.serve_forever, daemon=True).start()
        try:
            code, _ = el._loopback_http_get(f"http://127.0.0.1:{redir_port}/api/v1/health", 1.0)
            self.assertEqual(code, 302)
        finally:
            redir_srv.shutdown()
            redir_srv.server_close()

    def test_launcher_http_hosting_allowlist_and_cors(self) -> None:
        self.assertFalse(el.is_loopback_listener_host("0.0.0.0"))
        self.assertFalse(el.is_loopback_listener_host("::"))
        self.assertTrue(el.is_loopback_listener_host("127.0.0.1"))
        self.assertTrue(el.is_loopback_listener_host("localhost"))

        with tempfile.TemporaryDirectory() as tmp:
            dash_html = Path(tmp) / "architecture-dashboard.html"
            gen.build_dashboard(dash_html)

            resolver_calls = 0
            remote_fetcher_calls = 0

            def _tracked_remote_fetcher() -> bytes | None:
                nonlocal remote_fetcher_calls
                remote_fetcher_calls += 1
                return None

            resolver = el.CredentialResolver(
                local_store_path=Path(tmp) / "missing_cred.bin",
                ssh_host="beike-server",
                remote_fetcher=_tracked_remote_fetcher,
            )
            orig_get = resolver.get

            def _guarded_get(*, force_refresh: bool = False):
                nonlocal resolver_calls
                resolver_calls += 1
                return orig_get(force_refresh=force_refresh)

            resolver.get = _guarded_get  # type: ignore[method-assign]
            tunnel = el.PersistentSocksTunnel(host_alias="")
            launcher = el.EnterpriseLauncher(resolver, tunnel, headless=True)
            prober = el.ServiceStatusProber(fetcher=lambda _u, _t: (_ for _ in ()).throw(ConnectionRefusedError("off")))
            handler = el.make_handler(
                launcher,
                dashboard_path=dash_html,
                prober=prober,
                workbench_port=18999,
            )
            srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{port}"
                st, hdrs, _ = _http_get(f"{base}/")
                self.assertEqual(st, 302)
                self.assertEqual(hdrs.get("location"), "/docs/architecture-dashboard.html")
                self.assertEqual(hdrs.get("x-frame-options"), "SAMEORIGIN")

                st, hdrs, _ = _http_get(f"{base}/workbench")
                self.assertEqual(st, 302)
                self.assertEqual(hdrs.get("location"), "/docs/architecture-dashboard.html#workbench")

                st, hdrs, body = _http_get(f"{base}/docs/architecture-dashboard.html")
                self.assertEqual(st, 200)
                self.assertIn(b"BeikeMicroservice", body)
                self.assertEqual(hdrs.get("x-frame-options"), "SAMEORIGIN")
                self.assertEqual(hdrs.get("content-security-policy"), "frame-ancestors 'self'")
                self.assertEqual(hdrs.get("cross-origin-resource-policy"), "same-origin")
                self.assertNotIn("access-control-allow-origin", hdrs)

                # Same-origin status probe succeeds AND NEVER touches CredentialResolver
                st, hdrs, raw_status = _http_get(
                    f"{base}/api/v1/workbench/services/status",
                    headers={"Origin": base},
                )
                self.assertEqual(st, 200)
                self.assertEqual(resolver_calls, 0)
                self.assertEqual(remote_fetcher_calls, 0)
                self.assertEqual(hdrs.get("access-control-allow-origin"), base)
                self.assertEqual(hdrs.get("x-frame-options"), "SAMEORIGIN")
                self.assertEqual(hdrs.get("cross-origin-resource-policy"), "same-origin")
                payload = json.loads(raw_status.decode("utf-8"))
                self.assertTrue(payload["workbench"]["reachable"])
                self.assertEqual(payload["workbench"]["port"], port)
                self.assertFalse(payload["enterprise_launcher"]["status_checked"])
                self.assertNotIn("authenticated", payload["enterprise_launcher"])
                self.assertNotIn("credential_source", payload["enterprise_launcher"])
                self.assertNotIn("TGC", raw_status.decode("utf-8"))
                self.assertNotIn("password", raw_status.decode("utf-8").lower())

                # Foreign/cross-port/null origins get NO CORS headers and fail OPTIONS/POST
                for bad_origin in ("https://evil.example", "null", "http://127.0.0.1:18025"):
                    st, hdrs, _ = _http_get(
                        f"{base}/api/v1/workbench/services/status",
                        headers={"Origin": bad_origin},
                    )
                    self.assertEqual(st, 200)
                    self.assertNotIn("access-control-allow-origin", hdrs)
                    self.assertNotIn("access-control-allow-private-network", hdrs)

                    st_opt, hdrs_opt, _ = _http_req(
                        f"{base}/api/v1/workbench/enterprise/moma_main/open",
                        method="OPTIONS",
                        headers={"Origin": bad_origin},
                    )
                    self.assertEqual(st_opt, 403)
                    self.assertNotIn("access-control-allow-origin", hdrs_opt)

                    st_post, _, _ = _http_req(
                        f"{base}/api/v1/workbench/enterprise/moma_main/open",
                        method="POST",
                        headers={"Origin": bad_origin},
                    )
                    self.assertEqual(st_post, 403)

                # Foreign / wrong Host headers MUST NOT read workbench HTML, status, or repo files
                for bad_host in (f"evil.example:{port}", "127.0.0.1:9999", f"192.168.1.2:{port}"):
                    for ep in (
                        "/docs/architecture-dashboard.html",
                        "/api/v1/workbench/services/status",
                        "/docs/service-registry.md",
                        "/health",
                    ):
                        st_h, hdrs_h, body_h = _http_get(f"{base}{ep}", headers={"Host": bad_host})
                        self.assertEqual(st_h, 403, f"Expected 403 for Host={bad_host} {ep}, got {st_h}")
                        self.assertNotIn("access-control-allow-origin", hdrs_h)
                        self.assertNotIn(b"BeikeMicroservice", body_h)
                        self.assertNotIn(b"reachable", body_h)

                # Allowlisted repo doc/source file works with same-origin headers; secrets & traversal return 404
                st, hdrs, doc_bytes = _http_get(f"{base}/docs/service-registry.md")
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
                self.assertEqual(hdrs.get("x-frame-options"), "SAMEORIGIN")
                self.assertEqual(hdrs.get("cross-origin-resource-policy"), "same-origin")
                self.assertIn("text/plain", hdrs.get("content-type", ""))
                self.assertIn("服务注册表", doc_bytes.decode("utf-8"))

                for forbidden in (
                    "/services/store_media/.env",
                    "/services/crm_connector/run/credential_store.bin",
                    "/.git/config",
                    "/../AGENTS.md",
                    "/services/crm_connector/.env.example",
                ):
                    st, _, _ = _http_get(f"{base}{forbidden}")
                    self.assertEqual(st, 404, f"Expected 404 for {forbidden}, got {st}")

                # Wildcard 0.0.0.0 listener must also be refused by handler
                wildcard_srv = ThreadingHTTPServer(("0.0.0.0", 0), handler)
                w_port = wildcard_srv.server_address[1]
                threading.Thread(target=wildcard_srv.serve_forever, daemon=True).start()
                try:
                    st_w, _, _ = _http_get(f"http://127.0.0.1:{w_port}/docs/architecture-dashboard.html")
                    self.assertEqual(st_w, 403)
                finally:
                    wildcard_srv.shutdown()
                    wildcard_srv.server_close()

                # Explicit enterprise status call still works when requested directly
                st_ent, _, _ = _http_get(f"{base}/api/v1/workbench/enterprise/status")
                self.assertEqual(st_ent, 200)
                self.assertEqual(resolver_calls, 1)
                self.assertEqual(remote_fetcher_calls, 1)
            finally:
                srv.shutdown()
                srv.server_close()
                launcher.close()

    def test_launch_scripts_offline_and_isolated_loopback(self) -> None:
        ps1 = REPO_ROOT / "scripts" / "open_architecture_dashboard.ps1"
        arch_ps1 = REPO_ROOT / "scripts" / "open_archive_dashboard.ps1"
        inst = REPO_ROOT / "scripts" / "install_architecture_dashboard_shortcut.ps1"
        for p in (ps1, arch_ps1, inst):
            self.assertTrue(p.read_bytes().startswith(b"\xef\xbb\xbf"), f"Missing UTF-8 BOM in {p}")

        # 1. Offline mode (-NoRefresh -NoBrowser -NoLauncher) falls back to local HTML cleanly
        proc_off = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ps1),
                "-NoRefresh",
                "-NoBrowser",
                "-NoLauncher",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(proc_off.returncode, 0, proc_off.stderr)
        self.assertIn("ARCH_DASHBOARD_READY:", proc_off.stdout)
        self.assertIn("architecture-dashboard.html", proc_off.stdout)

        # 2. Isolated loopback port test (never touching 18025/18026) with -NoTunnels & per-port log
        iso_port = _pick_free_port()
        with tempfile.TemporaryDirectory(prefix="beike wb ") as log_tmp:
            try:
                proc_live = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(ps1),
                        "-NoRefresh",
                        "-NoBrowser",
                        "-NoTunnels",
                        "-LauncherPort",
                        str(iso_port),
                        "-FallbackLauncherPort",
                        "0",
                        "-LogDir",
                        log_tmp,
                    ],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=25,
                )
                self.assertEqual(proc_live.returncode, 0, proc_live.stderr)
                expected_url = f"http://127.0.0.1:{iso_port}/docs/architecture-dashboard.html"
                self.assertIn(f"ARCH_DASHBOARD_READY: {expected_url}", proc_live.stdout)
                self.assertTrue((Path(log_tmp) / f"enterprise_launcher_{iso_port}.log").is_file())

                st, _, html_body = _http_get(expected_url)
                self.assertEqual(st, 200)
                self.assertIn("BeikeMicroservice 管理工作台", html_body.decode("utf-8"))

                st, _, svc_body = _http_get(f"http://127.0.0.1:{iso_port}/api/v1/workbench/services/status")
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(svc_body.decode("utf-8"))["workbench"]["reachable"])
            finally:
                kill_cmd = (
                    f"Get-NetTCPConnection -LocalPort {iso_port} -State Listen -ErrorAction SilentlyContinue "
                    "| ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"
                )
                subprocess.run(["powershell.exe", "-NoProfile", "-Command", kill_cmd], capture_output=True, timeout=10)

        # 3. Legacy launcher on primary port -> preserves old process, falls back to secondary port + per-port log,
        #    reuses existing CRM service, does not preempt non-store service on tunnel port, and supports -NoBrowser on open_archive_dashboard.ps1
        class _LegacyAndMockHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                srv_role = getattr(self.server, "role", "legacy")
                if srv_role == "legacy":
                    if self.path == "/health":
                        body = json.dumps({"ok": True, "service": "enterprise-launcher"}).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_response(404)
                    self.end_headers()
                    return
                if srv_role == "crm":
                    if self.path == "/api/v1/health":
                        body = json.dumps({"status": "ok", "service": "crm_connector"}).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    if self.path == "/archive":
                        body = b"<html><title>archive</title><body>archive</body></html>"
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html")
                        self.end_headers()
                        self.wfile.write(body)
                        return
                if srv_role == "other":
                    body = json.dumps({"status": "ok", "service": "other-app"}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        legacy_srv = ThreadingHTTPServer(("127.0.0.1", 0), _LegacyAndMockHandler)
        legacy_srv.role = "legacy"  # type: ignore[attr-defined]
        crm_srv = ThreadingHTTPServer(("127.0.0.1", 0), _LegacyAndMockHandler)
        crm_srv.role = "crm"  # type: ignore[attr-defined]
        other_srv = ThreadingHTTPServer(("127.0.0.1", 0), _LegacyAndMockHandler)
        other_srv.role = "other"  # type: ignore[attr-defined]
        for s in (legacy_srv, crm_srv, other_srv):
            threading.Thread(target=s.serve_forever, daemon=True).start()

        legacy_port = legacy_srv.server_address[1]
        crm_mock_port = crm_srv.server_address[1]
        other_port = other_srv.server_address[1]
        fb_port = _pick_free_port()
        closed_p = _pick_free_port()

        with tempfile.TemporaryDirectory(prefix="beike wb fb ") as log_tmp2:
            try:
                proc_fb = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(ps1),
                        "-NoRefresh",
                        "-NoBrowser",
                        "-LauncherPort",
                        str(legacy_port),
                        "-FallbackLauncherPort",
                        str(fb_port),
                        "-CrmPrimaryPort",
                        str(crm_mock_port),
                        "-CrmFallbackPort",
                        "0",
                        "-StoreLocalPort",
                        str(closed_p),
                        "-StoreProxyPort",
                        str(closed_p),
                        "-StoreTunnelPort",
                        str(other_port),
                        "-SshHost",
                        "127.0.0.1",
                        "-LogDir",
                        log_tmp2,
                    ],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=25,
                )
                self.assertEqual(proc_fb.returncode, 0, proc_fb.stderr)
                fb_url = f"http://127.0.0.1:{fb_port}/docs/architecture-dashboard.html"
                self.assertIn(f"ARCH_DASHBOARD_READY: {fb_url}", proc_fb.stdout)
                self.assertIn(f"TUNNEL_CRM: reused_{crm_mock_port}", proc_fb.stdout)
                self.assertIn(f"TUNNEL_STORE: port_conflict_{other_port}", proc_fb.stdout)
                self.assertTrue((Path(log_tmp2) / f"enterprise_launcher_{fb_port}.log").is_file())
                self.assertFalse((Path(log_tmp2) / "enterprise_launcher.log").exists())

                # Legacy server and other-app remain alive untouched
                st_leg, _, _ = _http_get(f"http://127.0.0.1:{legacy_port}/health")
                self.assertEqual(st_leg, 200)
                st_oth, _, _ = _http_get(f"http://127.0.0.1:{other_port}/api/v1/health")
                self.assertEqual(st_oth, 200)

                # Enterprise status & open endpoint reachable on current workbench fallback origin
                st_ent, _, _ = _http_get(f"http://127.0.0.1:{fb_port}/api/v1/workbench/enterprise/status")
                self.assertEqual(st_ent, 200)

                # open_archive_dashboard.ps1 -NoBrowser reuses mock CRM and prints legacy /archive URL
                proc_arch = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(arch_ps1),
                        "-LocalPort",
                        str(crm_mock_port),
                        "-FallbackPort",
                        str(closed_p),
                        "-NoBrowser",
                    ],
                    cwd=REPO_ROOT,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=15,
                )
                self.assertEqual(proc_arch.returncode, 0, proc_arch.stderr)
                self.assertIn(f"DASHBOARD_READY: http://127.0.0.1:{crm_mock_port}/archive", proc_arch.stdout)
            finally:
                for s in (legacy_srv, crm_srv, other_srv):
                    s.shutdown()
                    s.server_close()
                kill_fb = (
                    f"Get-NetTCPConnection -LocalPort {fb_port} -State Listen -ErrorAction SilentlyContinue "
                    "| ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }"
                )
                subprocess.run(["powershell.exe", "-NoProfile", "-Command", kill_fb], capture_output=True, timeout=10)

    def test_playwright_unified_workbench_e2e_desktop_and_mobile(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cm_dbs = _create_minimal_client_map_dbs(tmp_dir)
            dash_html = REPO_ROOT / "docs" / "architecture-dashboard.html"
            if not dash_html.is_file():
                gen.build_dashboard(dash_html)

            # Build isolated temp FastAPI apps (zero real CRM credentials, zero production DBs)
            with _import_service_isolated("services/crm_connector"):
                from app.infrastructure.settings import Settings as CrmSettings
                from app.main import create_app as create_crm_app

                crm_app = create_crm_app(
                    CrmSettings(
                        upstream_profile="unconfigured",
                        rental_archive_enabled=False,
                        sale_archive_enabled=False,
                        commercial_rental_archive_enabled=False,
                        commercial_sale_archive_enabled=False,
                        session_watchdog_enabled=False,
                        qr_login_auto_start=False,
                        rental_archive_db_path=str(tmp_dir / "rental.sqlite3"),
                        sale_archive_db_path=str(tmp_dir / "sale.sqlite3"),
                        commercial_rental_archive_db_path=str(tmp_dir / "comm_r.sqlite3"),
                        commercial_sale_archive_db_path=str(tmp_dir / "comm_s.sqlite3"),
                        client_map_geo_master_db_path=str(cm_dbs["geo"]),
                        client_map_public_index_db_path=str(cm_dbs["idx"]),
                        client_map_internal_code_map_db_path=str(cm_dbs["icm"]),
                        client_map_share_db_path=str(cm_dbs["share"]),
                        client_map_admin_token="test-admin-secret-xyz",
                    )
                )

            with _run_uvicorn_app(crm_app) as crm_port:
                with _import_service_isolated("services/store_media"):
                    from app.infrastructure.settings import Settings as SmSettings
                    from app.main import create_app as create_sm_app

                    sm_app = create_sm_app(
                        SmSettings(
                            storage_dir=tmp_dir / "sm_storage",
                            bootstrap_admin_username="admin",
                            bootstrap_admin_password="test-password-123",
                            crm_connector_base_url=f"http://127.0.0.1:{crm_port}",
                            roughcast_crawl_enabled=False,
                        )
                    )
                with _import_service_isolated("services/client_map_finder"):
                    from app.infrastructure.settings import Settings as CmfSettings
                    from app.main import create_app as create_cmf_app

                    cmf_app = create_cmf_app(
                        settings=CmfSettings(
                            app_env="dev",
                            geo_master_db_path=str(cm_dbs["geo"]),
                            public_index_db_path=str(cm_dbs["idx"]),
                            internal_code_map_db_path=str(cm_dbs["icm"]),
                            share_db_path=str(cm_dbs["share"]),
                            rate_limit_enabled=False,
                        )
                    )

                with _run_uvicorn_app(sm_app) as store_port, _run_uvicorn_app(cmf_app) as map_port:
                    # Also verify store_media still rejects client-map admin routes
                    code_proxy_cm, _, _ = _http_get(
                        f"http://127.0.0.1:{store_port}/api/v1/archive/client-map/status"
                    )
                    self.assertIn(code_proxy_cm, (404, 405))

                    # Verify old direct endpoints still respond 200
                    for direct_url in (
                        f"http://127.0.0.1:{crm_port}/archive",
                        f"http://127.0.0.1:{crm_port}/login",
                        f"http://127.0.0.1:{store_port}/",
                        f"http://127.0.0.1:{store_port}/featured.html",
                        f"http://127.0.0.1:{map_port}/map",
                        f"http://127.0.0.1:{map_port}/s/DEMO1234",
                    ):
                        c, _, _ = _http_get(direct_url)
                        self.assertEqual(c, 200, f"Old URL failed: {direct_url}")

                    # Start isolated workbench launcher with crm_connector mapped to fallback slot (18020)
                    closed_port = _pick_free_port()
                    resolver = el.CredentialResolver(local_store_path=tmp_dir / "none.bin", ssh_host="")
                    tunnel = el.PersistentSocksTunnel(host_alias="")
                    launcher = el.EnterpriseLauncher(resolver, tunnel, headless=True)
                    prober = el.ServiceStatusProber(
                        port_overrides={
                            "crm_primary": closed_port,
                            "crm_fallback": crm_port,
                            "store_local": store_port,
                            "store_proxy": closed_port,
                            "store_tunnel": closed_port,
                            "client_map_public": map_port,
                            "property_verification": closed_port,
                        }
                    )
                    srv_port = _pick_free_port()
                    handler = el.make_handler(
                        launcher,
                        dashboard_path=dash_html,
                        prober=prober,
                        workbench_port=srv_port,
                    )
                    srv = ThreadingHTTPServer(("127.0.0.1", srv_port), handler)
                    threading.Thread(target=srv.serve_forever, daemon=True).start()

                    try:
                        with sync_playwright() as p:
                            try:
                                browser = p.chromium.launch(channel="msedge", headless=True)
                            except Exception as exc:
                                self.skipTest(f"Edge headless unavailable: {exc}")

                            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                            page = ctx.new_page()
                            page_errors: list[str] = []
                            page.on("pageerror", lambda e: page_errors.append(str(e)))

                            # 1. Open unified workbench root -> redirects to /docs/architecture-dashboard.html
                            page.goto(f"http://127.0.0.1:{srv_port}/", wait_until="load")
                            page.locator("#wbProbeTimePill").filter(has_text="已检测").wait_for(timeout=8000)
                            self.assertEqual(page.locator("#panel-workbench.active").count(), 1)
                            self.assertEqual(page.locator("#wbRefreshServicesBtn").count(), 0)
                            self.assertEqual(page.locator("#wbSharePreviewForm").count(), 0)
                            self.assertEqual(page.locator("#wbDisplayPreviewForm").count(), 0)
                            status_txt = page.locator("#wbStatusGrid").inner_text()
                            self.assertIn("备用", status_txt)
                            self.assertIn("未启动", status_txt)
                            self.assertIn("打开企业系统架构查看登录状态", status_txt)
                            self.assertNotIn("会话就绪", status_txt)
                            self.assertNotIn("待扫码", status_txt)
                            self.assertIn("访客展示、对外分享与独立工具", page.locator("#panel-workbench").inner_text())

                            # 2. Switch to 归档与视觉监控 and verify embedded real archive.html
                            page.locator("#tab-archive").click()
                            page.wait_for_timeout(350)
                            self.assertEqual(page.locator("#panel-archive.active").count(), 1)
                            arch_frame = page.frame_locator("#wb-frame-archive")
                            arch_frame.get_by_text("房源归档与视觉识别监控台").wait_for(timeout=8000)

                            # 3. Switch to 客户地图管理 and unlock with admin token inside iframe
                            page.locator("#tab-client-map").click()
                            page.wait_for_timeout(400)
                            self.assertEqual(page.locator("#panel-client-map.active").count(), 1)
                            cm_frame = page.frame_locator("#wb-frame-client-map")
                            cm_frame.locator("#cm-admin-token-input").wait_for(timeout=8000)
                            cm_frame.locator("#cm-admin-token-input").fill("test-admin-secret-xyz")
                            cm_frame.locator("#cm-admin-token-save").click()
                            cm_frame.get_by_text("空间底座与只读宽表状态").wait_for(timeout=8000)

                            # 4. Switch to CRM 扫码登录 and verify real login.html renders
                            page.locator("#tab-crm-login").click()
                            page.wait_for_timeout(300)
                            self.assertEqual(page.locator("#panel-crm-login.active").count(), 1)
                            login_frame = page.frame_locator("#wb-frame-crm-login")
                            login_frame.locator("h1").get_by_text("扫码登录").wait_for(timeout=8000)

                            # 5. Switch to 门店发布与登录 and log in via store_media RBAC form
                            page.locator("#tab-store-media").click()
                            page.wait_for_timeout(350)
                            self.assertEqual(page.locator("#panel-store-media.active").count(), 1)
                            sm_frame = page.frame_locator("#wb-frame-store-media")
                            sm_frame.locator('#login-form input[name="username"]').fill("admin")
                            sm_frame.locator('#login-form input[name="password"]').fill("test-password-123")
                            sm_frame.locator('#login-form button').click()
                            sm_frame.locator("#welcome").wait_for(state="visible", timeout=8000)
                            self.assertIn("系统管理员", sm_frame.locator("#welcome").inner_text())

                            # 6. Refresh preserves active view & browser Back navigates to previous view
                            page.reload(wait_until="load")
                            page.locator("#wbHeaderConnPill").filter(has_text="工作台服务在线").wait_for(timeout=8000)
                            self.assertEqual(page.locator("#panel-store-media.active").count(), 1)
                            page.frame_locator("#wb-frame-store-media").locator("#welcome").wait_for(state="visible", timeout=8000)
                            page.go_back(wait_until="load")
                            page.wait_for_timeout(200)
                            self.assertEqual(page.locator("#panel-crm-login.active").count(), 1)

                            # 7. Mobile 390x844 layout check across all workspace tabs
                            page.set_viewport_size({"width": 390, "height": 844})
                            for tab_id in ("workbench", "archive", "client-map", "crm-login", "store-media", "overview"):
                                page.locator(f"#tab-{tab_id}").click()
                                page.wait_for_timeout(80)
                                self.assertFalse(
                                    page.evaluate("document.documentElement.scrollWidth > window.innerWidth"),
                                    f"Mobile 390px horizontal overflow on tab {tab_id}",
                                )

                            # 8. Verify offline/proxy-only security boundary: when CRM direct ports are offline
                            # and ONLY store_media proxy is online, client-map MUST NOT embed store_media
                            prober._ports["crm_fallback"] = closed_port
                            prober._ports["store_proxy"] = store_port
                            page.set_viewport_size({"width": 1440, "height": 900})
                            page.goto("about:blank")
                            page.goto(f"http://127.0.0.1:{srv_port}/docs/architecture-dashboard.html#client-map", wait_until="load")
                            page.locator("#wbHeaderConnPill").filter(has_text="工作台服务在线").wait_for(timeout=8000)
                            page.locator("#panel-client-map").get_by_text("严禁通过").wait_for(timeout=8000)
                            self.assertEqual(page.locator("#wb-frame-client-map").count(), 0)
                            cm_panel_txt = page.locator("#panel-client-map").inner_text()
                            self.assertIn("严禁通过", cm_panel_txt)
                            self.assertIn("open_archive_dashboard.ps1", cm_panel_txt)

                            # 9. Verify public map page directly in browser
                            page.goto(f"http://127.0.0.1:{map_port}/map", wait_until="domcontentloaded")
                            self.assertIn("成都地图找房", page.title())

                            browser.close()
                            self.assertEqual(page_errors, [])
                    finally:
                        srv.shutdown()
                        srv.server_close()
                        launcher.close()


if __name__ == "__main__":
    unittest.main()
