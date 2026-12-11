"""Regression tests for the BeikeMicroservice offline architecture dashboard."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import generate_architecture_dashboard as gen  # noqa: E402


def _extract_embedded_data(html: str) -> dict:
    m = re.search(r"const DATA = (\{.*?\});\s*\n", html, re.S)
    assert m is not None, "Embedded DATA JSON not found in rendered HTML"
    raw = m.group(1).replace("<\\/", "</")
    return json.loads(raw)


class ArchitectureDashboardTests(unittest.TestCase):
    def test_ast_http_and_mcp_extraction_accuracy(self) -> None:
        data = gen.collect_project_data(output_dir=REPO_ROOT / "docs")

        # Count consistency across summary, scan_meta, and payload arrays
        self.assertEqual(len(data["routes"]), data["summary"]["route_count"])
        self.assertEqual(len(data["routes"]), data["scan_meta"]["http"]["effective_route_count"])
        self.assertEqual(len(data["mcp_tools"]), data["summary"]["mcp_tool_count"])
        self.assertEqual(len(data["mcp_tools"]), data["scan_meta"]["mcp"]["total_count"])

        # store_media POST /api/v1/auth/login must be hybrid and shadow router.py::login
        sm_login = [
            r
            for r in data["routes"]
            if r["service"] == "store_media" and r["method"] == "POST" and r["path"] == "/api/v1/auth/login"
        ]
        self.assertEqual(len(sm_login), 1)
        self.assertEqual(sm_login[0]["kind"], "hybrid")
        self.assertEqual(sm_login[0]["file"], "services/store_media/app/main.py")
        self.assertTrue(
            any(
                s["service"] == "store_media"
                and s["path"] == "/api/v1/auth/login"
                and s["shadowed_file"] == "services/store_media/app/api/router.py"
                for s in data["scan_meta"]["http"]["shadowed_routes"]
            )
        )

        # store_media archive proxy must record rental/sale allowlist limitation
        sm_dash_proxy = [
            r
            for r in data["routes"]
            if r["service"] == "store_media" and r["path"] == "/api/v1/archive/{biz}/dashboard"
        ]
        self.assertEqual(len(sm_dash_proxy), 1)
        self.assertEqual(sm_dash_proxy[0]["kind"], "proxy")
        self.assertIn("rental, sale", sm_dash_proxy[0]["runtime_note"])

        # crm-authd (:8021) routes must be captured separately as authd_subservice
        authd_routes = [r for r in data["routes"] if r["kind"] == "authd_subservice"]
        self.assertEqual(
            {r["path"] for r in authd_routes},
            {"/api/v1/auth/status", "/api/v1/auth/poll", "/api/v1/auth/keepalive", "/api/v1/auth/notify"},
        )

        # No fabricated commercial live search HTTP routes or commercial MCP tools
        commercial_routes = [r["path"] for r in data["routes"] if "/listings/commercial/" in r["path"]]
        self.assertEqual(
            set(commercial_routes),
            {"/api/v1/listings/commercial/context", "/api/v1/listings/commercial/filter-options"},
        )
        self.assertTrue(data["scan_meta"]["mcp"]["crm_registry_consistent"])
        self.assertEqual(data["scan_meta"]["mcp"]["commercial_tools_count"], 0)
        self.assertEqual(data["scan_meta"]["mcp"]["by_service"]["property_verification"], 7)

        # StaticFiles mounts must be tracked separately
        mount_services = {m["service"] for m in data["scan_meta"]["http"]["mounts"]}
        self.assertEqual(mount_services, {"store_media", "property_verification"})

    def test_missing_snapshot_file_shows_unknown_not_hardcoded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            missing_doc = tmp_dir / "nonexistent-acceptance.md"
            out_html = tmp_dir / "dashboard.html"
            result = gen.build_dashboard(out_html, snapshot_doc=missing_doc)

            self.assertFalse(result["production_available"])
            self.assertEqual(result["production_parse_status"], "missing_source")
            self.assertIsNone(result["release"])
            self.assertIsNone(result["production_total"])

            html = out_html.read_text(encoding="utf-8")
            self.assertNotIn("281 passed", html)
            self.assertNotIn("commercial-live-", html)

            data = _extract_embedded_data(html)
            prod = data["production"]
            self.assertFalse(prod["available"])
            self.assertIsNone(prod["release"])
            self.assertIsNone(prod["snapshot_time"])
            self.assertIsNone(prod["total_listings"])
            self.assertEqual(len(prod["pipelines"]), 4)
            for pl in prod["pipelines"]:
                self.assertIsNone(pl["total"])
                self.assertIsNone(pl["detail_done"])
                self.assertTrue(pl["strategy"])

    def test_unparseable_and_zero_snapshot_branches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            bad_doc = tmp_dir / "bad.md"
            bad_doc.write_text("# 无关文档\n没有任何版本或表格\n", encoding="utf-8")
            bad_out = tmp_dir / "bad.html"
            bad_res = gen.build_dashboard(bad_out, snapshot_doc=bad_doc)
            self.assertFalse(bad_res["production_available"])
            self.assertEqual(bad_res["production_parse_status"], "parse_failed")
            self.assertIsNone(bad_res["production_total"])

            zero_doc = tmp_dir / "zero-2026-12-03.md"
            zero_doc.write_text(
                "# 归档验收（2026-12-03）\n\n"
                "最新生产版本：test-zero-rel\n\n"
                "北京时间 09:05 的最终快照：\n\n"
                "| 来源 | 归档总数 | 详情完成 |\n"
                "|---|---:|---:|\n"
                "| 住宅租赁 | 0 | 0 |\n"
                "| 住宅买卖 | 0 | 0 |\n"
                "| 商办出租 | 0 | 0 |\n"
                "| 商办出售 | 0 | 0 |\n",
                encoding="utf-8",
            )
            zero_out = tmp_dir / "zero.html"
            zero_res = gen.build_dashboard(zero_out, snapshot_doc=zero_doc)
            self.assertTrue(zero_res["production_available"])
            self.assertEqual(zero_res["production_parse_status"], "ok")
            self.assertEqual(zero_res["release"], "test-zero-rel")
            self.assertEqual(zero_res["production_total"], 0)
            data = _extract_embedded_data(zero_out.read_text(encoding="utf-8"))
            self.assertEqual(data["production"]["snapshot_time"], "2026-12-03 09:05 CST")
            for pl in data["production"]["pipelines"]:
                self.assertEqual(pl["total"], 0)
                self.assertEqual(pl["detail_done"], 0)

    def test_build_real_dashboard_links_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Verify against docs/ parent resolution by testing collect_project_data(REPO_ROOT / "docs")
            data = gen.collect_project_data(output_dir=REPO_ROOT / "docs")
            docs_dir = (REPO_ROOT / "docs").resolve()

            collected_hrefs: list[str] = []
            for key in ("nodes", "deploy_units", "capabilities"):
                for item in data[key]:
                    for s in item.get("sources", []):
                        collected_hrefs.append(s["href"])
            for item in data["edges"]:
                for s in item.get("evidence", []):
                    collected_hrefs.append(s["href"])
            for item in data["improvements"]:
                for s in item.get("evidence", []):
                    collected_hrefs.append(s["href"])
            for item in data["research_hub"] + data["packages"] + data["skeletons"] + data["services"]:
                collected_hrefs.append(item["source"]["href"])
            for r in data["routes"]:
                collected_hrefs.append(r["file_href"])
            for t in data["mcp_tools"]:
                collected_hrefs.append(t["source_href"])

            self.assertGreater(len(collected_hrefs), 50)
            for href in collected_hrefs:
                resolved = (docs_dir / href).resolve()
                resolved.relative_to(REPO_ROOT.resolve())
                self.assertTrue(resolved.exists(), f"Broken relative link from docs/: {href} -> {resolved}")

            out_html = Path(tmp) / "architecture-dashboard.html"
            res = gen.build_dashboard(out_html)
            self.assertTrue(res["redaction_passed"])
            html = out_html.read_text(encoding="utf-8")
            self.assertEqual(gen.run_redaction_check(html), [])
            self.assertNotIn("281 passed", html)

    def test_enterprise_sso_entries_match_crm_connector_allowlist(self) -> None:
        crm_dir = str(REPO_ROOT / "services" / "crm_connector")
        if crm_dir not in sys.path:
            sys.path.insert(0, crm_dir)
        from app.application.enterprise_entries import ENTERPRISE_SSO_ENTRIES

        data = gen.collect_project_data(output_dir=REPO_ROOT / "docs")
        sso_entries = [
            entry
            for group in data["enterprise"]["architecture"]["entry_groups"]
            for entry in group["entries"]
            if entry["uses_sso"]
        ]
        self.assertEqual(len(sso_entries), 45)
        self.assertEqual(len(ENTERPRISE_SSO_ENTRIES), 45)
        for entry in sso_entries:
            eid = entry["entry_id"]
            self.assertIn(eid, ENTERPRISE_SSO_ENTRIES)
            backend = ENTERPRISE_SSO_ENTRIES[eid]
            self.assertEqual(backend.name, entry["name"])
            self.assertEqual(backend.url, entry["url"])

        entries = {
            entry["name"]: entry
            for group in data["enterprise"]["architecture"]["entry_groups"]
            for entry in group["entries"]
        }
        browser_sso_entries = {
            "合同管理": "https://contract.ke.com/",
            "HR 门户": "https://hr.ke.com/",
            "绩效与试用期": "https://jixiao.ke.com/p/home",
            "AI 平台（ai.ke.com）": "https://ai.ke.com/",
            "Chat BI 智能问数": "https://chatbi.ke.com/",
            "闹海／小伯乐": "https://is-prod.ke.com/pages/chat",
            "智慧门店": "https://ishop.lianjia.com/admin/area",
        }
        for name, url in browser_sso_entries.items():
            with self.subTest(entry=name):
                self.assertEqual(entries[name]["login_kind"], "browser_sso")
                self.assertEqual(entries[name]["url"], url)
        self.assertEqual(entries["AI 平台（ai.ke.com）"]["network_code"], "office_crm")
        self.assertEqual(entries["豌豆"]["login_kind"], "wandou")
        self.assertEqual(entries["省心租托管"]["login_kind"], "trusteeship")
        self.assertEqual(entries["Moma 文案 App"]["login_kind"], "cas_token_sso")
        self.assertEqual(entries["Moma 文案 App"]["network_code"], "direct")
        self.assertIn("TGC", entries["Moma 文案 App"]["login_note"])
        self.assertTrue(entries["Moma 文案 App"]["uses_sso"])
        self.assertEqual(entries["Moma 文案 App"]["entry_id"], "moma_copy_app")
        self.assertEqual(ENTERPRISE_SSO_ENTRIES["moma_copy_app"].auth_mode, "moma_app_cas")
        for entry in entries.values():
            if not entry["uses_sso"]:
                self.assertIsNone(entry["entry_id"])
        for name in ("二手自然商机展位", "小区列表", "积分提佣"):
            self.assertEqual(entries[name]["login_kind"], "restricted")
            self.assertIsNone(entries[name]["url"])


    def test_enterprise_launcher_cookie_and_resolver_logic(self) -> None:
        from scripts import enterprise_launcher as el

        moma_cookies = el.build_entry_cookies(
            {"UCID": "1", "puzu_lease_token": "tok"},
            {"TGC": "TGT-demo", "TGC_Secure": "TGT-sec"},
            "moma.ke.com",
            include_business=True,
        )
        # Moma must receive TGC/TGC_Secure on login host only (no business cookies)
        self.assertEqual({c["name"] for c in moma_cookies}, {"TGC", "TGC_Secure"})
        self.assertTrue(all(c["domain"] == "login.ke.com" and c["httpOnly"] for c in moma_cookies))

        lease_host = "lease-pz." + "link." + "lianjia.com"
        lease_cookies = el.build_entry_cookies(
            {"UCID": "1", "puzu_lease_token": "tok"},
            {"TGC": "TGT-demo"},
            lease_host,
            include_business=True,
        )
        self.assertTrue(any(c["name"] == "puzu_lease_token" and c["domain"] == ".link.lianjia.com" for c in lease_cookies))
        tgc_only = [c for c in lease_cookies if c["name"] == "TGC"]
        self.assertEqual(len(tgc_only), 1)
        self.assertEqual(tgc_only[0]["domain"], "login.ke.com")

        # Moma 文案 App is a TGC-only host: business CRM cookies are never installed,
        # the CAS exchange for its Supabase session relies on login.ke.com TGC.
        moma_app_cookies = el.build_entry_cookies(
            {"UCID": "1", "puzu_lease_token": "tok"},
            {"TGC": "TGT-demo", "TGC_Secure": "TGT-sec"},
            "app-moma.ke.com",
        )
        self.assertEqual({c["name"] for c in moma_app_cookies}, {"TGC", "TGC_Secure"})
        self.assertTrue(all(c["domain"] == "login.ke.com" for c in moma_app_cookies))
        self.assertFalse(any(c["name"] == "puzu_lease_token" for c in moma_app_cookies))

        import base64 as _b64
        blob = json.dumps({
            "credential_material_b64": _b64.b64encode(b'{"UCID":"1"}').decode("ascii"),
            "refresh_material_b64": _b64.b64encode(b'{"TGC":"TGT-remote"}').decode("ascii"),
        }).encode("utf-8")
        resolver = el.CredentialResolver(
            local_store_path=REPO_ROOT / "run" / "does_not_exist_cred.bin",
            ssh_host="beike-server",
            remote_fetcher=lambda: blob,
        )
        bundle = resolver.get(force_refresh=True)
        self.assertTrue(bundle.authenticated)
        self.assertTrue(bundle.has_sso_ticket)
        self.assertEqual(bundle.source, "beike-server")


    def test_no_leaked_cdp_debugger_sessions_and_async_popup_safety(self) -> None:
        from scripts import enterprise_launcher as el

        for rel in (
            "scripts/enterprise_launcher.py",
            "services/crm_connector/app/application/workbench_browser.py",
            "services/crm_connector/run/open_browser.py",
            "services/crm_connector/run/diag_click.py",
        ):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("new_cdp_session", src, f"Leaked CDP session pattern found in {rel}")
            self.assertNotIn("setSkipAllPauses", src, f"Debugger pause hack found in {rel}")

        wandou_origin = "https://wandou.ke.com"
        self.assertTrue(el.is_wandou_user_me_url(wandou_origin + "/api/v1/users/me"))
        self.assertTrue(el.is_wandou_user_me_url(wandou_origin + "/api/v2/users/me?x=1"))
        self.assertFalse(el.is_wandou_user_me_url(wandou_origin + "/api/v2/notes"))

        try:
            import playwright.async_api  # noqa: F401
        except ImportError:
            self.skipTest("playwright not installed")

        import threading as _threading
        import time as _time
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class _PopupHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                if self.path == "/child":
                    self.wfile.write(
                        b"<title>CHILD_OK</title><script>debugger; window.ok=1;</script><body>CHILD_BODY</body>"
                    )
                else:
                    self.wfile.write(
                        b"<title>PARENT_OK</title><body><a id='go' href='/child' target='_blank'>go</a>"
                        b"<button id='dlg' onclick=\"window.dlgDone=confirm('test')\">dlg</button></body>"
                    )

        srv = HTTPServer(("127.0.0.1", 0), _PopupHandler)
        srv_port = srv.server_address[1]
        _threading.Thread(target=srv.serve_forever, daemon=True).start()
        resolver = el.CredentialResolver(
            local_store_path=REPO_ROOT / "run" / "no_such_cred.bin",
            ssh_host="",
        )
        tunnel = el.PersistentSocksTunnel(host_alias="")
        launcher = el.EnterpriseLauncher(resolver, tunnel, headless=True)
        try:
            async def _check_popup():
                ctx = await launcher._ensure_slot(launcher._direct_slot, proxy_port=None)
                page = await ctx.new_page()
                base_url = "http" + "://127.0.0.1:" + str(srv_port) + "/"
                await page.goto(base_url, wait_until="domcontentloaded")
                await page.evaluate(
                    "() => setTimeout(() => { document.getElementById('dlg').click(); document.getElementById('go').click(); }, 100)"
                )
                return ctx, page

            ctx, page = launcher._submit(_check_popup())
            _time.sleep(1.2)

            async def _inspect():
                pages_info = []
                for pg in list(ctx.pages):
                    pages_info.append((pg.url, await pg.title()))
                dlg_done = await page.evaluate("() => window.dlgDone")
                return pages_info, dlg_done

            pages_info, dlg_done = launcher._submit(_inspect())
            self.assertEqual(len(pages_info), 2)
            self.assertIn("CHILD_OK", [t for _, t in pages_info])
            self.assertIsNotNone(dlg_done)

            async def _check_runtime_recovery():
                previous_driver = launcher._playwright
                await previous_driver.stop()
                entry = el.EnterpriseSsoEntry(
                    "local_recovery_test", "Recovery test", page.url, "local", "direct"
                )
                bundle = el.CredentialBundle({}, {}, "test", _time.monotonic())
                result = await launcher._open_async(entry, bundle, needs_tunnel=False)
                recovered_page = launcher._direct_slot.context.pages[0]
                self.assertIsNot(launcher._playwright, previous_driver)
                self.assertTrue(result["opened"])
                self.assertEqual(await recovered_page.title(), "PARENT_OK")

            launcher._submit(_check_runtime_recovery())
        finally:
            launcher.close()
            srv.shutdown()


    def test_launcher_avoids_cdp_debugger_pause_and_matches_wandou_v2(self) -> None:
        from scripts import enterprise_launcher as el

        self.assertTrue(el.is_wandou_me_url("/api/v1/users/me"))
        self.assertTrue(el.is_wandou_me_url("/api/v2/users/me?x=1"))
        self.assertFalse(el.is_wandou_me_url("/api/v2/notes/list"))

        # Guard against reintroducing lingering per-page CDP Debugger sessions
        for rel in (
            "scripts/enterprise_launcher.py",
            "services/crm_connector/app/application/workbench_browser.py",
            "services/crm_connector/run/open_browser.py",
            "services/crm_connector/run/diag_click.py",
        ):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("new_cdp_session(", src, f"Lingering CDP session found in {rel}")
            self.assertNotIn("Debugger.setSkipAllPauses", src, f"Debugger CDP call found in {rel}")

        # Verify async_playwright handles debugger; and popups cleanly without freezing
        try:
            import asyncio
            from playwright.async_api import async_playwright
        except ImportError:
            self.skipTest("playwright not installed")

        async def _probe() -> tuple[int, int]:
            async with async_playwright() as p:
                try:
                    browser = await p.chromium.launch(channel="msedge", headless=True)
                except Exception as exc:
                    self.skipTest(f"Edge headless unavailable: {exc}")
                ctx = await browser.new_context(no_viewport=True)
                page = await ctx.new_page()
                await page.set_content(
                    "<button id='b' onclick=\"window.open('about:blank','_blank')\">go</button>"
                    "<script>window.x=1; debugger; window.x=2;</script>"
                )
                vx = await page.evaluate("() => window.x")
                async with ctx.expect_page() as ep:
                    await page.click("#b")
                popup = await ep.value
                await popup.set_content("<script>window.y=1; debugger; window.y=2;</script>")
                vy = await popup.evaluate("() => window.y")
                await browser.close()
                return vx, vy

        vx, vy = asyncio.run(_probe())
        self.assertEqual((vx, vy), (2, 2))

    def test_browser_end_to_end_interactions_and_responsive_layout(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("playwright not installed in this interpreter")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            real_html = REPO_ROOT / "docs" / "architecture-dashboard.html"
            if not real_html.is_file():
                gen.build_dashboard(real_html)

            console_errors: list[str] = []
            page_errors: list[str] = []
            failed_requests: list[str] = []

            with sync_playwright() as p:
                try:
                    browser = p.chromium.launch(channel="msedge", headless=True)
                except Exception as exc:
                    self.skipTest(f"Edge headless unavailable: {exc}")

                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                page = ctx.new_page()
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                page.on("requestfailed", lambda req: failed_requests.append(req.url))

                page.goto(real_html.resolve().as_uri(), wait_until="load")
                page.wait_for_timeout(150)

                self.assertEqual(page.locator("#panel-workbench.active").count(), 1)
                self.assertFalse(
                    page.evaluate("document.documentElement.scrollWidth > window.innerWidth"),
                    "Desktop 1440x900 horizontal overflow",
                )

                # Switch to architecture overview and test domain focus + keyboard navigation
                page.locator("#tab-overview").click()
                page.get_by_role("button", name="门店与清水房").click()
                self.assertGreater(page.locator(".svg-node.domain-dimmed").count(), 0)
                page.get_by_role("button", name="全部视图").click()

                crm_node = page.locator('.svg-node[data-node="crm_connector"]')
                crm_node.focus()
                page.keyboard.press("ArrowRight")
                page.wait_for_timeout(80)
                self.assertTrue(page.locator("#nodeInspector h3").inner_text())

                page.locator('.svg-node[data-node="store_media"]').click()
                self.assertIn("store_media", page.locator("#nodeInspector h3").inner_text())
                page.locator("#nodeInspector [data-jump-cap]").first.click()
                self.assertEqual(page.locator("#panel-capabilities.active").count(), 1)

                # Capability search and expand/collapse
                page.fill("#capSearch", "商办")
                self.assertGreaterEqual(page.locator(".cap-card").count(), 2)
                page.fill("#capSearch", "")
                page.locator("#capExpandAllBtn").click()
                self.assertEqual(page.locator(".cap-body[hidden]").count(), 0)

                # Priority jump and improvement filtering
                page.locator("#jumpPrioritiesBtn").click()
                self.assertEqual(page.locator("#panel-improvements.active").count(), 1)
                page.select_option("#impKindFilter", "adr_planned")
                self.assertEqual(page.locator(".imp-card").count(), 5)
                page.select_option("#impKindFilter", "all")
                page.locator("#imp-IMP-01 [data-imp-node]").click()
                self.assertEqual(page.locator("#panel-overview.active").count(), 1)

                # API/MCP static catalog filters
                page.locator("#tab-apis").click()
                page.select_option("#kindFilter", "hybrid")
                self.assertEqual(page.locator("#routesTable tbody tr").count(), 1)
                self.assertIn("/api/v1/auth/login", page.locator("#routesTable tbody").inner_text())
                page.select_option("#kindFilter", "all")
                page.fill("#mcpSearch", "pv_verify_")
                self.assertEqual(page.locator("#mcpTable tbody tr").count(), 7)
                page.fill("#mcpSearch", "")

                # Verify all relative links rendered in DOM resolve to existing repo files
                docs_dir = (REPO_ROOT / "docs").resolve()
                hrefs = page.evaluate(
                    'Array.from(document.querySelectorAll("a.file-link")).map(a => a.getAttribute("href"))'
                )
                self.assertGreater(len(hrefs), 40)
                for h in hrefs:
                    target = (docs_dir / h).resolve()
                    target.relative_to(REPO_ROOT.resolve())
                    self.assertTrue(target.exists(), f"Broken href in DOM: {h}")

                # Enterprise entries mark SSO directly on each card (no filter checkbox) and support direct launch.
                page.get_by_role("tab", name="ke.com 企业系统架构").click()
                entries = page.locator("#keArchitectureEntries")
                self.assertEqual(page.locator("#keEnterpriseSsoOnly").count(), 0)
                self.assertEqual(page.get_by_role("checkbox", name="只看可沿用企业统一登录的入口").count(), 0)

                rental = entries.get_by_role("link", name="普通租赁", exact=True)
                rental_card = rental.locator("xpath=ancestor::article[1]")
                self.assertIn("云枢", rental_card.inner_text())
                self.assertIn("可沿用企业统一登录", rental_card.inner_text())
                self.assertIn("直接进入", rental_card.inner_text())
                crm_entry = page.get_by_role("link", name="打开 CRM（普通租赁）")
                self.assertEqual(crm_entry.get_attribute("href"), rental.get_attribute("href"))

                wandou = entries.get_by_role("link", name="豌豆")
                wandou_card = wandou.locator("xpath=ancestor::article[1]")
                link_workbench = entries.get_by_role("link", name="Link 工作台首页")
                link_card = link_workbench.locator("xpath=ancestor::article[1]")
                self.assertIn("免登录直达", wandou_card.inner_text())
                self.assertIn("直接进入", wandou_card.inner_text())
                self.assertEqual(wandou.get_attribute("href"), "https://wandou.ke.com/chat")
                self.assertEqual(wandou.get_attribute("data-sso-entry-id"), "wandou_pc")
                self.assertIn("可沿用企业统一登录", link_card.inner_text())
                self.assertEqual(entries.get_by_role("link", name="IM WebView").count(), 0)
                self.assertEqual(entries.get_by_role("link", name="二手自然商机展位").count(), 0)
                hr = entries.get_by_role("link", name="HR 门户")
                self.assertEqual(hr.get_attribute("href"), "https://hr.ke.com/")
                self.assertEqual(hr.get_attribute("data-sso-entry-id"), "hr_ke")
                ai_platform = entries.get_by_role("link", name="AI 平台（ai.ke.com）", exact=True)
                self.assertEqual(ai_platform.get_attribute("href"), "https://ai.ke.com/")
                self.assertEqual(ai_platform.get_attribute("data-sso-entry-id"), "ai_ke")
                moma_copy = entries.get_by_role("link", name="Moma 文案 App")
                self.assertEqual(moma_copy.get_attribute("data-sso-entry-id"), "moma_copy_app")
                self.assertIn("免登录直达 45 项", page.locator("#keEntrySummaryPills").inner_text())

                sso_links = entries.locator("a[data-sso-entry-id]")
                self.assertEqual(sso_links.count(), 45)
                enterprise_links = entries.locator("a").evaluate_all(
                    "links => links.map(a => [a.href, a.target, a.rel])"
                )
                self.assertEqual(len(enterprise_links), 45)
                for href, target, rel in enterprise_links:
                    self.assertTrue(href.startswith("https://"))
                    self.assertEqual(target, "_blank")
                    self.assertEqual(set(rel.split()), {"noopener", "noreferrer"})

                # Plan A path 1: local crm_connector ready -> direct SSO launch via local API
                moma_url = "https://moma.ke.com/nchat"
                connector_calls: list[str] = []
                status_url = "http://127.0.0.1:18025/api/v1/workbench/enterprise/status"
                open_url = "http://127.0.0.1:18025/api/v1/workbench/enterprise/moma_main/open"
                crm_status_url = "http://127.0.0.1:8020/api/v1/workbench/enterprise/status"
                ctx.route(
                    status_url,
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        headers={"Access-Control-Allow-Origin": "*"},
                        body=json.dumps({
                            "available": True,
                            "authenticated": True,
                            "has_sso_ticket": True,
                            "state": "ready",
                            "entry_count": 45,
                            "login_path": "/login",
                        }),
                    ),
                )
                def _handle_open(route):
                    connector_calls.append(route.request.url)
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        headers={"Access-Control-Allow-Origin": "*"},
                        body=json.dumps({
                            "entry_id": "moma_main",
                            "name": "Moma 主站",
                            "url": moma_url,
                            "opened": True,
                        }),
                    )
                ctx.route(open_url, _handle_open)
                entries.get_by_role("link", name="Moma 主站").click()
                page.wait_for_timeout(120)
                self.assertEqual(len(connector_calls), 1)
                self.assertIn("已直接进入", page.locator("#keLaunchFeedback").inner_text())
                ctx.unroute(open_url)

                ctx.route(
                    open_url,
                    lambda route: route.fulfill(
                        status=503,
                        content_type="application/json",
                        headers={"Access-Control-Allow-Origin": "*"},
                        body=json.dumps({"detail": {"message": "Browser unavailable"}}),
                    ),
                )
                ctx.route(moma_url, lambda route: route.fulfill(body="Plain browser fallback"))
                page_count = len(ctx.pages)
                with page.expect_response(lambda response: response.url == open_url and response.status == 503):
                    entries.get_by_role("link", name="Moma 主站").click()
                feedback = page.locator("#keLaunchFeedback.is-warn")
                feedback.wait_for(timeout=5000)
                self.assertIn("Browser unavailable", feedback.inner_text())
                self.assertIn("在当前浏览器打开", feedback.inner_text())
                self.assertEqual(len(ctx.pages), page_count)
                ctx.unroute(moma_url)
                ctx.unroute(open_url)
                ctx.unroute(status_url)

                # Plan A path 2: local launcher & connector unavailable -> fallback to direct browser popup
                ctx.route(
                    crm_status_url,
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        headers={"Access-Control-Allow-Origin": "*"},
                        body=json.dumps({
                            "available": False,
                            "authenticated": False,
                            "has_sso_ticket": False,
                            "state": "unconfigured",
                            "entry_count": 45,
                            "login_path": "/login",
                        }),
                    ),
                )
                ctx.route(
                    status_url,
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        headers={"Access-Control-Allow-Origin": "*"},
                        body=json.dumps({
                            "available": False,
                            "authenticated": False,
                            "has_sso_ticket": False,
                            "state": "unconfigured",
                            "entry_count": 45,
                            "login_path": "/login",
                        }),
                    ),
                )
                ctx.route(moma_url, lambda route: route.fulfill(body="Test destination"))
                with page.expect_popup() as opened:
                    entries.get_by_role("link", name="Moma 主站").click()
                destination = opened.value
                destination.wait_for_url(moma_url)
                self.assertIsNone(destination.evaluate("window.opener"))
                destination.close()
                ctx.unroute(moma_url)
                ctx.unroute(status_url)
                ctx.unroute(crm_status_url)

                # Theme switch
                page.locator("#themeToggle").click()
                self.assertEqual(
                    page.evaluate('document.documentElement.getAttribute("data-theme")'), "light"
                )
                page.locator("#themeToggle").click()

                # Mobile 390x844 layout check across workbench and architecture tabs
                page.set_viewport_size({"width": 390, "height": 844})
                for tab_id in (
                    "workbench", "overview", "capabilities", "improvements", "pipelines", "apis", "governance",
                    "ke-architecture", "ke-security",
                ):
                    page.locator(f"#tab-{tab_id}").click()
                    page.wait_for_timeout(60)
                    self.assertFalse(
                        page.evaluate("document.documentElement.scrollWidth > window.innerWidth"),
                        f"Mobile 390px horizontal overflow on tab {tab_id}",
                    )

                # Missing snapshot branch in browser
                miss_html = tmp_dir / "missing.html"
                gen.build_dashboard(miss_html, snapshot_doc=tmp_dir / "absent.md")
                page.goto(miss_html.as_uri(), wait_until="load")
                page.locator("#tab-pipelines").click()
                self.assertIn("历史验收快照未取得", page.locator("#snapshotNoticeBanner").inner_text())
                self.assertEqual(page.locator("#pipelineCards .card").count(), 4)
                self.assertNotIn("commercial-live-", page.content())

                # Zero snapshot branch in browser
                zero_md = tmp_dir / "zero-2026-12-03.md"
                zero_md.write_text(
                    "# 测试（2026-12-03）\n最新生产版本：zero-rel\n北京时间 10:00 的最终快照：\n"
                    "| 来源 | 归档总数 | 详情完成 |\n|---|---:|---:|\n"
                    "| 住宅租赁 | 0 | 0 |\n| 住宅买卖 | 0 | 0 |\n"
                    "| 商办出租 | 0 | 0 |\n| 商办出售 | 0 | 0 |\n",
                    encoding="utf-8",
                )
                zero_html = tmp_dir / "zero.html"
                gen.build_dashboard(zero_html, snapshot_doc=zero_md)
                page.goto(zero_html.as_uri(), wait_until="load")
                page.locator("#tab-pipelines").click()
                cards_txt = page.locator("#pipelineCards").inner_text()
                self.assertIn("0 套", cards_txt)
                self.assertNotIn("未取得", cards_txt)

                browser.close()

            # Chromium logs the deliberately mocked HTTP 503 once.
            expected_console_error = (
                "Failed to load resource: the server responded with a status of 503 (Service Unavailable)"
            )
            if expected_console_error in console_errors:
                console_errors.remove(expected_console_error)
            self.assertEqual(console_errors, [])
            self.assertEqual(page_errors, [])
            self.assertEqual(failed_requests, [])


if __name__ == "__main__":
    unittest.main()
