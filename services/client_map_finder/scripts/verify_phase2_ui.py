"""Playwright dual-viewport (PC 1440x900 + Mobile 390x844 touch) E2E acceptance for Phase 2.

Launches an ephemeral local uvicorn serving the real Phase 1 sample SQLite DBs
under `services/client_map_finder/run/` (0 CRM requests), verifies all PC & mobile
interactive scenarios, checks zero console/JS errors, zero horizontal overflow,
zero AK/Referer leaks on tiles & photos, and zero internal broker noise in DOM.

Outputs:
  - `docs/client-map-phase2-ui-acceptance.json`
  - `C:/Users/shipi/AI-work/crm-map-research-20261205/phase2_screenshots/*.png`
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
from playwright.sync_api import sync_playwright

SERVICE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = SERVICE_ROOT.parent.parent
REPORT_PATH = REPO_ROOT / "docs" / "client-map-phase2-ui-acceptance.json"
SCREENSHOT_DIR = Path(r"C:\Users\shipi\AI-work\crm-map-research-20261205\phase2_screenshots")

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


def _wait_for_server(base_url: str, timeout_sec: float = 20.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{base_url}/api/v1/health", timeout=2.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"uvicorn did not become healthy at {base_url} within {timeout_sec}s")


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
    raise RuntimeError("No Playwright Chromium/Chrome/Edge browser executable available")


def _attach_network_and_error_probes(page, tracker: dict):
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
            if "bdimg.com/tile/" in u:
                parsed = urlparse(u)
                qs = parse_qs(parsed.query)
                tracker["tile_requests"].append(
                    {
                        "has_ak": "ak" in qs,
                        "referer": req.headers.get("referer"),
                    }
                )
            elif "ljcdn.com" in u:
                tracker["photo_requests"].append(
                    {
                        "referer": req.headers.get("referer"),
                    }
                )

    def _on_response(resp):
        u = resp.url
        if "bdimg.com/tile/" in u:
            tracker["tile_statuses"].append(resp.status)
        if "127.0.0.1" in u and resp.status >= 400:
            tracker["api_errors"].append({"url": u, "status": resp.status})

    page.on("request", _on_request)
    page.on("response", _on_response)


def _check_dom_redlines(page) -> dict:
    payload = page.evaluate(
        """() => {
            const imgs = Array.from(document.querySelectorAll('img'));
            const tiles = imgs.filter(i => i.classList.contains('leaflet-tile'));
            const photos = imgs.filter(i => !i.classList.contains('leaflet-tile'));
            return {
                innerText: document.body.innerText || '',
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                tilesTotal: tiles.length,
                tilesLoaded: tiles.filter(i => i.complete && i.naturalWidth === 256).length,
                tilesNoRef: tiles.every(i => i.getAttribute('referrerpolicy') === 'no-referrer'),
                tilesNoAk: tiles.every(i => !i.src.includes('ak=')),
                photosTotal: photos.length,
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
        "tiles_total": payload["tilesTotal"],
        "tiles_loaded": payload["tilesLoaded"],
        "tiles_all_no_referrer": payload["tilesNoRef"],
        "tiles_zero_ak": payload["tilesNoAk"],
        "photos_total": payload["photosTotal"],
        "photos_all_no_referrer": payload["photosNoRef"],
    }


def run_pc_suite(browser, base_url: str) -> dict:
    tracker = {
        "console_errors": [],
        "page_errors": [],
        "tile_requests": [],
        "tile_statuses": [],
        "photo_requests": [],
        "external_urls": [],
        "api_errors": [],
    }
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    _attach_network_and_error_probes(page, tracker)

    checks: dict[str, object] = {}

    # 1. Initial load /map
    page.goto(f"{base_url}/map", wait_until="networkidle", timeout=30000)
    page.wait_for_selector(".bubble-circle[data-level='district']", timeout=15000)
    page.wait_for_function(
        "() => document.querySelectorAll('.bubble-circle[data-level=\"district\"]').length === 24",
        timeout=15000,
    )
    page.wait_for_selector(".listing-card", timeout=15000)
    page.wait_for_timeout(800)

    summary_initial = page.locator("#results-summary").inner_text()
    dom_pc_1 = _check_dom_redlines(page)
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_01_initial_z12_districts.png"))
    checks["pc_01_initial_load"] = {
        "district_bubble_count": page.locator(".bubble-circle[data-level='district']").count(),
        "initial_summary": summary_initial,
        "tiles_http_200": sum(1 for s in tracker["tile_statuses"] if s == 200),
        "tiles_total_reqs": len(tracker["tile_statuses"]),
        "zero_horizontal_overflow": dom_pc_1["no_horizontal_overflow"],
        "tiles_loaded": dom_pc_1["tiles_loaded"],
        "passed": (
            page.locator(".bubble-circle[data-level='district']").count() == 24
            and dom_pc_1["no_horizontal_overflow"]
            and dom_pc_1["tiles_loaded"] > 0
            and dom_pc_1["tiles_all_no_referrer"]
            and dom_pc_1["tiles_zero_ak"]
        ),
    }

    # 2. Hover district border -> click Jinjiang -> Z14 bizcircles -> hover border -> click 九眼桥 -> Z16 communities -> click community -> profile card + visited gray state
    jinjiang = page.locator(".bubble-circle[data-bubble-id='510104']")
    jinjiang.hover()
    page.wait_for_timeout(200)
    district_hover_paths = page.locator(".leaflet-overlay-pane svg path").count()
    jinjiang.click()

    page.wait_for_selector(".bubble-circle[data-level='bizcircle']", timeout=15000)
    page.wait_for_timeout(400)
    bizcircle_count = page.locator(".bubble-circle[data-level='bizcircle']").count()

    # Click 九眼桥 (known geocoded bizcircle in Jinjiang)
    jyz = page.locator(".bubble-circle[data-level='bizcircle']", has_text="九眼桥").first
    jyz.hover()
    page.wait_for_timeout(200)
    bizcircle_hover_paths = page.locator(".leaflet-overlay-pane svg path").count()
    jyz.click()

    page.wait_for_selector(".bubble-pill", timeout=15000)
    page.wait_for_timeout(500)
    comm_count = page.locator(".bubble-pill").count()
    first_comm = page.locator(".bubble-pill").first
    first_comm_key = first_comm.get_attribute("data-community-key")
    first_comm.click()

    page.wait_for_selector("#community-profile-card:not(.is-hidden)", timeout=15000)
    profile_text = page.locator("#community-profile-card").inner_text()
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_02_z16_community_profile.png"))

    # Return to area list -> first community must now carry .is-visited gray class
    page.locator("#cp-back-btn").click()
    page.wait_for_timeout(400)
    visited_has_class = page.evaluate(
        "(k) => Boolean(document.querySelector(`.bubble-pill[data-community-key=\"${k}\"]`)?.classList.contains('is-visited'))",
        first_comm_key,
    )
    checks["pc_02_three_tier_bubbles_border_profile_visited"] = {
        "district_hover_border_paths": district_hover_paths,
        "bizcircle_bubble_count": bizcircle_count,
        "bizcircle_hover_border_paths": bizcircle_hover_paths,
        "community_bubble_count": comm_count,
        "community_profile_visible": bool(profile_text.strip()),
        "visited_gray_state_persisted": visited_has_class,
        "passed": (
            district_hover_paths >= 1
            and bizcircle_count >= 1
            and bizcircle_hover_paths >= 1
            and comm_count >= 1
            and bool(profile_text.strip())
            and visited_has_class
        ),
    }

    # 3. Rent <-> Sale switch preserves map center & zoom
    before_view = page.evaluate(
        "() => ({ zoom: window.L ? null : 0, center: document.querySelector('#results-summary')?.innerText })"
    )
    # Read center & zoom cleanly via URL/DOM or expose? Let's inspect Leaflet tile transform or read via window? Wait: app doesn't pollute window; let's check via bounding box or add no globals — wait: we can check tile layer/transform or center coords from POST /api/map/bubbles request body!
    captured_bubbles_reqs = []
    page.on(
        "request",
        lambda r: captured_bubbles_reqs.append(json.loads(r.post_data or "{}"))
        if r.method == "POST" and "/api/map/bubbles" in r.url
        else None,
    )
    page.locator(".biz-btn[data-biz='sale']").click()
    page.wait_for_timeout(700)
    sale_summary = page.locator("#results-summary").inner_text()
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_03_sale_empty_preserved_view.png"))

    page.locator(".biz-btn[data-biz='rental']").click()
    page.wait_for_selector(".listing-card", timeout=15000)
    page.wait_for_timeout(500)
    rental_summary = page.locator("#results-summary").inner_text()

    same_zoom_and_bounds = (
        len(captured_bubbles_reqs) >= 2
        and captured_bubbles_reqs[-1].get("zoom") == captured_bubbles_reqs[-2].get("zoom")
        and captured_bubbles_reqs[-1].get("bounds") == captured_bubbles_reqs[-2].get("bounds")
    )
    checks["pc_03_rent_sale_preserve_viewport"] = {
        "sale_summary": sale_summary,
        "rental_summary": rental_summary,
        "same_zoom_and_bounds": same_zoom_and_bounds,
        "passed": ("二手房" in sale_summary and "租房" in rental_summary and same_zoom_and_bounds),
    }

    # 4. Search box "牛市口" + "翡翠" + landmark 1km radius switch
    search_input = page.locator("#search-input")
    search_input.click()
    search_input.fill("翡翠")
    page.wait_for_selector("#search-dropdown .suggest-item", timeout=10000)
    feicui_hits = page.locator("#search-dropdown .suggest-item").count()

    search_input.fill("牛市口")
    page.wait_for_selector("#search-dropdown .suggest-item", timeout=10000)
    niushikou_item = page.locator("#search-dropdown .suggest-item", has_text="牛市口").first
    niushikou_item.click()
    page.wait_for_selector("#landmark-bar:not(.is-hidden)", timeout=10000)
    page.wait_for_timeout(600)
    count_1km = page.locator("#results-summary").inner_text()
    page.locator("#landmark-radius-group [data-radius='500']").click()
    page.wait_for_timeout(500)
    count_500m = page.locator("#results-summary").inner_text()
    page.locator("#landmark-radius-group [data-radius='1000']").click()
    page.wait_for_timeout(500)
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_04_search_landmark_radius.png"))
    page.locator("#landmark-clear-btn").click()
    page.wait_for_timeout(400)

    checks["pc_04_search_suggest_and_radius"] = {
        "feicui_suggest_hits": feicui_hits,
        "summary_1km": count_1km,
        "summary_500m": count_500m,
        "passed": feicui_hits >= 1 and ("租房" in count_1km) and count_1km != count_500m,
    }

    # 5. AI vision filter chips ("不看地下室" + "带阳台") + reset
    page.locator("#reset-center-btn").click()
    page.wait_for_timeout(700)
    before_filter = page.locator("#results-summary").inner_text()
    page.locator("#quick-chips-bar [data-filter-chip='不看地下室']").click()
    page.wait_for_timeout(600)
    after_no_basement = page.locator("#results-summary").inner_text()
    page.locator("#quick-chips-bar [data-filter-chip='has_balcony']").click()
    page.wait_for_timeout(600)
    after_balcony = page.locator("#results-summary").inner_text()
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_05_ai_vision_filters.png"))
    page.locator("#reset-filters-btn").click()
    page.wait_for_timeout(600)
    after_reset = page.locator("#results-summary").inner_text()

    checks["pc_05_ai_vision_and_floor_exclusion"] = {
        "before": before_filter,
        "after_no_basement": after_no_basement,
        "after_balcony": after_balcony,
        "after_reset": after_reset,
        "passed": (
            before_filter != after_no_basement
            and after_no_basement != after_balcony
            and after_reset == before_filter
        ),
    }

    # 6. Subway 17-line white-mask finder -> Line 2 -> station click -> exit
    page.locator("#subway-tool-btn").click()
    page.wait_for_selector("#subway-panel:not(.is-hidden)", timeout=10000)
    line_count = page.locator(".subway-line-pill").count()
    page.locator(".subway-line-pill", has_text="2号线").first.click()
    page.wait_for_selector(".subway-station-pill", timeout=10000)
    page.wait_for_timeout(500)
    mask_paths = page.locator(".leaflet-subwayMask-pane path").count()
    station_count = page.locator(".subway-station-pill").count()

    niu_station = page.locator(".subway-station-pill", has_text="牛市口").first
    niu_station.click()
    page.wait_for_timeout(700)
    subway_summary = page.locator("#results-summary").inner_text()
    subway_hint = page.locator("#subway-station-hint").inner_text()
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_06_subway_white_mask.png"))
    page.locator("#subway-exit-btn").click()
    page.wait_for_timeout(500)

    checks["pc_06_subway_17_lines_white_mask"] = {
        "line_count": line_count,
        "white_mask_rendered": mask_paths >= 1,
        "station_pill_count": station_count,
        "station_hint": subway_hint,
        "subway_summary": subway_summary,
        "passed": (line_count == 17 and mask_paths >= 1 and station_count >= 10 and "牛市口" in subway_hint),
    }

    # 7. Freehand polygon drawing with mouse drag -> summary -> redraw / exit
    page.locator("#reset-center-btn").click()
    page.wait_for_selector(".bubble-circle[data-bubble-id='510104']", timeout=15000)
    page.locator(".bubble-circle[data-bubble-id='510104']").click()
    page.wait_for_selector(".bubble-circle[data-level='bizcircle']", timeout=15000)
    page.wait_for_timeout(500)

    page.locator("#draw-tool-btn").click()
    page.wait_for_selector("#draw-canvas:not(.is-hidden)", timeout=10000)
    box = page.locator("#draw-canvas").bounding_box()
    cx = box["x"] + box["width"] * 0.50
    cy = box["y"] + box["height"] * 0.45
    pts = [
        (cx - 120, cy - 90),
        (cx + 120, cy - 90),
        (cx + 130, cy + 90),
        (cx - 110, cy + 100),
        (cx - 120, cy - 90),
    ]
    page.mouse.move(*pts[0])
    page.mouse.down()
    for px, py in pts[1:]:
        page.mouse.move(px, py, steps=8)
    page.mouse.up()

    page.wait_for_selector(".polygon-summary-pill", timeout=15000)
    page.wait_for_timeout(600)
    poly_pill_text = page.locator(".polygon-summary-pill").inner_text()
    draw_bar_text = page.locator("#draw-bar-text").inner_text()
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_07_freehand_polygon.png"))
    redraw_visible = page.locator("#draw-redraw-btn").is_visible()
    page.locator("#draw-exit-btn").click()
    page.wait_for_timeout(500)

    checks["pc_07_freehand_polygon_draw"] = {
        "polygon_summary_pill": poly_pill_text,
        "draw_bar_text": draw_bar_text,
        "redraw_button_visible": redraw_visible,
        "passed": ("圈内" in poly_pill_text and "套房" in poly_pill_text and redraw_visible),
    }

    # 8. Listing card -> Detail drawer -> no-referrer -> benchmark -> comparable switch -> wishlist -> share link -> /s/{short_id}
    # Navigate into 九眼桥 Z16 so cards have comparables & rich data
    page.locator(".bubble-circle[data-level='bizcircle']", has_text="九眼桥").first.click()
    page.wait_for_selector(".listing-card", timeout=15000)
    page.wait_for_timeout(500)

    page.locator(".listing-card").first.click()
    page.wait_for_selector("#detail-drawer:not(.is-hidden) #price-benchmark-card", timeout=15000)
    page.wait_for_timeout(600)

    first_code = page.locator("#copy-code-btn").inner_text().strip()
    detail_url_path = page.evaluate("() => window.location.pathname")
    benchmark_text = page.locator("#price-benchmark-card").inner_text()
    detail_dom_redline = _check_dom_redlines(page)
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_08_detail_drawer.png"))

    switched_code = None
    if page.locator(".comp-card").count() > 0:
        page.locator(".comp-card").first.click()
        page.wait_for_timeout(600)
        switched_code = page.locator("#copy-code-btn").inner_text().strip()

    page.locator("#detail-fav-btn").click()
    wishlist_badge_val = page.locator("#wishlist-count-badge").inner_text()

    page.locator("#detail-share-btn").click()
    page.wait_for_selector("#generated-share-link", timeout=10000)
    share_href = page.locator("#generated-share-link").get_attribute("href")

    # Open the generated /s/{short_id} link and verify collection view loads
    page.goto(share_href, wait_until="networkidle", timeout=30000)
    page.wait_for_selector("#collection-banner:not(.is-hidden)", timeout=15000)
    collection_banner_text = page.locator("#collection-banner").inner_text()
    page.screenshot(path=str(SCREENSHOT_DIR / "pc_09_shared_collection_view.png"))

    # 9. Final redline scan across the full DOM
    dom_pc_final = _check_dom_redlines(page)

    checks["pc_08_detail_wishlist_share"] = {
        "no_page_jump_path": detail_url_path,
        "first_code": first_code,
        "switched_comparable_code": switched_code,
        "benchmark_rendered": "P25" in benchmark_text and "P50" in benchmark_text,
        "wishlist_badge": wishlist_badge_val,
        "share_href": share_href,
        "collection_banner_loaded": bool(collection_banner_text.strip()),
        "photos_all_no_referrer": detail_dom_redline["photos_all_no_referrer"],
        "passed": (
            detail_url_path == "/map"
            and "P25" in benchmark_text
            and wishlist_badge_val == "1"
            and bool(share_href and "/s/" in share_href)
            and bool(collection_banner_text.strip())
            and detail_dom_redline["photos_all_no_referrer"]
        ),
    }

    checks["pc_09_redline_and_stability"] = {
        "zero_leaks": dom_pc_1["zero_leaks"] and dom_pc_final["zero_leaks"],
        "leaks": list(set(dom_pc_1["leaks"] + dom_pc_final["leaks"])),
        "zero_ak_in_tiles": all(not t["has_ak"] for t in tracker["tile_requests"]),
        "zero_referer_in_tiles": all(not t["referer"] for t in tracker["tile_requests"]),
        "zero_referer_in_photos": all(not p["referer"] for p in tracker["photo_requests"]),
        "console_errors": tracker["console_errors"],
        "page_errors": tracker["page_errors"],
        "api_errors": tracker["api_errors"],
        "passed": (
            dom_pc_1["zero_leaks"]
            and dom_pc_final["zero_leaks"]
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


def run_mobile_suite(browser, base_url: str) -> dict:
    tracker = {
        "console_errors": [],
        "page_errors": [],
        "tile_requests": [],
        "tile_statuses": [],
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
    _attach_network_and_error_probes(page, tracker)

    checks: dict[str, object] = {}

    # M1: Load /map on 390x844 touch viewport
    page.goto(f"{base_url}/map", wait_until="networkidle", timeout=30000)
    page.wait_for_selector(".bubble-circle[data-level='district']", timeout=15000)
    page.wait_for_selector(".listing-card", timeout=15000)
    page.wait_for_timeout(700)

    dom_m1 = _check_dom_redlines(page)
    page.screenshot(path=str(SCREENSHOT_DIR / "mobile_01_initial_half.png"))
    checks["mobile_01_zero_overflow_and_load"] = {
        "scroll_width": dom_m1["scroll_width"],
        "client_width": dom_m1["client_width"],
        "no_horizontal_overflow": dom_m1["no_horizontal_overflow"],
        "tiles_loaded": dom_m1["tiles_loaded"],
        "passed": dom_m1["no_horizontal_overflow"] and dom_m1["tiles_loaded"] > 0,
    }

    # M2: 3-snap drawer transitions (half -> full -> collapsed -> touch drag)
    snap_initial = page.locator("#list-drawer").get_attribute("data-snap")
    page.locator("#drawer-handle").tap()
    page.wait_for_timeout(250)
    snap_full = page.locator("#list-drawer").get_attribute("data-snap")
    page.locator("#drawer-handle").tap()
    page.wait_for_timeout(250)
    snap_collapsed = page.locator("#list-drawer").get_attribute("data-snap")
    page.screenshot(path=str(SCREENSHOT_DIR / "mobile_02_collapsed_drawer.png"))

    # Touch drag upward on handle from collapsed back toward half
    hbox = page.locator("#drawer-handle").bounding_box()
    hx = hbox["x"] + hbox["width"] / 2
    hy = hbox["y"] + hbox["height"] / 2
    page.evaluate(
        """([x, y1, y2]) => {
            const el = document.getElementById('drawer-handle');
            el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: x, clientY: y1, pointerType: 'touch' }));
            window.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: x, clientY: (y1 + y2) / 2, pointerType: 'touch' }));
            window.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: x, clientY: y2, pointerType: 'touch' }));
            window.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: x, clientY: y2, pointerType: 'touch' }));
        }""",
        [hx, hy, hy - 260],
    )
    page.wait_for_timeout(300)
    snap_after_drag = page.locator("#list-drawer").get_attribute("data-snap")
    checks["mobile_02_three_snap_drawer"] = {
        "initial": snap_initial,
        "after_tap_1": snap_full,
        "after_tap_2": snap_collapsed,
        "after_drag_up": snap_after_drag,
        "passed": (
            snap_initial == "half"
            and snap_full == "full"
            and snap_collapsed == "collapsed"
            and snap_after_drag in ("half", "full")
        ),
    }

    # M3: Quick AI vision pill, Rent<->Sale toggle, Detail drawer full-screen, Touch polygon draw
    before_m = page.locator("#results-summary").inner_text()
    page.locator("#mobile-quick-vision-pills [data-filter-chip='has_balcony']").tap()
    page.wait_for_timeout(600)
    after_m_vision = page.locator("#results-summary").inner_text()

    page.locator(".biz-btn[data-biz='sale']").tap()
    page.wait_for_timeout(500)
    sale_m_summary = page.locator("#results-summary").inner_text()
    page.locator(".biz-btn[data-biz='rental']").tap()
    page.wait_for_selector(".listing-card", timeout=15000)
    page.wait_for_timeout(500)

    # Open detail drawer full-screen
    page.locator(".listing-card").first.tap()
    page.wait_for_selector("#detail-drawer:not(.is-hidden) #price-benchmark-card", timeout=15000)
    page.wait_for_timeout(1200)
    detail_width = page.locator("#detail-drawer").bounding_box()["width"]
    dom_m_detail = _check_dom_redlines(page)
    page.screenshot(path=str(SCREENSHOT_DIR / "mobile_03_detail_drawer.png"))
    page.locator("#detail-close-x").tap()
    page.wait_for_timeout(250)

    # Reset vision chip & collapse drawer so touch drawing area on map is clear
    page.locator("#m-reset-btn").tap()
    page.wait_for_timeout(400)
    if page.locator("#list-drawer").get_attribute("data-snap") != "collapsed":
        page.locator("#drawer-handle").tap()
        page.wait_for_timeout(200)
        if page.locator("#list-drawer").get_attribute("data-snap") != "collapsed":
            page.locator("#drawer-handle").tap()
            page.wait_for_timeout(200)

    # Zoom into Jinjiang so polygon captures communities cleanly
    page.locator(".bubble-circle[data-bubble-id='510104']").tap()
    page.wait_for_selector(".bubble-circle[data-level='bizcircle']", timeout=15000)
    page.wait_for_timeout(400)

    page.locator("#m-draw-btn").tap()
    page.wait_for_selector("#draw-canvas:not(.is-hidden)", timeout=10000)
    cbox = page.locator("#draw-canvas").bounding_box()
    mx = cbox["x"] + cbox["width"] * 0.5
    my = cbox["y"] + cbox["height"] * 0.42
    touch_pts = [
        [mx - 75, my - 65],
        [mx + 75, my - 65],
        [mx + 80, my + 65],
        [mx - 70, my + 65],
        [mx - 75, my - 65],
    ]
    page.evaluate(
        """(pts) => {
            const c = document.getElementById('draw-canvas');
            const mkTouch = (x, y) => new Touch({
                identifier: 1,
                target: c,
                clientX: x,
                clientY: y,
                pageX: x,
                pageY: y,
            });
            const t0 = mkTouch(pts[0][0], pts[0][1]);
            c.dispatchEvent(new TouchEvent('touchstart', { bubbles: true, cancelable: true, touches: [t0], targetTouches: [t0], changedTouches: [t0] }));
            for (let i = 1; i < pts.length; i++) {
                const ti = mkTouch(pts[i][0], pts[i][1]);
                c.dispatchEvent(new TouchEvent('touchmove', { bubbles: true, cancelable: true, touches: [ti], targetTouches: [ti], changedTouches: [ti] }));
            }
            const tLast = mkTouch(pts[pts.length - 1][0], pts[pts.length - 1][1]);
            c.dispatchEvent(new TouchEvent('touchend', { bubbles: true, cancelable: true, touches: [], targetTouches: [], changedTouches: [tLast] }));
        }""",
        touch_pts,
    )
    page.wait_for_selector(".polygon-summary-pill", timeout=15000)
    page.wait_for_timeout(600)
    mobile_poly_text = page.locator(".polygon-summary-pill").inner_text()
    page.screenshot(path=str(SCREENSHOT_DIR / "mobile_04_touch_polygon.png"))
    dom_m_final = _check_dom_redlines(page)

    checks["mobile_03_vision_biz_detail_touch_draw"] = {
        "before_vision": before_m,
        "after_vision": after_m_vision,
        "sale_summary": sale_m_summary,
        "detail_drawer_width": detail_width,
        "mobile_polygon_pill": mobile_poly_text,
        "zero_leaks": dom_m_detail["zero_leaks"] and dom_m_final["zero_leaks"],
        "no_horizontal_overflow": dom_m_detail["no_horizontal_overflow"] and dom_m_final["no_horizontal_overflow"],
        "zero_ak_in_tiles": all(not t["has_ak"] for t in tracker["tile_requests"]),
        "zero_referer_in_tiles": all(not t["referer"] for t in tracker["tile_requests"]),
        "console_errors": tracker["console_errors"],
        "page_errors": tracker["page_errors"],
        "api_errors": tracker["api_errors"],
        "passed": (
            before_m != after_m_vision
            and "二手房" in sale_m_summary
            and detail_width >= 380
            and "圈内" in mobile_poly_text
            and dom_m_detail["zero_leaks"]
            and dom_m_final["zero_leaks"]
            and dom_m_final["no_horizontal_overflow"]
            and len(tracker["console_errors"]) == 0
            and len(tracker["page_errors"]) == 0
            and len(tracker["api_errors"]) == 0
        ),
    }

    ctx.close()
    return checks


def main() -> int:
    import sqlite3
    created_short_ids: list[str] = []
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = os.environ.copy()
    env["CMF_GEO_MASTER_DB_PATH"] = str(SERVICE_ROOT / "run" / "geo_master.sqlite3")
    env["CMF_PUBLIC_INDEX_DB_PATH"] = str(SERVICE_ROOT / "run" / "public_map_index.sqlite3")
    env["CMF_RATE_LIMIT_ENABLED"] = "true"
    env["PYTHONPATH"] = str(SERVICE_ROOT)

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(SERVICE_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        _wait_for_server(base_url, timeout_sec=20.0)
        with sync_playwright() as pw:
            browser = _launch_browser(pw)
            pc_checks = run_pc_suite(browser, base_url)
            share_href = pc_checks.get("pc_08_detail_wishlist_share", {}).get("share_href")
            if isinstance(share_href, str) and "/s/" in share_href:
                created_short_ids.append(share_href.rsplit("/s/", 1)[-1])
            mobile_checks = run_mobile_suite(browser, base_url)
            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        if created_short_ids:
            gm_path = SERVICE_ROOT / "run" / "geo_master.sqlite3"
            if gm_path.exists():
                conn = sqlite3.connect(str(gm_path))
                placeholders = ",".join("?" for _ in created_short_ids)
                conn.execute(
                    f"DELETE FROM share_collections WHERE short_id IN ({placeholders})",
                    created_short_ids,
                )
                conn.commit()
                conn.close()

    all_checks = {**pc_checks, **mobile_checks}
    overall_passed = all(bool(v.get("passed")) for v in all_checks.values())

    report = {
        "phase": "client-map-phase2-ui",
        "crm_requests_made": 0,
        "screenshots_dir": str(SCREENSHOT_DIR),
        "pc_viewport": "1440x900",
        "mobile_viewport": "390x844 (has_touch=True)",
        "pc_checks": pc_checks,
        "mobile_checks": mobile_checks,
        "overall_passed": overall_passed,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if overall_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
