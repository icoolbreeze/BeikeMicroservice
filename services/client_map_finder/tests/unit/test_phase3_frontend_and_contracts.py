"""Phase 3 tests: compare/wishlist/custom-map frontend static checks and API contracts."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.domain.models import GeoCommunity, GeoDistrict, GeoSubwayLine, GeoSubwayStation
from app.domain.sanitize import scan_sensitive_leaks
from app.etl.build_public_map_index import build_public_map_index
from app.etl.sync_community_geo import recompute_all_subway_edges
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.settings import Settings
from app.infrastructure.share_store import ShareRuntimeStore
from app.main import STATIC_DIR, create_app
from tests.fixtures_helper import (
    create_synthetic_publication_manifest,
    create_synthetic_rental_db,
    create_synthetic_vision_db,
)


def _build_phase3_app(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"
    vision_db = tmp_path / "vision.sqlite3"

    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts([GeoDistrict("510104", "锦江", 30.6318, 104.1118)])
    gm.upsert_subway_lines([GeoSubwayLine("L2", "2号线", 2)])
    gm.upsert_subway_stations([GeoSubwayStation("L2:S1", "L2", "牛市口", 30.6437, 104.1144, 1)])
    gm.upsert_communities(
        [GeoCommunity("C100", "C100", "翡翠城一期", None, "510104", "锦江", "牛市口", 30.644, 104.113, "test")]
    )
    recompute_all_subway_edges(gm)

    create_synthetic_rental_db(
        rental_db,
        [
            {
                "listing_id": f"R_CMP_{i}",
                "community": "翡翠城一期",
                "payload": {
                    "list": {
                        "resblock_id": "C100",
                        "community": "翡翠城一期",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": 2400.0 + i * 300.0,
                        "area_sqm": 68.0 + i * 6.0,
                        "bedroom_amount": 2,
                        "floor_desc": "中楼层",
                        "orientation": "南",
                    },
                    "detail": {
                        "house_info": {
                            "property_info": {
                                "building_year": 2019,
                                "building_type": "板楼",
                                "tenement_fee": "2.6",
                                "green_rate": 35.0,
                                "parking_ratio": "1:1.2",
                                "elevator": "有",
                                "ti_hu_ratio": "2梯4户",
                            }
                        }
                    },
                },
            }
            for i in range(4)
        ],
    )

    create_synthetic_vision_db(
        vision_db,
        vision_rows=[
            {"biz": "rent", "listing_id": "R_CMP_0", "has_balcony": 1, "balcony_count": 2},
            {"biz": "rent", "listing_id": "R_CMP_1", "has_balcony": 1, "has_study": 1},
            {"biz": "rent", "listing_id": "R_CMP_2", "has_balcony": 0},
        ],
        photo_vision_rows=[
            {
                "biz": "rent",
                "listing_id": "R_CMP_0",
                "toilet_type": "sitting",
                "has_bright_bathroom": 1,
                "has_wet_dry_separation": 1,
            },
            {
                "biz": "rent",
                "listing_id": "R_CMP_1",
                "toilet_type": "squat",
                "has_floor_to_ceiling_window": 1,
                "has_washing_machine": 1,
            },
        ],
    )

    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=[f"R_CMP_{i}" for i in range(4)],
    )
    build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=None,
        vision_db_path=str(vision_db),
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )

    return create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            rate_limit_enabled=False,
        )
    )


def test_phase3_static_assets_present_and_redline_clean():
    compare_js = (STATIC_DIR / "js" / "compare_ui.js").read_text(encoding="utf-8")
    state_js = (STATIC_DIR / "js" / "state.js").read_text(encoding="utf-8")
    list_js = (STATIC_DIR / "js" / "list_drawer.js").read_text(encoding="utf-8")
    detail_js = (STATIC_DIR / "js" / "detail_drawer.js").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")
    api_js = (STATIC_DIR / "js" / "api.js").read_text(encoding="utf-8")
    map_html = (STATIC_DIR / "map.html").read_text(encoding="utf-8")
    map_css = (STATIC_DIR / "css" / "map.css").read_text(encoding="utf-8")

    # State & compare module contracts
    assert "cmf_compare_v1" in state_js
    for fn in (
        "isCompared",
        "toggleCompareItem",
        "removeCompareItem",
        "clearCompareList",
        "setCompareItems",
        "removeWishlistItems",
        "clearWishlist",
    ):
        assert f"export function {fn}" in state_js

    assert "abortPrevious = true" in api_js
    assert 'id="compare-tray"' in map_html
    assert 'id="compare-modal"' in map_html

    for token in (
        "仅看差异项",
        "最低价",
        "性价比最优",
        "一键生成对比清单短链",
        "1. 价格与性价比",
        "2. 户型与空间",
        "3. 交通与楼盘",
        "4. AI 实勘视觉拆解",
    ):
        assert token in compare_js

    assert "card-compare-btn" in list_js
    assert "顾问主推" in list_js
    assert "退出定制视图" in list_js

    for token in (
        "detail-compare-btn",
        "全部",
        "租房",
        "二手",
        "生成看房清单发给顾问",
        "一键复制微信看房清单",
        "加入对比",
    ):
        assert token in detail_js

    for token in (
        "subway_line_id",
        "subway_station_id",
        "max_subway_distance_m",
        "district_id",
        "biz_circle",
        "community_key",
    ):
        assert token in app_js

    assert ".compare-tray" in map_css and ".compare-modal" in map_css

    forbidden = (
        "外网呈现",
        "外网已呈现",
        "外网未呈现",
        "点点通",
        "聚焦盘",
        "HQI",
        "房屋等级",
        "跟进记录",
        "UCID",
        "ak=",
    )
    for p in (
        STATIC_DIR / "map.html",
        STATIC_DIR / "css" / "map.css",
        *(STATIC_DIR / "js").glob("*.js"),
    ):
        content = p.read_text(encoding="utf-8")
        for bad in forbidden:
            assert bad not in content, f"Forbidden token {bad!r} found in {p}"


def test_phase3_compare_details_and_custom_collection_restore_contracts(tmp_path: Path):
    app = _build_phase3_app(tmp_path)
    client = TestClient(app)

    listings_resp = client.post(
        "/api/map/listings",
        json={"biz_type": "rental", "sort": "price_asc", "page": 1, "page_size": 10},
    )
    assert listings_resp.status_code == 200
    items = listings_resp.json()["data"]["items"]
    assert len(items) == 4
    codes = [it["public_code"] for it in items]

    # Side-by-side comparison fetches full details for 3 listings
    details = []
    for code in codes[:3]:
        dr = client.get(f"/api/map/listings/{code}")
        assert dr.status_code == 200
        d = dr.json()["data"]
        assert scan_sensitive_leaks(d) == []
        assert "vision" in d and "price_benchmark" in d and "community_profile" in d
        details.append(d)

    assert details[0]["vision"]["toilet_type"] == "sitting"
    assert details[0]["vision"]["balcony_count"] == 2
    assert details[1]["vision"]["has_study"] == 1

    # Full custom collection config (district + subway + filters + pinned_codes):
    # Public 8030 rejects agent_custom (422), allows client_wishlist (201), and still
    # serves/restores agent_custom records written into share_collections.sqlite3 by 8020.
    cfg_payload = {
        "district_id": "510104",
        "subway_line_id": "L2",
        "subway_station_id": "L2:S1",
        "max_subway_distance_m": 1000,
        "filters": {
            "bedrooms": [2],
            "has_balcony": True,
            "exclude_floor_bands": ["顶层"],
        },
        "center": {"lat": 30.6437, "lng": 104.1144},
        "zoom": 15,
    }
    rejected = client.post(
        "/api/map/collections",
        json={
            "kind": "agent_custom",
            "title": "王女士 · 锦江地铁两居主推",
            "default_biz": "rental",
            "config": cfg_payload,
            "pinned_codes": codes[:2],
        },
    )
    assert rejected.status_code == 422

    wl_created = client.post(
        "/api/map/collections",
        json={
            "kind": "client_wishlist",
            "title": "我的锦江地铁两居心愿单",
            "default_biz": "rental",
            "config": cfg_payload,
            "pinned_codes": codes[:2],
        },
    )
    assert wl_created.status_code == 201
    wl_short_id = wl_created.json()["data"]["short_id"]
    wl_fetched = client.get(f"/api/map/collections/{wl_short_id}")
    assert wl_fetched.status_code == 200
    wl_data = wl_fetched.json()["data"]
    assert wl_data["kind"] == "client_wishlist"
    assert wl_data["config"]["district_id"] == "510104"
    assert wl_data["config"]["subway_line_id"] == "L2"
    assert len(wl_data["pinned_listings"]) == 2
    assert scan_sensitive_leaks(wl_data) == []

    # Simulate 8020-created agent_custom in share_collections.sqlite3 and verify 8030 restores it cleanly
    share_store = ShareRuntimeStore(str(tmp_path / "share_collections.sqlite3"))
    custom_rec = share_store.create_share_collection(
        kind="agent_custom",
        title="王女士 · 锦江地铁两居主推",
        subtitle="为您精选3套带阳台/书房好房",
        default_biz="rental",
        config=cfg_payload,
        pinned_codes=codes[:2],
        expires_at=None,
    )
    fetched = client.get(f"/api/map/collections/{custom_rec.short_id}")
    assert fetched.status_code == 200
    cdata = fetched.json()["data"]
    assert cdata["kind"] == "agent_custom"
    assert cdata["config"]["district_id"] == "510104"
    assert cdata["config"]["subway_line_id"] == "L2"
    assert cdata["config"]["subway_station_id"] == "L2:S1"
    assert cdata["config"]["filters"]["has_balcony"] is True
    assert len(cdata["pinned_listings"]) == 2
    assert scan_sensitive_leaks(cdata) == []
