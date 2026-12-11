"""Additional unit tests for ETL CLI entrypoints, filters, sorting, and rate-limit buckets."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.domain.models import GeoCommunity, GeoDistrict
from app.etl.build_public_map_index import main as build_main
from app.etl.seed_geo_static import main as seed_main
from app.etl.sync_community_geo import main as sync_main
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.public_index_store import write_public_map_index_atomic
from app.infrastructure.settings import Settings
from app.main import create_app
from tests.fixtures_helper import (
    create_synthetic_publication_manifest,
    create_synthetic_rental_db,
    create_synthetic_vision_db,
)


def test_etl_cli_entrypoints_and_filters_sorting(tmp_path: Path):
    init_json = tmp_path / "initdata.json"
    init_json.write_text(
        json.dumps(
            {
                "data": {
                    "cityId": "510100",
                    "cityName": "成都市",
                    "subway": {
                        "options": [
                            {
                                "id": "L1",
                                "name": "1号线",
                                "options": [
                                    {
                                        "id": "S1",
                                        "name": "测试站",
                                        "pointLat": 30.65,
                                        "pointLng": 104.08,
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
                                    "pointLat": 30.64,
                                    "pointLng": 104.10,
                                    "border": "104.05,30.60;104.15,30.60;104.15,30.70;104.05,30.70",
                                    "options": [],
                                }
                            ]
                        }
                    },
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    bubble_json = tmp_path / "bubble.json"
    bubble_json.write_text(
        json.dumps(
            {
                "data": {
                    "list": {
                        "160001": {
                            "id": "160001",
                            "name": "南光小区",
                            "latitude": "30.651",
                            "longitude": "104.081",
                        }
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    geo_db = tmp_path / "geo.sqlite3"
    idx_db = tmp_path / "idx.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"
    vision_db = tmp_path / "vision.sqlite3"
    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=["T1", "T2"],
    )

    create_synthetic_rental_db(
        rental_db,
        [
            {
                "listing_id": "T1",
                "del_type": 5,
                "community": "南光小区",
                "payload": {
                    "list": {
                        "resblock_id": "160001",
                        "community": "南光小区",
                        "biz_circle": "春熙路",
                        "monthly_rent_yuan": 4500.0,
                        "area_sqm": 125.0,
                        "bedroom_amount": 4,
                        "floor_plan_image_url": "/hdic-frame/standard_01.jpeg",
                        "create_time": "2026-12-03T10:00:00Z",
                    }
                },
            },
            {
                "listing_id": "T2",
                "del_type": 2,
                "community": "南光小区",
                "payload": {
                    "list": {
                        "resblock_id": "160001",
                        "community": "南光小区",
                        "biz_circle": "春熙路",
                        "monthly_rent_yuan": 2200.0,
                        "area_sqm": 55.0,
                        "bedroom_amount": 1,
                        "floor_plan_image_url": "/hdic-frame/valid_fp.jpg",
                        "create_time": "2026-12-04T10:00:00Z",
                    }
                },
            },
        ],
    )
    create_synthetic_vision_db(
        vision_db,
        [
            {"biz": "rent", "listing_id": "T1", "is_photo_not_plan": 0, "has_terrace": 1},
            {"biz": "rent", "listing_id": "T2", "is_photo_not_plan": 1, "has_balcony": 1},
        ],
    )

    assert seed_main(["--db-path", str(geo_db), "--from-initdata-json", str(init_json)]) == 0
    assert (
        sync_main(
            [
                "--db-path",
                str(geo_db),
                "--from-capture-json",
                str(bubble_json),
                "--from-archive-db",
                str(rental_db),
                "--dry-run",
            ]
        )
        == 0
    )
    assert (
        build_main(
            [
                "--geo-master-db",
                str(geo_db),
                "--internal-code-map-db",
                str(tmp_path / "internal_code_map.sqlite3"),
                "--share-db",
                str(tmp_path / "share_collections.sqlite3"),
                "--rental-db",
                str(rental_db),
                "--vision-db",
                str(vision_db),
                "--publication-file",
                str(pub_file),
                "--output-db",
                str(idx_db),
            ]
        )
        == 0
    )

    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            rate_limit_enabled=False,
        )
    )
    client = TestClient(app)

    # Sort modes and bedroom >= 4 + trusteeship + exclude_fake_plan
    r_pdesc = client.post(
        "/api/map/listings",
        json={"biz_type": "rental", "sort": "price_desc", "filters": {"bedrooms": [4]}},
    ).json()["data"]
    assert r_pdesc["total"] == 1
    assert r_pdesc["items"][0]["is_trusteeship"] is True
    # Placeholder /hdic-frame/standard_01.jpeg must be hidden (None)
    assert r_pdesc["items"][0]["floor_plan_url"] is None

    r_no_fake = client.post(
        "/api/map/listings",
        json={"biz_type": "rental", "filters": {"exclude_fake_plan": True}},
    ).json()["data"]
    assert r_no_fake["total"] == 1
    assert r_no_fake["items"][0]["bedrooms"] == 4

    r_latest = client.post(
        "/api/map/listings", json={"biz_type": "rental", "sort": "latest"}
    ).json()["data"]
    assert r_latest["items"][0]["bedrooms"] == 1


def test_rate_limiter_buckets_detail_and_collections_post(tmp_path: Path):
    geo_db = tmp_path / "geo.sqlite3"
    idx_db = tmp_path / "idx.sqlite3"
    GeoMasterStore(str(geo_db)).ensure_schema()
    write_public_map_index_atomic(
        idx_db, listings=[], community_rows=[], price_stats=[], fts_rows=[], meta={}
    )
    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            rate_limit_enabled=True,
            rate_limit_detail_per_min=2,
            rate_limit_collections_post_per_min=2,
        )
    )
    client = TestClient(app)

    assert client.get("/api/map/listings/CD-R-22222222").status_code == 404
    assert client.get("/api/map/listings/CD-R-22222222").status_code == 404
    assert client.get("/api/map/listings/CD-R-22222222").status_code == 429

    assert client.post("/api/map/collections", json={"kind": "client_wishlist", "pinned_codes": []}).status_code == 201
    assert client.post("/api/map/collections", json={"kind": "client_wishlist", "pinned_codes": []}).status_code == 201
    assert client.post("/api/map/collections", json={"kind": "client_wishlist", "pinned_codes": []}).status_code == 429
