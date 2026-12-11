"""Phase 2 tests: toilet_type, exclude_floor_bands, community_profile, static routes, and rate-limit bypass."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.domain.models import GeoCommunity, GeoDistrict, GeoSubwayLine, GeoSubwayStation
from app.domain.sanitize import scan_sensitive_leaks
from app.etl.build_public_map_index import build_public_map_index
from app.etl.sync_community_geo import recompute_all_subway_edges
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.settings import Settings
from app.main import STATIC_DIR, create_app
from tests.fixtures_helper import (
    create_synthetic_publication_manifest,
    create_synthetic_rental_db,
    create_synthetic_vision_db,
)


def _build_phase2_app(tmp_path: Path, *, rate_limit_enabled: bool = False):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"
    vision_db = tmp_path / "vision.sqlite3"

    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts([GeoDistrict("510104", "锦江区", 30.65, 104.10)])
    gm.upsert_subway_lines([GeoSubwayLine("L2", "2号线", 2)])
    gm.upsert_subway_stations([GeoSubwayStation("L2:S1", "L2", "牛市口站", 30.6437, 104.1144, 1)])
    gm.upsert_communities(
        [GeoCommunity("C100", "C100", "测试雅居", None, "510104", "锦江区", "牛市口", 30.644, 104.113, "test")]
    )
    recompute_all_subway_edges(gm)

    create_synthetic_rental_db(
        rental_db,
        [
            {
                "listing_id": "R_SIT",
                "community": "测试雅居",
                "payload": {
                    "list": {
                        "resblock_id": "C100",
                        "community": "测试雅居",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": 2800.0,
                        "area_sqm": 72.0,
                        "bedroom_amount": 2,
                        "floor_desc": "中楼层",
                    },
                    "detail": {
                        "house_info": {
                            "property_info": {
                                "building_year": 2020,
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
            },
            {
                "listing_id": "R_BOTH_TOP",
                "community": "测试雅居",
                "payload": {
                    "list": {
                        "resblock_id": "C100",
                        "community": "测试雅居",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": 2600.0,
                        "area_sqm": 70.0,
                        "bedroom_amount": 2,
                        "floor_desc": "顶层",
                    }
                },
            },
            {
                "listing_id": "R_SQUAT_BASEMENT",
                "community": "测试雅居",
                "payload": {
                    "list": {
                        "resblock_id": "C100",
                        "community": "测试雅居",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": 900.0,
                        "area_sqm": 35.0,
                        "bedroom_amount": 1,
                        "floor_desc": "地下室",
                    }
                },
            },
            {
                "listing_id": "R_FIRST_NOFLOOR_NULL",
                "community": "测试雅居",
                "payload": {
                    "list": {
                        "resblock_id": "C100",
                        "community": "测试雅居",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": 2400.0,
                        "area_sqm": 65.0,
                        "bedroom_amount": 2,
                        "floor_desc": "一层",
                    }
                },
            },
            {
                "listing_id": "R_UNKNOWN_FLOOR",
                "community": "测试雅居",
                "payload": {
                    "list": {
                        "resblock_id": "C100",
                        "community": "测试雅居",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": 3100.0,
                        "area_sqm": 78.0,
                        "bedroom_amount": 2,
                    }
                },
            },
        ],
    )

    create_synthetic_vision_db(
        vision_db,
        vision_rows=[
            {"biz": "rent", "listing_id": "R_SIT", "has_balcony": 1},
            {"biz": "rent", "listing_id": "R_BOTH_TOP", "has_balcony": 1},
        ],
        photo_vision_rows=[
            {"biz": "rent", "listing_id": "R_SIT", "toilet_type": "sitting"},
            {"biz": "rent", "listing_id": "R_BOTH_TOP", "toilet_type": "both"},
            {"biz": "rent", "listing_id": "R_SQUAT_BASEMENT", "toilet_type": "squat"},
        ],
    )

    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=[
            "R_SIT",
            "R_BOTH_TOP",
            "R_SQUAT_BASEMENT",
            "R_FIRST_NOFLOOR_NULL",
            "R_UNKNOWN_FLOOR",
        ],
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
            rate_limit_enabled=rate_limit_enabled,
            rate_limit_bubbles_per_min=1,
            rate_limit_listings_per_min=1,
            rate_limit_detail_per_min=1,
        )
    )


def test_toilet_type_exclude_floors_and_community_profile(tmp_path: Path):
    app = _build_phase2_app(tmp_path, rate_limit_enabled=False)
    client = TestClient(app)

    # Init dictionaries include toilet_type and exclude_floor_bands
    init_data = client.get("/api/map/init").json()["data"]
    rental_dict = init_data["filters"]["rental"]
    sale_dict = init_data["filters"]["sale"]
    assert any(opt["key"] == "sitting" for opt in rental_dict["toilet_type"])
    assert {opt["key"] for opt in rental_dict["exclude_floor_bands"]} == {"一层", "顶层", "地下室"}
    assert {opt["key"] for opt in sale_dict["exclude_floor_bands"]} == {"一层", "顶层", "地下室"}

    # toilet_type='sitting' matches both 'sitting' and 'both'
    res_sit = client.post(
        "/api/map/listings",
        json={"biz_type": "rental", "filters": {"toilet_type": "sitting"}},
    ).json()["data"]
    assert res_sit["total"] == 2
    assert "community_profile" not in res_sit

    # toilet_type='squat' matches 'squat' and 'both'
    res_squat = client.post(
        "/api/map/listings",
        json={"biz_type": "rental", "filters": {"toilet_type": "squat"}},
    ).json()["data"]
    assert res_squat["total"] == 2

    # exclude_floor_bands keeps 中楼层 + NULL floor_band while dropping 一层/顶层/地下室
    res_ex = client.post(
        "/api/map/listings",
        json={
            "biz_type": "rental",
            "filters": {"exclude_floor_bands": ["一层", "顶层", "地下室"]},
        },
    ).json()["data"]
    assert res_ex["total"] == 2
    assert all(it["floor_band"] not in {"一层", "顶层", "地下室"} for it in res_ex["items"])

    # Bubbles endpoint respects exclude_floor_bands and toilet_type
    b_ex = client.post(
        "/api/map/bubbles",
        json={
            "biz_type": "rental",
            "zoom": 12,
            "filters": {"toilet_type": "sitting", "exclude_floor_bands": ["顶层"]},
        },
    ).json()["data"]
    assert b_ex["total_count"] == 1

    # Passing community_key attaches community_profile without leaks
    res_comm = client.post(
        "/api/map/listings",
        json={"biz_type": "rental", "community_key": "C100"},
    ).json()["data"]
    assert res_comm["total"] == 5
    prof = res_comm["community_profile"]
    assert prof is not None
    assert prof["community_key"] == "C100"
    assert prof["community_name"] == "测试雅居"
    assert prof["build_year"] == 2020
    assert prof["build_type"] == "板楼"
    assert prof["tenement_fee"] == "2.6"
    assert prof["lift_house_ratio"] == "2梯4户"
    assert prof["rental_count"] == 5
    assert len(prof["nearest_subways"]) == 1
    assert scan_sensitive_leaks(res_comm) == []

    # Unknown community_key yields community_profile=None cleanly
    res_unknown = client.post(
        "/api/map/listings",
        json={"biz_type": "rental", "community_key": "UNKNOWN_COMM"},
    ).json()["data"]
    assert res_unknown["total"] == 0
    assert res_unknown["community_profile"] is None


def test_frontend_pages_static_headers_and_rate_limit_bypass(tmp_path: Path):
    app = _build_phase2_app(tmp_path, rate_limit_enabled=True)
    client = TestClient(app)

    for _ in range(5):
        for route in ("/", "/map", "/s/ABCD2345"):
            r = client.get(route)
            assert r.status_code == 200
            assert "no-cache" in r.headers.get("cache-control", "")
            assert 'name="referrer" content="no-referrer"' in r.text

        for asset in (
            "/static/css/map.css",
            "/static/js/app.js",
            "/static/vendor/leaflet/leaflet.js",
            "/static/vendor/leaflet/leaflet.css",
        ):
            r = client.get(asset)
            assert r.status_code == 200
            assert "no-cache" in r.headers.get("cache-control", "")

    # API routes remain strictly rate-limited
    assert client.post("/api/map/bubbles", json={"biz_type": "rental", "zoom": 12}).status_code == 200
    assert client.post("/api/map/bubbles", json={"biz_type": "rental", "zoom": 12}).status_code == 429


def test_static_frontend_contains_zero_internal_noise_or_ak():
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
    files = [
        STATIC_DIR / "map.html",
        STATIC_DIR / "css" / "map.css",
        *(STATIC_DIR / "js").glob("*.js"),
    ]
    for p in files:
        text = p.read_text(encoding="utf-8")
        for word in forbidden:
            assert word not in text, f"Forbidden token {word!r} found in {p}"
