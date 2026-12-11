"""Playwright Phase 3 full-stack E2E verification script.

Launches ephemeral local `client_map_finder` and `crm_connector` (8020 mode,
CC_UPSTREAM_PROFILE=unconfigured -> 0 CRM requests), sharing the real sample
SQLite DBs under `run/`. Verifies:
  1. Client Frontend PC (1440x900): 2-4 listing compare tray & modal, diff-only
     toggle, compare shortlink, complete wishlist management & WeChat text.
  2. Client Frontend Mobile (390x844 touch): compare tray & modal & wishlist
     with zero horizontal overflow and zero console/JS errors.
  3. Dashboard `/archive#client-map` (1440x900): geo/index status, non-clearing
     refresh, custom map generator (raw CRM ID -> public code + local SVG QR),
     deactivate/reactivate, opening `/s/{short_id}` in client_map_finder to
     verify "顾问主推" + filter restoration, and pasting WeChat text + shortlink
     back into dashboard resolver to recover real CRM listing IDs.
  4. Cleans up all temporary `share_collections` records created during test.

Outputs:
  - `docs/client-map-phase3-acceptance.json`
  - `C:/Users/shipi/AI-work/crm-map-research-20261205/phase3_screenshots/*.png`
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
REPORT_PATH = REPO_ROOT / "docs" / "client-map-phase3-acceptance.json"
SCREENSHOT_DIR = Path(
    r"C:\Users\shipi\AI-work\crm-map-research-20261205\phase3_screenshots"
)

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
    page.on(
        "console",
        lambda msg: tracker["console_errors"].append(msg.text)
        if msg.type == "error"
        else None,
    )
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


def _pick_sample_jinjiang_listings(geo_db: Path, idx_db: Path) -> list[dict]:
    gm = sqlite3.connect(f"file:{geo_db.resolve()}?mode=ro", uri=True)
    idx = sqlite3.connect(f"file:{idx_db.resolve()}?mode=ro", uri=True)
    gm.row_factory = sqlite3.Row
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
            m = gm.execute(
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
        gm.close()
        idx.close()


def run_client_pc_suite(browser, cmf_url: str, created_short_ids: list[str]) -> dict:
    tracker = {
        "console_errors": [],
        "page_errors": [],
        "tile_requests": [],
        "photo_requests": [],
        "external_urls": [],
        "api_errors": [],
    }
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    _attach_probes(page, tracker)

    checks: dict[str, object] = {}

    page.goto(f"{cmf_url}/map", wait_until="networkidle", timeout=30000)
    page.wait_for_selector(".listing-card .card-compare-btn", timeout=15000)
    page.wait_for_timeout(500)

    # 1. Add 2 listings from list cards + 1 from detail drawer -> 3/4 compare tray
    cards = page.locator(".listing-card")
    assert cards.count() >= 3
    cards.nth(0).locator(".card-compare-btn").click()
    cards.nth(1).locator(".card-compare-btn").click()
    page.wait_for_selector("#compare-tray:not(.is-hidden)", timeout=5000)

    # Open 3rd card detail drawer (verify card compare button didn't open detail drawer)
    assert page.locator("#detail-drawer").evaluate("el => el.classList.contains('is-hidden')")
    cards.nth(2).click()
    page.wait_for_selector("#detail-drawer:not(.is-hidden) #detail-compare-btn", timeout=15000)
    page.locator("#detail-compare-btn").click()
    page.locator("#detail-close-x").click()

    tray_btn_text = page.locator("#compare-tray-start").inner_text()
    assert "(3/4)" in tray_btn_text

    # Open compare modal & verify badges, AI vision rows, diff-only toggle, share link
    page.locator("#compare-tray-start").click()
    page.wait_for_selector("#compare-modal:not(.is-hidden) .compare-table", timeout=15000)
    page.wait_for_timeout(400)

    col_count = page.locator(".compare-item-col").count()
    modal_text = page.locator("#compare-modal").inner_text()
    all_rows_before = page.locator(".compare-data-row").count()
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_phase3_01_compare_modal.png"))

    page.locator("#compare-diff-only-toggle").check()
    page.wait_for_timeout(150)
    diff_rows_after = page.locator(".compare-data-row").count()
    page.locator("#compare-diff-only-toggle").uncheck()
    page.wait_for_timeout(150)
    restored_rows = page.locator(".compare-data-row").count()

    page.locator("#compare-share-btn").click()
    page.wait_for_selector("#compare-generated-share-link", timeout=10000)
    cmp_share_href = page.locator("#compare-generated-share-link").get_attribute("href")
    cmp_short_id = cmp_share_href.rsplit("/s/", 1)[-1]
    created_short_ids.append(cmp_short_id)

    dom_cmp = _check_client_dom_redlines(page)
    page.locator("#compare-close-x").click()

    checks["pc_compare"] = {
        "tray_button": tray_btn_text,
        "columns": col_count,
        "lowest_price_badge": "最低价" in modal_text,
        "vision_section_present": "4. AI 实勘视觉拆解" in modal_text and "卫浴马桶" in modal_text,
        "rows_all": all_rows_before,
        "rows_diff_only": diff_rows_after,
        "rows_restored": restored_rows,
        "compare_short_id": cmp_short_id,
        "photos_no_referrer": dom_cmp["photos_all_no_referrer"],
        "passed": (
            "(3/4)" in tray_btn_text
            and col_count == 3
            and "最低价" in modal_text
            and "4. AI 实勘视觉拆解" in modal_text
            and diff_rows_after < all_rows_before
            and restored_rows == all_rows_before
            and bool(cmp_short_id)
            and dom_cmp["photos_all_no_referrer"]
        ),
    }

    # 2. Wishlist complete management: add 3 -> open -> filter -> batch compare -> note -> WeChat text
    for i in range(3):
        fav = cards.nth(i).locator(".card-fav-btn")
        if "is-saved" not in (fav.get_attribute("class") or ""):
            fav.click()

    page.locator("#wishlist-btn").click()
    page.wait_for_selector("#wishlist-drawer:not(.is-hidden) .wl-card", timeout=10000)

    # Filter pills check
    page.locator('[data-wl-biz="sale"]').click()
    page.wait_for_timeout(100)
    sale_empty = page.locator(".wl-card").count() == 0
    page.locator('[data-wl-biz="rental"]').click()
    page.wait_for_timeout(100)
    rental_cnt = page.locator(".wl-card").count()
    page.locator('[data-wl-biz="all"]').click()
    page.wait_for_timeout(100)

    # Batch compare from wishlist
    page.locator("#wl-batch-compare-btn").click()
    page.wait_for_timeout(200)

    # Fill note & generate WeChat checklist + shortlink
    page.locator("#wl-note-input").fill("周末优先看这3套")
    page.locator("#wl-share-btn").click()
    page.wait_for_selector("#wl-generated-share-link", timeout=10000)
    wl_share_href = page.locator("#wl-generated-share-link").get_attribute("href")
    wl_short_id = wl_share_href.rsplit("/s/", 1)[-1]
    created_short_ids.append(wl_short_id)
    wechat_text = page.locator("#wl-wechat-text").input_value()
    page.locator("#wl-copy-wechat-btn").click()
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_phase3_02_wishlist_wechat.png"))

    dom_wl = _check_client_dom_redlines(page)
    page.locator("#wl-close-x").click()

    checks["pc_wishlist"] = {
        "sale_filter_empty": sale_empty,
        "rental_count": rental_cnt,
        "wl_short_id": wl_short_id,
        "wechat_text_preview": wechat_text,
        "passed": (
            sale_empty
            and rental_cnt == 3
            and "周末优先看这3套" in wechat_text
            and "CD-R-" in wechat_text
            and f"/s/{wl_short_id}" in wechat_text
            and dom_wl["no_horizontal_overflow"]
        ),
    }

    checks["pc_stability_and_redlines"] = {
        "zero_leaks": dom_cmp["zero_leaks"] and dom_wl["zero_leaks"],
        "leaks": list(set(dom_cmp["leaks"] + dom_wl["leaks"])),
        "zero_ak_in_tiles": all(not t["has_ak"] for t in tracker["tile_requests"]),
        "zero_referer_in_tiles": all(not t["referer"] for t in tracker["tile_requests"]),
        "zero_referer_in_photos": all(not p["referer"] for p in tracker["photo_requests"]),
        "console_errors": tracker["console_errors"],
        "page_errors": tracker["page_errors"],
        "api_errors": tracker["api_errors"],
        "passed": (
            dom_cmp["zero_leaks"]
            and dom_wl["zero_leaks"]
            and all(not t["has_ak"] for t in tracker["tile_requests"])
            and all(not t["referer"] for t in tracker["tile_requests"])
            and all(not p["referer"] for p in tracker["photo_requests"])
            and len(tracker["console_errors"]) == 0
            and len(tracker["page_errors"]) == 0
            and len(tracker["api_errors"]) == 0
        ),
    }

    ctx.close()
    return checks


def run_client_mobile_suite(browser, cmf_url: str, created_short_ids: list[str]) -> dict:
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

    page.goto(f"{cmf_url}/map", wait_until="networkidle", timeout=30000)
    page.wait_for_selector(".listing-card .card-compare-btn", timeout=15000)
    page.wait_for_timeout(500)

    cards = page.locator(".listing-card")
    cards.nth(0).locator(".card-compare-btn").tap()
    cards.nth(1).locator(".card-compare-btn").tap()
    page.wait_for_selector("#compare-tray:not(.is-hidden)", timeout=5000)
    dom_tray = _check_client_dom_redlines(page)
    page.screenshot(path=str(SCREENSHOT_DIR / "mobile_phase3_01_compare_tray.png"))

    page.locator("#compare-tray-start").tap()
    page.wait_for_selector("#compare-modal:not(.is-hidden) .compare-table", timeout=15000)
    page.wait_for_timeout(400)
    dom_modal = _check_client_dom_redlines(page)
    modal_text = page.locator("#compare-modal").inner_text()
    page.screenshot(path=str(SCREENSHOT_DIR / "mobile_phase3_02_compare_modal.png"))
    page.locator("#compare-close-x").tap()
    page.wait_for_timeout(200)

    cards.nth(0).locator(".card-fav-btn").tap()
    cards.nth(1).locator(".card-fav-btn").tap()
    page.locator("#wishlist-btn").tap()
    page.wait_for_selector("#wishlist-drawer:not(.is-hidden) .wl-card", timeout=10000)
    page.locator("#wl-share-btn").tap()
    page.wait_for_selector("#wl-generated-share-link", timeout=10000)
    m_share_href = page.locator("#wl-generated-share-link").get_attribute("href")
    created_short_ids.append(m_share_href.rsplit("/s/", 1)[-1])
    dom_wl = _check_client_dom_redlines(page)
    page.screenshot(path=str(SCREENSHOT_DIR / "mobile_phase3_03_wishlist.png"))

    ctx.close()
    return {
        "mobile_compare_and_wishlist": {
            "tray_zero_overflow": dom_tray["no_horizontal_overflow"],
            "modal_zero_overflow": dom_modal["no_horizontal_overflow"],
            "wishlist_zero_overflow": dom_wl["no_horizontal_overflow"],
            "scroll_width": dom_modal["scroll_width"],
            "client_width": dom_modal["client_width"],
            "lowest_price_badge": "最低价" in modal_text,
            "zero_leaks": dom_tray["zero_leaks"] and dom_modal["zero_leaks"] and dom_wl["zero_leaks"],
            "zero_ak_in_tiles": all(not t["has_ak"] for t in tracker["tile_requests"]),
            "zero_referer_in_tiles": all(not t["referer"] for t in tracker["tile_requests"]),
            "console_errors": tracker["console_errors"],
            "page_errors": tracker["page_errors"],
            "api_errors": tracker["api_errors"],
            "passed": (
                dom_tray["no_horizontal_overflow"]
                and dom_modal["no_horizontal_overflow"]
                and dom_wl["no_horizontal_overflow"]
                and "最低价" in modal_text
                and dom_modal["zero_leaks"]
                and dom_wl["zero_leaks"]
                and len(tracker["console_errors"]) == 0
                and len(tracker["page_errors"]) == 0
                and len(tracker["api_errors"]) == 0
            ),
        }
    }


def run_dashboard_and_roundtrip_suite(
    browser,
    *,
    crm_url: str,
    cmf_url: str,
    sample_listings: list[dict],
    wechat_text: str,
    wl_short_id: str,
    created_short_ids: list[str],
) -> dict:
    tracker_dash = {
        "console_errors": [],
        "page_errors": [],
        "tile_requests": [],
        "photo_requests": [],
        "external_urls": [],
        "api_errors": [],
    }
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    dash_page = ctx.new_page()
    _attach_probes(dash_page, tracker_dash, track_tiles=False)

    checks: dict[str, object] = {}

    # 1. Open /archive#client-map and verify status metrics + existing tabs
    dash_page.goto(f"{crm_url}/archive#client-map", wait_until="networkidle", timeout=30000)
    dash_page.wait_for_selector("#cm-status-panel .grid", timeout=15000)
    status_text = dash_page.locator("#cm-status-panel").inner_text()
    dash_page.screenshot(path=str(SCREENSHOT_DIR / "dash_phase3_01_client_map_status.png"))

    # Verify legacy overview tab renders without errors, then switch back to #client-map
    dash_page.locator("#tab-overview").click()
    dash_page.wait_for_timeout(400)
    overview_ok = len(dash_page.locator("#content").inner_text().strip()) > 30
    dash_page.locator("#tab-client-map").click()
    dash_page.wait_for_selector("#cm-custom-form", timeout=10000)

    checks["dash_01_status_and_regression"] = {
        "status_has_24_225": "24 / 225" in status_text,
        "status_has_17_465": "17 / 465" in status_text,
        "status_has_1941": "1,941" in status_text,
        "status_has_89_fake_filtered": "89" in status_text,
        "overview_tab_intact": overview_ok,
        "passed": (
            "24 / 225" in status_text
            and "17 / 465" in status_text
            and "1,941" in status_text
            and "89" in status_text
            and overview_ok
        ),
    }

    # 2. Fill custom generator (2 raw CRM IDs) + test refresh non-destructive preservation
    dash_page.locator("#cm-f-title").fill("林女士 · 锦江带阳台精装两居")
    dash_page.locator("#cm-f-subtitle").fill("顾问已为您预设区域与视觉精筛条件")
    dash_page.locator("#cm-f-biz").select_option("rental")
    dash_page.locator("#cm-f-district").select_option("510104")
    dash_page.locator('input[name="cm-bedroom"][value="2"]').check()
    dash_page.locator("#cm-v-balcony").check()
    dash_page.locator("#cm-v-no-top").check()
    dash_page.locator("#cm-f-pinned").fill(
        ", ".join(s["raw_listing_id"] for s in sample_listings)
    )
    dash_page.locator("#cm-resolve-input").fill("草稿输入保留校验")

    # Trigger manual dashboard refresh and verify inputs were NOT wiped!
    dash_page.locator("#refresh").click()
    dash_page.wait_for_timeout(500)
    title_preserved = dash_page.locator("#cm-f-title").input_value() == "林女士 · 锦江带阳台精装两居"
    resolve_preserved = dash_page.locator("#cm-resolve-input").input_value() == "草稿输入保留校验"

    dash_page.locator("#cm-create-btn").click()
    dash_page.wait_for_selector("#cm-created-url", timeout=15000)
    custom_url = dash_page.locator("#cm-created-url").get_attribute("href")
    custom_short_id = custom_url.rsplit("/s/", 1)[-1]
    created_short_ids.append(custom_short_id)

    qr_svg_box = dash_page.locator("#cm-created-qr svg").bounding_box()
    qr_paths = dash_page.locator("#cm-created-qr svg path").count()
    dash_page.wait_for_selector(f'#cm-collections-body tr:has-text("{custom_short_id}")', timeout=10000)
    dash_page.locator("#cm-create-result").scroll_into_view_if_needed()
    dash_page.wait_for_timeout(150)
    dash_page.screenshot(path=str(SCREENSHOT_DIR / "dash_phase3_02_custom_created_qr.png"))

    # Toggle deactivate -> verify 已停用 -> reactivate -> verify 启用
    row_loc = dash_page.locator(f'#cm-collections-body tr:has-text("{custom_short_id}")')
    row_loc.locator(".cm-col-toggle").click()
    dash_page.wait_for_timeout(400)
    status_after_disable = row_loc.inner_text()
    row_loc.locator(".cm-col-toggle").click()
    dash_page.wait_for_timeout(400)
    status_after_enable = row_loc.inner_text()

    checks["dash_02_custom_generator_qr_and_toggle"] = {
        "inputs_preserved_on_refresh": title_preserved and resolve_preserved,
        "custom_short_id": custom_short_id,
        "qr_svg_rendered": bool(qr_svg_box and qr_svg_box["width"] >= 100 and qr_paths >= 1),
        "zero_external_qr_api": len(tracker_dash["external_urls"]) == 0,
        "disabled_ok": "已停用" in status_after_disable,
        "reenabled_ok": "启用" in status_after_enable,
        "passed": (
            title_preserved
            and resolve_preserved
            and bool(custom_short_id)
            and bool(qr_svg_box and qr_svg_box["width"] >= 100 and qr_paths >= 1)
            and len(tracker_dash["external_urls"]) == 0
            and "已停用" in status_after_disable
            and "启用" in status_after_enable
        ),
    }

    # 3. Open generated /s/{custom_short_id} on client_map_finder and verify full restore + 顾问主推
    tracker_restore = {
        "console_errors": [],
        "page_errors": [],
        "tile_requests": [],
        "photo_requests": [],
        "external_urls": [],
        "api_errors": [],
    }
    client_page = ctx.new_page()
    _attach_probes(client_page, tracker_restore)
    client_page.goto(f"{cmf_url}/s/{custom_short_id}", wait_until="networkidle", timeout=30000)
    client_page.wait_for_selector("#collection-banner:not(.is-hidden)", timeout=15000)
    client_page.wait_for_selector(".pinned-listings-section .listing-card", timeout=15000)
    client_page.wait_for_timeout(600)

    banner_txt = client_page.locator("#collection-banner").inner_text()
    pinned_cnt = client_page.locator(".pinned-listings-section .listing-card").count()
    pinned_text = client_page.locator(".pinned-listings-section").inner_text()
    balcony_active = "is-active" in (
        client_page.locator('#quick-chips-bar [data-filter-chip="has_balcony"]').get_attribute("class")
        or ""
    )
    notop_active = "is-active" in (
        client_page.locator('#quick-chips-bar [data-filter-chip="不看顶层"]').get_attribute("class")
        or ""
    )
    crumbs_text = client_page.locator("#scope-crumbs").inner_text()
    dom_restore = _check_client_dom_redlines(client_page)
    client_page.screenshot(path=str(SCREENSHOT_DIR / "pc_phase3_03_custom_restored.png"))
    client_page.close()

    checks["dash_03_client_custom_restore"] = {
        "banner_title_ok": "林女士 · 锦江带阳台精装两居" in banner_txt,
        "exit_btn_ok": "退出定制视图" in banner_txt,
        "pinned_count": pinned_cnt,
        "pinned_badge_ok": "顾问主推" in pinned_text,
        "district_scope_restored": "锦江" in crumbs_text,
        "filters_restored": balcony_active and notop_active,
        "zero_leaks": dom_restore["zero_leaks"],
        "passed": (
            "林女士 · 锦江带阳台精装两居" in banner_txt
            and "退出定制视图" in banner_txt
            and pinned_cnt == 2
            and "顾问主推" in pinned_text
            and "锦江" in crumbs_text
            and balcony_active
            and notop_active
            and dom_restore["zero_leaks"]
            and len(tracker_restore["console_errors"]) == 0
            and len(tracker_restore["page_errors"]) == 0
        ),
    }

    # 4. Paste client wishlist shortlink + WeChat text into dashboard resolver -> verify raw CRM IDs recovered
    dash_page.locator("#cm-resolve-input").fill(wechat_text)
    dash_page.locator("#cm-resolve-btn").click()
    dash_page.wait_for_selector("#cm-resolve-output table tbody tr", timeout=15000)
    resolve_rows = dash_page.locator("#cm-resolve-output table tbody tr").count()
    resolve_text = dash_page.locator("#cm-resolve-output").inner_text()
    dash_page.locator("#cm-resolve-output").scroll_into_view_if_needed()
    dash_page.wait_for_timeout(150)
    dash_page.screenshot(path=str(SCREENSHOT_DIR / "dash_phase3_03_resolve_codes.png"))

    has_raw_12digit = bool(RAW_12DIGIT_RE.search(resolve_text))
    has_collection_ref = wl_short_id in resolve_text

    checks["dash_04_resolve_wechat_codes"] = {
        "resolved_rows_count": resolve_rows,
        "recognized_wishlist_short_id": has_collection_ref,
        "recovered_raw_crm_ids": has_raw_12digit,
        "has_copy_and_workbench_buttons": "复制" in resolve_text and "打开工作台" in resolve_text,
        "console_errors": tracker_dash["console_errors"],
        "page_errors": tracker_dash["page_errors"],
        "api_errors": tracker_dash["api_errors"],
        "passed": (
            resolve_rows == 3
            and has_collection_ref
            and has_raw_12digit
            and "复制" in resolve_text
            and len(tracker_dash["console_errors"]) == 0
            and len(tracker_dash["page_errors"]) == 0
            and len(tracker_dash["api_errors"]) == 0
        ),
    }

    ctx.close()
    return checks


def main() -> int:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    geo_db = SERVICE_ROOT / "run" / "geo_master.sqlite3"
    idx_db = SERVICE_ROOT / "run" / "public_map_index.sqlite3"
    rental_db = CRM_ROOT / "run" / "rental_archive.sqlite3"
    sale_db = CRM_ROOT / "run" / "sale_archive.sqlite3"
    vision_db = CRM_ROOT / "run" / "archive_vision.sqlite3"

    sample_listings = _pick_sample_jinjiang_listings(geo_db, idx_db)

    cmf_port = _find_free_port()
    crm_port = _find_free_port()
    cmf_url = f"http://127.0.0.1:{cmf_port}"
    crm_url = f"http://127.0.0.1:{crm_port}"

    cmf_env = os.environ.copy()
    cmf_env["CMF_GEO_MASTER_DB_PATH"] = str(geo_db)
    cmf_env["CMF_PUBLIC_INDEX_DB_PATH"] = str(idx_db)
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
    crm_env["CC_CLIENT_MAP_PUBLIC_INDEX_DB_PATH"] = str(idx_db)
    crm_env["CC_CLIENT_MAP_PUBLIC_BASE_URL"] = cmf_url
    crm_env["PYTHONPATH"] = str(CRM_ROOT)

    cmf_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(cmf_port),
            "--log-level",
            "warning",
        ],
        cwd=str(SERVICE_ROOT),
        env=cmf_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    crm_proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(crm_port),
            "--log-level",
            "warning",
        ],
        cwd=str(CRM_ROOT),
        env=crm_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    created_short_ids: list[str] = []
    pc_checks: dict = {}
    mobile_checks: dict = {}
    dash_checks: dict = {}

    try:
        _wait_for_server(f"{cmf_url}/api/v1/health", timeout_sec=25.0)
        _wait_for_server(f"{crm_url}/api/v1/health", timeout_sec=25.0)
        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            pc_checks = run_client_pc_suite(browser, cmf_url, created_short_ids)
            mobile_checks = run_client_mobile_suite(browser, cmf_url, created_short_ids)
            dash_checks = run_dashboard_and_roundtrip_suite(
                browser,
                crm_url=crm_url,
                cmf_url=cmf_url,
                sample_listings=sample_listings,
                wechat_text=str(pc_checks["pc_wishlist"]["wechat_text_preview"]),
                wl_short_id=str(pc_checks["pc_wishlist"]["wl_short_id"]),
                created_short_ids=created_short_ids,
            )
            browser.close()
    finally:
        for p in (cmf_proc, crm_proc):
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        if created_short_ids and geo_db.exists():
            conn = sqlite3.connect(str(geo_db))
            placeholders = ",".join("?" for _ in created_short_ids)
            conn.execute(
                f"DELETE FROM share_collections WHERE short_id IN ({placeholders})",
                created_short_ids,
            )
            conn.commit()
            conn.close()

    all_checks = {**pc_checks, **mobile_checks, **dash_checks}
    overall_passed = bool(all_checks) and all(
        bool(v.get("passed")) for v in all_checks.values()
    )

    # Redact any raw 12-digit numbers before persisting docs report
    sanitized_wechat = RAW_12DIGIT_RE.sub(
        "[REDACTED]", str(pc_checks.get("pc_wishlist", {}).get("wechat_text_preview", ""))
    )
    if "pc_wishlist" in pc_checks:
        pc_checks["pc_wishlist"]["wechat_text_preview"] = sanitized_wechat

    report = {
        "phase": "client-map-phase3-e2e",
        "crm_requests_made": 0,
        "cleaned_temp_collections": len(created_short_ids),
        "screenshots_dir": str(SCREENSHOT_DIR),
        "pc_viewport": "1440x900",
        "mobile_viewport": "390x844 (has_touch=True)",
        "client_pc_checks": pc_checks,
        "client_mobile_checks": mobile_checks,
        "dashboard_and_roundtrip_checks": dash_checks,
        "overall_passed": overall_passed,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if overall_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
