"""Playwright E2E hardening verification script (P1/P2 regression acceptance).

Launches ephemeral local `client_map_finder` and `crm_connector` (8020 mode with
CC_CLIENT_MAP_ADMIN_TOKEN configured, CC_UPSTREAM_PROFILE=unconfigured -> 0 CRM
upstream requests), sharing the migrated 3-DB layout under `services/client_map_finder/run/`.

Verifies:
  1. 8020 `/api/v1/archive/client-map/*`: 401/403 when unauthenticated or wrong token ->
     unlock in UI with valid token -> pagination + on-demand `/qr` inline SVG.
  2. District (510104 锦江区) + Subway (110460718 2号线) custom collection creation ->
     opening `/s/{short_id}` on client frontend -> network capture proves `/api/map/bubbles`
     and `/api/map/listings` carry identical intersection parameters and counts (304 vs 1941).
  3. Rapid filter switch during in-flight pagination (`listingsQuerySeq` + AbortController)
     prevents stale page mixing + normal page 1->2 load-more has 0 duplicates.
  4. Desktop 1440x900 & Mobile 390x844: 0 console/JS/API errors, 0 sensitive leaks,
     0 `ak=`, 0 `Referer`.
  5. Cleans up temporary test share records in `share_collections.sqlite3` and writes
     redacted report `docs/client-map-hardening-acceptance.json`.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
from playwright.sync_api import sync_playwright

SERVICE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = SERVICE_ROOT.parent.parent
CRM_ROOT = REPO_ROOT / "services" / "crm_connector"
REPORT_PATH = REPO_ROOT / "docs" / "client-map-hardening-acceptance.json"
ADMIN_TOKEN = "hardening-e2e-token-2026"

FORBIDDEN_WORDS = (
    "外网呈现",
    "外网已呈现",
    "外网未呈现",
    "点点通",
    "聚焦盘",
    "HQI",
    "房屋等级",
    "跟进记录",
    "UCID",
)
GRADE_RE = re.compile(r"(?:^|[\s,，;；|])[ABCabc]级(?:\s*[:：]|$)")
MOBILE_RE = re.compile(r"(?<![\d.])1[3-9]\d{9}(?!\d)")
RAW_12DIGIT_RE = re.compile(r"(?<!\d)10\d{10}(?!\d)")


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_server(url: str, timeout_sec: float = 25.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Server did not become healthy at {url} within {timeout_sec}s")


def _launch_browser(pw):
    for kwargs in (
        {"headless": True},
        {"headless": True, "channel": "chrome"},
        {"headless": True, "channel": "msedge"},
    ):
        try:
            return pw.chromium.launch(**kwargs)
        except Exception:
            continue
    raise RuntimeError("No Playwright Chromium/Chrome/Edge executable available")


def _attach_probes(page, tracker: dict, *, track_tiles: bool = True):
    def _on_console(msg):
        if msg.type != "error":
            return
        txt = msg.text
        if tracker.get("allow_auth_errors") and (
            "status of 401" in txt or "status of 403" in txt
        ):
            tracker.setdefault("auth_probe_console_notices", []).append(txt)
            return
        tracker["console_errors"].append(txt)

    page.on("console", _on_console)
    page.on("pageerror", lambda err: tracker["page_errors"].append(str(err)))

    def _on_request(req):
        u = req.url
        if "127.0.0.1" not in u and "localhost" not in u:
            tracker["external_urls"].append(u)
            if track_tiles and "bdimg.com/tile/" in u:
                qs = parse_qs(urlparse(u).query)
                tracker["tile_requests"].append(
                    {"has_ak": "ak" in qs, "referer": req.headers.get("referer")}
                )
            elif "ljcdn.com" in u:
                tracker["photo_requests"].append({"referer": req.headers.get("referer")})

    def _on_response(resp):
        u = resp.url
        if "127.0.0.1" in u and resp.status >= 400:
            if tracker.get("allow_auth_errors") and resp.status in (401, 403):
                return
            tracker["api_errors"].append({"url": u, "status": resp.status})

    page.on("request", _on_request)
    page.on("response", _on_response)


def _check_client_dom_redlines(page) -> dict:
    payload = page.evaluate(
        """() => {
            const imgs = Array.from(document.querySelectorAll('img'));
            const tiles = imgs.filter(i => i.classList.contains('leaflet-tile'));
            const photos = imgs.filter(i => !i.classList.contains('leaflet-tile'));
            return {
                innerText: document.body.innerText || '',
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                tilesNoRef: tiles.every(i => i.getAttribute('referrerpolicy') === 'no-referrer'),
                tilesNoAk: tiles.every(i => !i.src.includes('ak=')),
                photosNoRef: photos.every(i => i.getAttribute('referrerpolicy') === 'no-referrer'),
            };
        }"""
    )
    txt = payload["innerText"]
    leaks = []
    for w in FORBIDDEN_WORDS:
        if w in txt:
            leaks.append(f"word:{w}")
    if GRADE_RE.search(txt):
        leaks.append("grade_regex")
    if MOBILE_RE.search(txt):
        leaks.append("mobile_regex")
    if RAW_12DIGIT_RE.search(txt):
        leaks.append("raw_12digit_id")

    return {
        "leaks": leaks,
        "zero_leaks": len(leaks) == 0,
        "scroll_width": payload["scrollWidth"],
        "client_width": payload["clientWidth"],
        "no_horizontal_overflow": payload["scrollWidth"] <= payload["clientWidth"],
        "tiles_all_no_referrer": payload["tilesNoRef"],
        "tiles_zero_ak": payload["tilesNoAk"],
        "photos_all_no_referrer": payload["photosNoRef"],
    }


def _pick_sample_jinjiang_listings(icm_db: Path, idx_db: Path) -> list[dict]:
    icm = sqlite3.connect(f"file:{icm_db.resolve()}?mode=ro", uri=True)
    idx = sqlite3.connect(f"file:{idx_db.resolve()}?mode=ro", uri=True)
    icm.row_factory = sqlite3.Row
    idx.row_factory = sqlite3.Row
    try:
        rows = idx.execute(
            """
            SELECT public_code, community_name, price_num
            FROM public_listings
            WHERE biz_type = 'rental' AND district_id = '510104' AND del_type = 2
            LIMIT 2
            """
        ).fetchall()
        picked = []
        for r in rows:
            m = icm.execute(
                "SELECT raw_listing_id FROM public_code_map WHERE public_code = ?",
                (r["public_code"],),
            ).fetchone()
            if m:
                picked.append(
                    {
                        "public_code": r["public_code"],
                        "raw_listing_id": m["raw_listing_id"],
                        "community_name": r["community_name"],
                        "price_num": r["price_num"],
                    }
                )
        assert len(picked) == 2, "Need at least 2 Jinjiang del_type=2 sample listings"
        return picked
    finally:
        icm.close()
        idx.close()


def _verify_8020_http_auth_gates(crm_url: str, existing_short_id: str) -> dict:
    routes = [
        ("GET", "/api/v1/archive/client-map/status", None),
        ("POST", "/api/v1/archive/client-map/rebuild-index", None),
        ("GET", "/api/v1/archive/client-map/collections", None),
        ("GET", f"/api/v1/archive/client-map/collections/{existing_short_id}/qr", None),
        ("POST", "/api/v1/archive/client-map/collections", {"title": "probe"}),
        ("PATCH", f"/api/v1/archive/client-map/collections/{existing_short_id}", {"title": "probe"}),
        ("POST", "/api/v1/archive/client-map/resolve-codes", {"text": "CD-R-AAAA2222"}),
    ]
    unauth_codes = []
    wrong_codes = []
    proxied_codes = []
    with httpx.Client(base_url=crm_url, timeout=5.0) as client:
        for method, path, body in routes:
            r1 = client.request(method, path, json=body)
            unauth_codes.append(r1.status_code)
            r2 = client.request(method, path, json=body, headers={"X-Admin-Token": "bad-token"})
            wrong_codes.append(r2.status_code)
            r3 = client.request(method, path, json=body, headers={"X-Forwarded-For": "203.0.113.10"})
            proxied_codes.append(r3.status_code)

        r_ok = client.get("/api/v1/archive/client-map/status", headers={"X-Admin-Token": ADMIN_TOKEN})
        assert r_ok.status_code == 200

    return {
        "routes_tested": len(routes),
        "unauth_all_401": all(c == 401 for c in unauth_codes),
        "wrong_token_all_403": all(c == 403 for c in wrong_codes),
        "proxied_without_token_all_401": all(c == 401 for c in proxied_codes),
        "valid_token_status": r_ok.status_code,
        "passed": (
            all(c == 401 for c in unauth_codes)
            and all(c == 403 for c in wrong_codes)
            and all(c == 401 for c in proxied_codes)
            and r_ok.status_code == 200
        ),
    }


def run_dashboard_auth_pagination_qr_and_create(
    browser,
    *,
    crm_url: str,
    existing_short_id: str,
    sample_listings: list[dict],
    created_short_ids: list[str],
) -> tuple[dict, str]:
    # Seed 16 lightweight temp collections via authenticated API so total >= 21 (> page_size=20)
    with httpx.Client(base_url=crm_url, timeout=5.0) as client:
        for i in range(16):
            r = client.post(
                "/api/v1/archive/client-map/collections",
                headers={"X-Admin-Token": ADMIN_TOKEN},
                json={"title": f"临时分页验收-{i:02d}", "config": {"district_id": "510104"}},
            )
            assert r.status_code == 201
            created_short_ids.append(r.json()["short_id"])

    tracker = {
        "console_errors": [],
        "page_errors": [],
        "tile_requests": [],
        "photo_requests": [],
        "external_urls": [],
        "api_errors": [],
        "allow_auth_errors": True,
    }
    list_responses: list[dict] = []
    qr_requests: list[str] = []

    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    _attach_probes(page, tracker, track_tiles=False)

    def _capture_admin_net(resp):
        u = resp.url
        if "/api/v1/archive/client-map/collections" in u and resp.request.method == "GET":
            if u.endswith("/qr"):
                qr_requests.append(u)
            elif resp.status == 200:
                try:
                    list_responses.append(resp.json())
                except Exception:
                    pass

    page.on("response", _capture_admin_net)

    # 1. Visit without token -> unlock bar must appear
    page.goto(f"{crm_url}/archive#client-map", wait_until="networkidle", timeout=30000)
    page.wait_for_selector("#cm-auth-unlock-bar", timeout=15000)

    # 2. Wrong token -> remains locked
    page.locator("#cm-admin-token-input").fill("wrong-token-000")
    page.locator("#cm-admin-token-save").click()
    page.wait_for_timeout(400)
    still_locked_on_wrong = page.locator("#cm-auth-unlock-bar").is_visible()

    # After unlocking with valid token, forbid 401/403 too
    tracker["allow_auth_errors"] = False
    page.locator("#cm-admin-token-input").fill(ADMIN_TOKEN)
    page.locator("#cm-admin-token-save").click()
    page.wait_for_selector("#cm-status-panel .grid", timeout=15000)
    page.wait_for_selector("#cm-collections-body tr", timeout=10000)
    page.wait_for_timeout(300)

    status_text = page.locator("#cm-status-panel").inner_text()

    # 3. Verify list pagination (page 1 -> page 2) & default include_qr=false (no qr_svg in list)
    pager_p1_text = page.locator("#cm-collections-pager").inner_text()
    page.locator("#cm-cols-next").click()
    page.wait_for_timeout(400)
    pager_p2_text = page.locator("#cm-collections-pager").inner_text()
    page.locator("#cm-cols-prev").click()
    page.wait_for_timeout(400)

    list_omits_qr = bool(list_responses) and all(
        "qr_svg" not in it for resp in list_responses for it in resp.get("items", [])
    )

    # 4. Click "查看二维码" on a row not in qrCache -> triggers on-demand /qr request & renders SVG
    target_row = page.locator("#cm-collections-body tr").first
    target_row.locator(".cm-col-qr").click()
    page.wait_for_selector("#cm-qr-dialog[open] #cm-qr-dialog-body svg", timeout=10000)
    qr_box = page.locator("#cm-qr-dialog-body svg").bounding_box()
    qr_paths = page.locator("#cm-qr-dialog-body svg path").count()
    page.locator("#cm-qr-dialog-close").click()

    # 5. Create custom collection with BOTH district_id=510104 (锦江区) + subway_line_id=110460718 (2号线)
    page.locator("#cm-f-title").fill("加固验收 · 锦江+2号线交集")
    page.locator("#cm-f-subtitle").fill("同时校验行政区与地铁线双条件交集")
    page.locator("#cm-f-biz").select_option("rental")
    page.locator("#cm-f-district").select_option("510104")
    page.locator("#cm-f-subway").select_option("110460718")
    page.locator("#cm-f-pinned").fill(", ".join(s["raw_listing_id"] for s in sample_listings))
    page.locator("#cm-create-btn").click()
    page.wait_for_selector("#cm-created-url", timeout=15000)
    custom_url = page.locator("#cm-created-url").get_attribute("href")
    custom_short_id = custom_url.rsplit("/s/", 1)[-1]
    created_short_ids.append(custom_short_id)

    ctx.close()
    return (
        {
            "unlock_bar_shown_on_401": True,
            "wrong_token_kept_locked": still_locked_on_wrong,
            "unlocked_status_has_1941": "1,941" in status_text,
            "pager_page1_text": pager_p1_text,
            "pager_page2_text": pager_p2_text,
            "pagination_worked": "第 1 /" in pager_p1_text and "第 2 /" in pager_p2_text,
            "list_omits_qr_svg": list_omits_qr,
            "ondemand_qr_requests": len(qr_requests),
            "ondemand_qr_svg_rendered": bool(qr_box and qr_box["width"] >= 100 and qr_paths >= 1),
            "custom_intersection_short_id": custom_short_id,
            "zero_external_requests": len(tracker["external_urls"]) == 0,
            "console_errors": tracker["console_errors"],
            "page_errors": tracker["page_errors"],
            "api_errors": tracker["api_errors"],
            "passed": (
                still_locked_on_wrong
                and "1,941" in status_text
                and "第 1 /" in pager_p1_text
                and "第 2 /" in pager_p2_text
                and list_omits_qr
                and len(qr_requests) >= 1
                and bool(qr_box and qr_box["width"] >= 100 and qr_paths >= 1)
                and len(tracker["external_urls"]) == 0
                and len(tracker["console_errors"]) == 0
                and len(tracker["page_errors"]) == 0
                and len(tracker["api_errors"]) == 0
            ),
        },
        custom_short_id,
    )


def run_client_intersection_and_race_pc(browser, cmf_url: str, custom_short_id: str) -> dict:
    tracker = {
        "console_errors": [],
        "page_errors": [],
        "tile_requests": [],
        "photo_requests": [],
        "external_urls": [],
        "api_errors": [],
    }
    captured_bubbles: list[dict] = []
    captured_listings: list[dict] = []

    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    _attach_probes(page, tracker)

    def _on_resp(resp):
        u = resp.url
        if u.endswith("/api/map/bubbles") and resp.status == 200:
            try:
                captured_bubbles.append(
                    {
                        "req": json.loads(resp.request.post_data or "{}"),
                        "resp": resp.json().get("data", {}),
                    }
                )
            except Exception:
                pass
        elif u.endswith("/api/map/listings") and resp.status == 200:
            try:
                captured_listings.append(
                    {
                        "req": json.loads(resp.request.post_data or "{}"),
                        "resp": resp.json().get("data", {}),
                    }
                )
            except Exception:
                pass

    page.on("response", _on_resp)

    # 1. Open district + subway intersection shortlink `/s/{custom_short_id}`
    page.goto(f"{cmf_url}/s/{custom_short_id}", wait_until="networkidle", timeout=30000)
    page.wait_for_selector("#collection-banner:not(.is-hidden)", timeout=15000)
    page.wait_for_selector(".pinned-listings-section .listing-card", timeout=15000)
    page.wait_for_timeout(500)

    banner_txt = page.locator("#collection-banner").inner_text()
    crumbs_txt = page.locator("#scope-crumbs").inner_text()
    summary_txt = page.locator("#results-summary").inner_text()
    dom_share = _check_client_dom_redlines(page)

    assert captured_bubbles and captured_listings
    last_b = captured_bubbles[-1]
    last_l = captured_listings[-1]
    b_req, l_req = last_b["req"], last_l["req"]
    b_total = last_b["resp"].get("total_count")
    l_total = last_l["resp"].get("total")
    intersection_match = (
        b_req.get("district_id") == "510104"
        and l_req.get("district_id") == "510104"
        and b_req.get("subway_line_id") == "110460718"
        and l_req.get("subway_line_id") == "110460718"
        and b_req.get("max_subway_distance_m") == 1500
        and l_req.get("max_subway_distance_m") == 1500
        and b_total == l_total == 304
    )

    # 2. Normal pagination & rapid filter switch race check on `/map`
    page.goto(f"{cmf_url}/map", wait_until="networkidle", timeout=30000)
    page.wait_for_selector("#load-more-btn:not([disabled])", timeout=15000)
    page.locator("#load-more-btn").click()
    page.wait_for_function(
        "() => (document.getElementById('load-more-btn')?.innerText || '').includes('已显示 40 /')",
        timeout=15000,
    )
    codes_after_p2 = page.evaluate(
        "() => Array.from(document.querySelectorAll('#listings-container > .listing-card')).map(el => el.dataset.publicCode)"
    )
    p2_unique_ok = len(codes_after_p2) == 40 and len(set(codes_after_p2)) == 40

    # Inject a 450ms delay on page > 1 requests so rapid filter click races in-flight load-more
    def _delay_page_gt1(route):
        try:
            body = json.loads(route.request.post_data or "{}")
        except Exception:
            body = {}
        if body.get("page", 1) > 1:
            time.sleep(0.45)
        route.continue_()

    page.route("**/api/map/listings", _delay_page_gt1)
    page.locator("#load-more-btn").click()
    page.wait_for_timeout(40)
    page.locator('#quick-chips-bar [data-filter-chip="has_balcony"]').click()
    page.wait_for_timeout(800)
    page.unroute("**/api/map/listings")

    balcony_btn_text = page.locator("#load-more-btn").inner_text()
    balcony_cards = page.evaluate(
        "() => Array.from(document.querySelectorAll('#listings-container > .listing-card')).map(el => el.dataset.publicCode)"
    )
    # Cross-check exact page 1 items from backend for has_balcony=True
    with httpx.Client(base_url=cmf_url, timeout=5.0) as hc:
        expected_balcony_p1 = hc.post(
            "/api/map/listings",
            json={
                "biz_type": "rental",
                "filters": {"has_balcony": True},
                "sort": "value_asc",
                "page": 1,
                "page_size": 20,
            },
        ).json()["data"]
    expected_balcony_codes = [it["public_code"] for it in expected_balcony_p1["items"]]
    race_clean = (
        len(balcony_cards) == len(expected_balcony_codes) == 20
        and balcony_cards == expected_balcony_codes
        and f"已显示 20 / {expected_balcony_p1['total']}" in balcony_btn_text
    )

    dom_map = _check_client_dom_redlines(page)
    ctx.close()

    return {
        "intersection_shortlink": {
            "banner_ok": "加固验收 · 锦江+2号线交集" in banner_txt,
            "crumbs_text": crumbs_txt,
            "summary_text": summary_txt,
            "bubbles_req_scope": {
                "district_id": b_req.get("district_id"),
                "subway_line_id": b_req.get("subway_line_id"),
                "max_subway_distance_m": b_req.get("max_subway_distance_m"),
            },
            "listings_req_scope": {
                "district_id": l_req.get("district_id"),
                "subway_line_id": l_req.get("subway_line_id"),
                "max_subway_distance_m": l_req.get("max_subway_distance_m"),
            },
            "bubbles_total": b_total,
            "listings_total": l_total,
            "intersection_match": intersection_match,
        },
        "pagination_and_race_guard": {
            "p2_count": len(codes_after_p2),
            "p2_unique_ok": p2_unique_ok,
            "after_race_cards_count": len(balcony_cards),
            "after_race_load_more_text": balcony_btn_text,
            "matches_exact_filtered_page1": race_clean,
        },
        "pc_redlines": {
            "zero_leaks": dom_share["zero_leaks"] and dom_map["zero_leaks"],
            "no_horizontal_overflow": dom_share["no_horizontal_overflow"] and dom_map["no_horizontal_overflow"],
            "zero_ak_in_tiles": all(not t["has_ak"] for t in tracker["tile_requests"]),
            "zero_referer_in_tiles": all(not t["referer"] for t in tracker["tile_requests"]),
            "zero_referer_in_photos": all(not p["referer"] for p in tracker["photo_requests"]),
            "console_errors": tracker["console_errors"],
            "page_errors": tracker["page_errors"],
            "api_errors": tracker["api_errors"],
        },
        "passed": (
            intersection_match
            and p2_unique_ok
            and race_clean
            and dom_share["zero_leaks"]
            and dom_map["zero_leaks"]
            and dom_share["no_horizontal_overflow"]
            and dom_map["no_horizontal_overflow"]
            and all(not t["has_ak"] for t in tracker["tile_requests"])
            and all(not t["referer"] for t in tracker["tile_requests"])
            and all(not p["referer"] for p in tracker["photo_requests"])
            and len(tracker["console_errors"]) == 0
            and len(tracker["page_errors"]) == 0
            and len(tracker["api_errors"]) == 0
        ),
    }


def run_client_mobile_suite(browser, cmf_url: str, custom_short_id: str) -> dict:
    tracker = {
        "console_errors": [],
        "page_errors": [],
        "tile_requests": [],
        "photo_requests": [],
        "external_urls": [],
        "api_errors": [],
    }
    ctx = browser.new_context(
        viewport={"width": 390, "height": 844},
        has_touch=True,
        is_mobile=True,
    )
    page = ctx.new_page()
    _attach_probes(page, tracker)

    page.goto(f"{cmf_url}/s/{custom_short_id}", wait_until="networkidle", timeout=30000)
    page.wait_for_selector("#collection-banner:not(.is-hidden)", timeout=15000)
    page.wait_for_timeout(400)
    dom_s = _check_client_dom_redlines(page)

    page.goto(f"{cmf_url}/map", wait_until="networkidle", timeout=30000)
    page.wait_for_selector(".listing-card", timeout=15000)
    page.wait_for_timeout(400)
    dom_m = _check_client_dom_redlines(page)

    ctx.close()
    return {
        "mobile_viewport": "390x844 (has_touch=True)",
        "share_no_overflow": dom_s["no_horizontal_overflow"],
        "map_no_overflow": dom_m["no_horizontal_overflow"],
        "zero_leaks": dom_s["zero_leaks"] and dom_m["zero_leaks"],
        "zero_ak_in_tiles": all(not t["has_ak"] for t in tracker["tile_requests"]),
        "zero_referer_in_tiles": all(not t["referer"] for t in tracker["tile_requests"]),
        "console_errors": tracker["console_errors"],
        "page_errors": tracker["page_errors"],
        "api_errors": tracker["api_errors"],
        "passed": (
            dom_s["no_horizontal_overflow"]
            and dom_m["no_horizontal_overflow"]
            and dom_s["zero_leaks"]
            and dom_m["zero_leaks"]
            and all(not t["has_ak"] for t in tracker["tile_requests"])
            and all(not t["referer"] for t in tracker["tile_requests"])
            and len(tracker["console_errors"]) == 0
            and len(tracker["page_errors"]) == 0
            and len(tracker["api_errors"]) == 0
        ),
    }


def main() -> int:
    run_dir = SERVICE_ROOT / "run"
    geo_db = run_dir / "geo_master.sqlite3"
    icm_db = run_dir / "internal_code_map.sqlite3"
    share_db = run_dir / "share_collections.sqlite3"
    idx_db = run_dir / "public_map_index.sqlite3"
    rental_db = CRM_ROOT / "run" / "rental_archive.sqlite3"
    sale_db = CRM_ROOT / "run" / "sale_archive.sqlite3"
    vision_db = CRM_ROOT / "run" / "archive_vision.sqlite3"

    sample_listings = _pick_sample_jinjiang_listings(icm_db, idx_db)

    with sqlite3.connect(f"file:{share_db.resolve()}?mode=ro", uri=True) as sh_ro:
        existing_row = sh_ro.execute("SELECT short_id FROM share_collections LIMIT 1").fetchone()
        initial_share_count = sh_ro.execute("SELECT COUNT(*) FROM share_collections").fetchone()[0]
    assert existing_row is not None
    existing_short_id = existing_row[0]

    cmf_port = _find_free_port()
    crm_port = _find_free_port()
    cmf_url = f"http://127.0.0.1:{cmf_port}"
    crm_url = f"http://127.0.0.1:{crm_port}"

    cmf_env = os.environ.copy()
    cmf_env["CMF_GEO_MASTER_DB_PATH"] = str(geo_db)
    cmf_env["CMF_PUBLIC_INDEX_DB_PATH"] = str(idx_db)
    cmf_env["CMF_SHARE_DB_PATH"] = str(share_db)
    cmf_env["CMF_RATE_LIMIT_ENABLED"] = "true"
    cmf_env["PYTHONPATH"] = str(SERVICE_ROOT)

    crm_env = os.environ.copy()
    crm_env["CC_UPSTREAM_PROFILE"] = "unconfigured"
    crm_env["CC_RENTAL_ARCHIVE_ENABLED"] = "0"
    crm_env["CC_SALE_ARCHIVE_ENABLED"] = "0"
    crm_env["CC_COMMERCIAL_RENTAL_ARCHIVE_ENABLED"] = "0"
    crm_env["CC_COMMERCIAL_SALE_ARCHIVE_ENABLED"] = "0"
    crm_env["CC_SESSION_WATCHDOG_ENABLED"] = "0"
    crm_env["CC_FEATURED_PUSH_ENABLED"] = "0"
    crm_env["CC_QR_LOGIN_AUTO_START"] = "0"
    crm_env["CC_RENTAL_ARCHIVE_DB_PATH"] = str(rental_db)
    crm_env["CC_SALE_ARCHIVE_DB_PATH"] = str(sale_db)
    crm_env["CC_ARCHIVE_VISION_DB_PATH"] = str(vision_db)
    crm_env["CC_CLIENT_MAP_GEO_MASTER_DB_PATH"] = str(geo_db)
    crm_env["CC_CLIENT_MAP_INTERNAL_CODE_MAP_DB_PATH"] = str(icm_db)
    crm_env["CC_CLIENT_MAP_SHARE_DB_PATH"] = str(share_db)
    crm_env["CC_CLIENT_MAP_PUBLIC_INDEX_DB_PATH"] = str(idx_db)
    crm_env["CC_CLIENT_MAP_PUBLIC_BASE_URL"] = cmf_url
    crm_env["CC_CLIENT_MAP_ADMIN_TOKEN"] = ADMIN_TOKEN
    crm_env["PYTHONPATH"] = str(CRM_ROOT)

    cmf_proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory",
            "--host", "127.0.0.1", "--port", str(cmf_port), "--log-level", "warning",
        ],
        cwd=str(SERVICE_ROOT),
        env=cmf_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    crm_proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory",
            "--host", "127.0.0.1", "--port", str(crm_port), "--log-level", "warning",
        ],
        cwd=str(CRM_ROOT),
        env=crm_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    created_short_ids: list[str] = []
    http_auth_check: dict = {}
    dash_checks: dict = {}
    client_pc_checks: dict = {}
    client_mobile_checks: dict = {}
    cmf_health: dict = {}

    cmf_init: dict = {}

    try:
        _wait_for_server(f"{cmf_url}/api/v1/health", timeout_sec=25.0)
        _wait_for_server(f"{crm_url}/api/v1/health", timeout_sec=25.0)

        cmf_health = httpx.get(f"{cmf_url}/api/v1/health", timeout=5.0).json()["data"]
        cmf_init = httpx.get(f"{cmf_url}/api/map/init", timeout=5.0).json()["data"]
        http_auth_check = _verify_8020_http_auth_gates(crm_url, existing_short_id)

        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            dash_checks, custom_sid = run_dashboard_auth_pagination_qr_and_create(
                browser,
                crm_url=crm_url,
                existing_short_id=existing_short_id,
                sample_listings=sample_listings,
                created_short_ids=created_short_ids,
            )
            client_pc_checks = run_client_intersection_and_race_pc(browser, cmf_url, custom_sid)
            client_mobile_checks = run_client_mobile_suite(browser, cmf_url, custom_sid)
            browser.close()
    finally:
        for p in (cmf_proc, crm_proc):
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        if created_short_ids and share_db.exists():
            with sqlite3.connect(str(share_db)) as conn:
                placeholders = ",".join("?" for _ in created_short_ids)
                conn.execute(
                    f"DELETE FROM share_collections WHERE short_id IN ({placeholders})",
                    created_short_ids,
                )
                conn.commit()
                final_share_count = conn.execute("SELECT COUNT(*) FROM share_collections").fetchone()[0]
        else:
            final_share_count = initial_share_count

    with sqlite3.connect(f"file:{geo_db.resolve()}?mode=ro", uri=True) as gm_ro:
        gm_tables = sorted(
            r[0] for r in gm_ro.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        )

    tile_cfg = cmf_init.get("tile_config") or {}
    tile_cfg_ok = bool(tile_cfg.get("url_template")) and "ak=" not in str(
        tile_cfg.get("url_template")
    )

    overall_passed = all(
        [
            cmf_health.get("status") == "ok",
            tile_cfg_ok,
            bool(http_auth_check.get("passed")),
            bool(dash_checks.get("passed")),
            bool(client_pc_checks.get("passed")),
            bool(client_mobile_checks.get("passed")),
            final_share_count == initial_share_count,
            "public_code_map" not in gm_tables,
            "share_collections" not in gm_tables,
        ]
    )

    report = {
        "phase": "client-map-hardening-e2e",
        "crm_requests_made": 0,
        "three_db_migration": {
            "geo_master_tables": gm_tables,
            "geo_master_isolated": (
                "public_code_map" not in gm_tables
                and "share_collections" not in gm_tables
                and "poi_geo_cache" not in gm_tables
            ),
            "initial_share_count": initial_share_count,
            "cleaned_temp_collections": len(created_short_ids),
            "final_share_count": final_share_count,
        },
        "client_map_health": {
            "status": cmf_health.get("status"),
            "degraded_reasons": cmf_health.get("degraded_reasons"),
            "public_index": cmf_health.get("public_index"),
            "tile_config": tile_cfg,
        },
        "http_8020_auth_checks": http_auth_check,
        "dashboard_8020_ui_checks": dash_checks,
        "client_pc_checks": client_pc_checks,
        "client_mobile_checks": client_mobile_checks,
        "overall_passed": overall_passed,
    }
    sys.path.insert(0, str(SERVICE_ROOT))
    from app.domain.sanitize import scan_sensitive_leaks

    leaks = scan_sensitive_leaks(
        report,
        forbidden_literals=[ADMIN_TOKEN] + [s["raw_listing_id"] for s in sample_listings],
    )
    assert leaks == [], f"Sensitive leak in acceptance report: {leaks}"
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if overall_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
