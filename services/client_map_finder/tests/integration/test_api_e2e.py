"""End-to-end integration tests for ETL + all 7 FastAPI endpoints."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.etl.build_public_map_index import build_public_map_index
from app.etl.seed_geo_static import seed_geo_static
from app.etl.sync_community_geo import sync_community_geo
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.internal_code_store import InternalCodeMapStore
from app.infrastructure.settings import Settings
from app.infrastructure.share_store import ShareRuntimeStore
from app.main import create_app
from tests.fixtures_helper import (
    create_synthetic_publication_manifest,
    create_synthetic_rental_db,
    create_synthetic_sale_db,
    create_synthetic_vision_db,
)


def _write_synthetic_capture(path: Path) -> None:
    payload = {
        "all_xhr_records": [
            {
                "path": "/map/initdata",
                "response_json": {
                    "data": {
                        "cityId": "510100",
                        "cityName": "成都市",
                        "subway": {
                            "options": [
                                {
                                    "id": "110460717",
                                    "name": "1号线",
                                    "options": [
                                        {
                                            "id": "10001",
                                            "name": "天府广场站",
                                            "pointLat": 30.663429,
                                            "pointLng": 104.072422,
                                        }
                                    ],
                                }
                            ]
                        },
                        "filters": {
                            "region": {
                                "options": [
                                    {
                                        "id": "510104",
                                        "name": "锦江区",
                                        "pointLat": 30.6317,
                                        "pointLng": 104.1118,
                                        "border": "104.07,30.60;104.15,30.60;104.15,30.68;104.07,30.68",
                                        "options": [
                                            {
                                                "id": "1100001",
                                                "name": "盐市口",
                                                "pointLat": 30.660,
                                                "pointLng": 104.078,
                                                "border": "104.07,30.65;104.09,30.65;104.09,30.67;104.07,30.67",
                                            }
                                        ],
                                    }
                                ]
                            }
                        },
                    }
                },
            },
            {
                "path": "/map/bubblelist",
                "response_json": {
                    "data": {
                        "bubbleList": [
                            {
                                "id": "1611000000001",
                                "name": "锦江一号",
                                "latitude": "30.6625",
                                "longitude": "104.0750",
                            }
                        ]
                    }
                },
            },
        ]
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_full_etl_and_api_contract(tmp_path: Path):
    capture_json = tmp_path / "capture.json"
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"
    sale_db = tmp_path / "sale.sqlite3"
    vision_db = tmp_path / "vision.sqlite3"

    _write_synthetic_capture(capture_json)
    create_synthetic_rental_db(
        rental_db,
        [
            {
                "listing_id": "RENT_A",
                "del_type": 2,
                "community": "锦江一号",
                "payload": {
                    "list": {
                        "resblock_id": "1611000000001",
                        "community": "锦江一号",
                        "biz_circle": "盐市口",
                        "monthly_rent_yuan": 2800.0,
                        "area_sqm": 78.0,
                        "bedroom_amount": 2,
                        "hall_amount": 1,
                        "bathroom_amount": 1,
                        "layout": "2室1厅1卫",
                        "orientation": "南",
                        "floor_desc": "中楼层",
                        "total_floors": 20,
                        "fitment_status_desc": "精装",
                        "rent_mode_label": "整租",
                        "title_image_url": "/110000-inspection/a.jpg",
                        "floor_plan_image_url": "/hdic-frame/a_plan.jpg",
                    },
                    "detail": {
                        "house_info": {
                            "property_info": {
                                "building_year": 2019,
                                "building_type": "板楼",
                                "tenement_fee": "3.0",
                                "elevator": "有",
                            }
                        },
                        "prospect": {
                            "floor_plan_url": "/hdic-frame/a_plan.jpg",
                            "photos": [{"url": "/110000-inspection/a1.jpg", "room_name": "客厅"}],
                        },
                    },
                },
            },
            {
                "listing_id": "RENT_B",
                "del_type": 2,
                "community": "锦江一号",
                "payload": {
                    "list": {
                        "resblock_id": "1611000000001",
                        "community": "锦江一号",
                        "biz_circle": "盐市口",
                        "monthly_rent_yuan": 3600.0,
                        "area_sqm": 82.0,
                        "bedroom_amount": 2,
                        "hall_amount": 1,
                        "bathroom_amount": 1,
                        "orientation": "东南",
                        "floor_desc": "高楼层",
                        "total_floors": 20,
                        "fitment_status_desc": "精装",
                        "rent_mode_label": "整租",
                    }
                },
            },
        ],
    )
    create_synthetic_sale_db(
        sale_db,
        [
            {
                "listing_id": "SALE_A",
                "community": "锦江一号",
                "payload": {
                    "list": {
                        "community_id": "1611000000001",
                        "community": "锦江一号",
                        "biz_circle": "盐市口",
                        "total_price_yuan": 2100000.0,
                        "area_sqm": 95.0,
                        "layout": "3-2-1-2",
                        "orientation": "南北",
                        "floor_desc": "高/20",
                    }
                },
            }
        ],
    )
    create_synthetic_vision_db(
        vision_db,
        [
            {"biz": "rent", "listing_id": "RENT_A", "has_balcony": 1, "has_study": 1, "is_photo_not_plan": 0},
            {"biz": "sale", "listing_id": "SALE_A", "has_terrace": 1, "is_photo_not_plan": 0},
        ],
    )

    gm = GeoMasterStore(str(geo_db))
    s_rep = seed_geo_static(gm, capture_json_paths=[str(capture_json)])
    assert s_rep.districts_seeded == 1
    assert s_rep.subway_lines_seeded == 1

    c_rep = sync_community_geo(gm, capture_json_paths=[str(capture_json)])
    assert c_rep.communities_with_coords == 1
    assert c_rep.subway_edges_written == 1

    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=["RENT_A", "RENT_B"],
        sale_ids=["SALE_A"],
    )
    b_rep = build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=str(sale_db),
        vision_db_path=str(vision_db),
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )
    assert b_rep.rental_count == 2
    assert b_rep.sale_count == 1
    assert b_rep.geo_coverage_pct == 100.0

    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            rate_limit_enabled=False,
        )
    )
    client = TestClient(app)

    # 1. Health
    h = client.get("/api/v1/health").json()["data"]
    assert h["status"] == "ok"
    assert h["public_index"]["rental_count"] == 2
    assert h["public_index"]["sale_count"] == 1

    # 2. Init
    init_data = client.get("/api/map/init").json()["data"]
    assert len(init_data["districts"]) == 1
    assert len(init_data["subway_lines"]) == 1
    assert "rental" in init_data["filters"] and "sale" in init_data["filters"]

    # 3. Bubbles Z12 / Z14 / Z16
    b12 = client.post("/api/map/bubbles", json={"biz_type": "rental", "zoom": 12}).json()["data"]
    assert b12["level"] == "district" and b12["total_count"] == 2
    b14 = client.post("/api/map/bubbles", json={"biz_type": "rental", "zoom": 14}).json()["data"]
    assert b14["level"] == "bizcircle" and b14["bubbles"][0]["name"] == "盐市口"
    b16 = client.post(
        "/api/map/bubbles",
        json={
            "biz_type": "rental",
            "zoom": 16,
            "bounds": {"min_lat": 30.65, "max_lat": 30.68, "min_lng": 104.06, "max_lng": 104.09},
        },
    ).json()["data"]
    assert b16["level"] == "community" and b16["bubbles"][0]["name"] == "锦江一号"

    # 4. Listings with vision filter & value_asc sort & pagination bounds
    l_resp = client.post(
        "/api/map/listings",
        json={
            "biz_type": "rental",
            "subway_line_id": "110460717",
            "filters": {"has_balcony": True, "has_study": True},
            "sort": "value_asc",
            "page": 1,
            "page_size": 10,
        },
    ).json()["data"]
    assert l_resp["total"] == 1
    code_a = l_resp["items"][0]["public_code"]
    assert l_resp["items"][0]["price_num"] == 2800.0
    assert l_resp["items"][0]["price_vs_community_pct"] < 0  # cheaper than 2BR median 3200

    # Depth / page_size cap validation
    assert client.post("/api/map/listings", json={"biz_type": "rental", "page_size": 31}).status_code == 422
    assert client.post("/api/map/listings", json={"biz_type": "rental", "page": 51}).status_code == 422

    # 5. Detail endpoint
    det = client.get(f"/api/map/listings/{code_a}").json()["data"]
    assert det["community_profile"]["build_year"] == 2019
    assert len(det["nearest_subways"]) == 1
    assert det["price_benchmark"]["p50"] == 3200.0
    assert len(det["comparable_listings"]) == 1
    assert client.get("/api/map/listings/CD-R-INVALID1").status_code == 404

    # 6. Suggest (CJK substring via FTS5)
    sug = client.get("/api/map/suggest", params={"q": "一号"}).json()["data"]
    assert sug["source"] == "local_fts"
    assert any(it["title"] == "锦江一号" for it in sug["items"])

    # 7. Collections create / validate / get (3-DB isolated, public endpoint enforces client_wishlist + config allowlist)
    bad_col = client.post(
        "/api/map/collections",
        json={"kind": "client_wishlist", "pinned_codes": ["CD-R-22222222"]},
    )
    assert bad_col.status_code == 400

    too_many = client.post(
        "/api/map/collections",
        json={"kind": "client_wishlist", "pinned_codes": [code_a] * 51},
    )
    assert too_many.status_code == 422

    # P1-4: Public 8030 rejects kind="agent_custom" with 422
    rejected_kind = client.post(
        "/api/map/collections",
        json={
            "kind": "agent_custom",
            "title": "越权类型",
            "default_biz": "rental",
            "config": {"zoom": 16},
            "pinned_codes": [code_a],
        },
    )
    assert rejected_kind.status_code == 422

    # P1-3: Unknown/sensitive config keys are rejected with 422 by CollectionConfigSchema
    rejected_cfg = client.post(
        "/api/map/collections",
        json={
            "kind": "client_wishlist",
            "title": "含非法字段",
            "default_biz": "rental",
            "config": {"zoom": 16, "cookie": "should_be_rejected"},
            "pinned_codes": [code_a],
        },
    )
    assert rejected_cfg.status_code == 422

    col_res = client.post(
        "/api/map/collections",
        json={
            "kind": "client_wishlist",
            "title": "精选两居",
            "default_biz": "rental",
            "config": {"zoom": 16},
            "pinned_codes": [code_a],
        },
    )
    assert col_res.status_code == 201
    col_data = col_res.json()["data"]
    assert col_data["kind"] == "client_wishlist"
    assert col_data["expires_at"] is not None
    assert col_data["config"] == {"zoom": 16}
    short_id = col_data["short_id"]

    fetched = client.get(f"/api/map/collections/{short_id}").json()["data"]
    assert fetched["view_count"] == 1
    assert len(fetched["pinned_listings"]) == 1
    assert fetched["pinned_listings"][0]["public_code"] == code_a

    # Verify 3-DB isolation: geo_master has no internal/share tables, and both sibling DBs survive rebuild
    with sqlite3.connect(f"file:{geo_db.resolve()}?mode=ro", uri=True) as gm_conn:
        gm_tables = {
            r[0]
            for r in gm_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    assert "public_code_map" not in gm_tables
    assert "share_collections" not in gm_tables
    assert "poi_geo_cache" not in gm_tables

    icm_store = InternalCodeMapStore(str(tmp_path / "internal_code_map.sqlite3"))
    sh_store = ShareRuntimeStore(str(tmp_path / "share_collections.sqlite3"))
    assert icm_store.count() == 3
    assert sh_store.stats()["share_collections"] == 1

    build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=str(sale_db),
        vision_db_path=str(vision_db),
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )
    fetched2 = client.get(f"/api/map/collections/{short_id}").json()["data"]
    assert fetched2["view_count"] == 2
    assert fetched2["pinned_listings"][0]["public_code"] == code_a
