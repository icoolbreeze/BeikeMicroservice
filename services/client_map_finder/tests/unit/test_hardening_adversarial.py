"""Adversarial & boundary regression tests for client_map_finder P1/P2 hardening."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.domain.models import (
    GeoCommunity,
    GeoDistrict,
    GeoSubwayLine,
    GeoSubwayStation,
    LatLng,
    MapBounds,
    PublicListingRecord,
)
from app.domain.sanitize import (
    SanitizationGateError,
    normalize_cdn_base_url,
    scan_sensitive_leaks,
)
from app.etl.build_public_map_index import (
    IndexPublishAbortedError,
    IndexSourceError,
    build_public_map_index,
    main as build_main,
)
from app.etl.sync_community_geo import recompute_all_subway_edges
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.internal_code_store import InternalCodeMapStore
from app.infrastructure.migrations import migrate_legacy_geo_master
from app.infrastructure.public_index_store import (
    IndexBuildLockedError,
    PublicIndexStore,
    write_public_map_index_atomic,
)
from app.infrastructure.settings import Settings
from app.infrastructure.share_store import ShareRuntimeStore
from app.main import STATIC_DIR, create_app
from tests.fixtures_helper import (
    create_synthetic_publication_manifest,
    create_synthetic_rental_db,
    create_synthetic_sale_db,
)


def _seed_basic_geo(geo_db: Path) -> GeoMasterStore:
    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts(
        [
            GeoDistrict("510104", "锦江区", 30.6318, 104.1118),
            GeoDistrict("510107", "武侯区", 30.6300, 104.0400),
        ]
    )
    gm.upsert_subway_lines([GeoSubwayLine("L2", "2号线", 2)])
    gm.upsert_subway_stations(
        [GeoSubwayStation("L2:S1", "L2", "牛市口", 30.6437, 104.1144, 1)]
    )
    gm.upsert_communities(
        [
            GeoCommunity(
                "C_BASE",
                "C_BASE",
                "基准小区",
                None,
                "510104",
                "锦江区",
                "牛市口",
                30.6440,
                104.1140,
                "test",
            )
        ]
    )
    recompute_all_subway_edges(gm)
    return gm


def _make_rental_rows(count: int, *, community_key: str = "C_BASE", price: float = 2800.0) -> list[dict]:
    return [
        {
            "listing_id": f"RENT_BATCH_{i:03d}",
            "district_id": "510104",
            "community": "基准小区",
            "payload": {
                "list": {
                    "resblock_id": community_key,
                    "community": "基准小区",
                    "biz_circle": "牛市口",
                    "monthly_rent_yuan": price + i * 50.0,
                    "area_sqm": 75.0,
                    "bedroom_amount": 2,
                    "floor_desc": "中楼层",
                }
            },
        }
        for i in range(count)
    ]


# ---------------------------------------------------------------------------
# P1-2: ETL source/drop-ratio guards & honest /api/v1/health
# ---------------------------------------------------------------------------


def test_p1_2_etl_missing_corrupt_drop_guards_preserve_existing_index(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_20_db = tmp_path / "rental_20.sqlite3"
    rental_2_db = tmp_path / "rental_2.sqlite3"
    rental_0_db = tmp_path / "rental_0.sqlite3"
    bad_schema_db = tmp_path / "bad_schema.sqlite3"

    gm = _seed_basic_geo(geo_db)
    create_synthetic_rental_db(rental_20_db, _make_rental_rows(20))
    create_synthetic_rental_db(rental_2_db, _make_rental_rows(2))
    create_synthetic_rental_db(rental_0_db, [])
    with sqlite3.connect(bad_schema_db) as conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=[f"RENT_BATCH_{i:03d}" for i in range(20)],
    )

    t1 = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    rep_init = build_public_map_index(
        gm,
        rental_db_path=str(rental_20_db),
        sale_db_path=None,
        vision_db_path=None,
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
        now=t1,
    )
    assert rep_init.rental_count == 20
    original_bytes = idx_db.read_bytes()

    # 1. Missing required rental DB path -> IndexSourceError, existing index preserved
    with pytest.raises(IndexSourceError):
        build_public_map_index(
            gm,
            rental_db_path=str(tmp_path / "does_not_exist.sqlite3"),
            sale_db_path=None,
            vision_db_path=None,
            publication_file_path=pub_file,
            output_db_path=str(idx_db),
        )
    assert idx_db.read_bytes() == original_bytes

    # 2. Missing `listing_current` table -> IndexSourceError, existing index preserved
    with pytest.raises(IndexSourceError):
        build_public_map_index(
            gm,
            rental_db_path=str(bad_schema_db),
            sale_db_path=None,
            vision_db_path=None,
            publication_file_path=pub_file,
            output_db_path=str(idx_db),
        )
    assert idx_db.read_bytes() == original_bytes

    # 3. Explicitly configured missing non-required sale DB -> IndexSourceError
    with pytest.raises(IndexSourceError):
        build_public_map_index(
            gm,
            rental_db_path=str(rental_20_db),
            sale_db_path=str(tmp_path / "missing_sale.sqlite3"),
            vision_db_path=None,
            publication_file_path=pub_file,
            output_db_path=str(idx_db),
        )
    assert idx_db.read_bytes() == original_bytes

    # 4. Sharp drop 20 -> 2 (< 50% threshold) -> IndexPublishAbortedError, existing index preserved
    with pytest.raises(IndexPublishAbortedError):
        build_public_map_index(
            gm,
            rental_db_path=str(rental_2_db),
            sale_db_path=None,
            vision_db_path=None,
            publication_file_path=pub_file,
            output_db_path=str(idx_db),
        )
    assert idx_db.read_bytes() == original_bytes

    # 5. Drop to 0 -> IndexPublishAbortedError, existing index preserved
    with pytest.raises(IndexPublishAbortedError):
        build_public_map_index(
            gm,
            rental_db_path=str(rental_0_db),
            sale_db_path=None,
            vision_db_path=None,
            publication_file_path=pub_file,
            output_db_path=str(idx_db),
        )
    assert idx_db.read_bytes() == original_bytes

    # 6. Explicit allow_drop_override=True permits intentional shrink
    rep_override = build_public_map_index(
        gm,
        rental_db_path=str(rental_2_db),
        sale_db_path=None,
        vision_db_path=None,
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
        allow_drop_override=True,
    )
    assert rep_override.rental_count == 2


def test_p1_2_health_honest_degraded_states(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    gm = _seed_basic_geo(geo_db)

    now_dt = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    fresh_iso = (now_dt - timedelta(hours=1)).isoformat()
    stale_iso = (now_dt - timedelta(hours=25)).isoformat()

    sale_only_rec = PublicListingRecord(
        public_code="CD-S-AAAA2222",
        biz_type="sale",
        del_type=1,
        rent_mode=None,
        is_trusteeship=0,
        community_key="C_BASE",
        community_name="基准小区",
        district_id="510104",
        district_name="锦江区",
        biz_circle="牛市口",
        lat=30.644,
        lng=104.114,
        nearest_subway_line="2号线",
        nearest_subway_station="牛市口",
        nearest_subway_distance_m=100,
        price_num=210.0,
        unit_price=22000.0,
        area_sqm=95.0,
        bedrooms=3,
        halls=2,
        bathrooms=2,
        layout_text="3室2厅2卫",
        orientation="南",
        floor_band="中楼层",
        total_floors=20,
        fitment=None,
        has_elevator=1,
        build_year=2020,
        listed_at=fresh_iso,
        cover_thumb_url=None,
        cover_large_url=None,
        floor_plan_url=None,
    )

    # 1. Required business rental == 0 -> degraded with empty_required_business:rental
    write_public_map_index_atomic(
        idx_db,
        listings=[sale_only_rec],
        community_rows=[],
        price_stats=[],
        fts_rows=[],
        meta={"built_at": fresh_iso, "rental_count": "0", "sale_count": "1"},
    )
    app_empty = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            required_businesses=("rental",),
            max_index_age_seconds=86400,
            rate_limit_enabled=False,
        ),
        now=lambda: now_dt,
    )
    h1 = TestClient(app_empty).get("/api/v1/health").json()["data"]
    assert h1["status"] == "degraded"
    assert "empty_required_business:rental" in h1["degraded_reasons"]

    # 2. Stale index (> max_index_age_seconds) -> degraded with stale_index
    rental_rec = PublicListingRecord(
        **{
            **sale_only_rec.__dict__,
            "public_code": "CD-R-BBBB3333",
            "biz_type": "rental",
            "price_num": 2800.0,
        }
    )
    write_public_map_index_atomic(
        idx_db,
        listings=[rental_rec],
        community_rows=[],
        price_stats=[],
        fts_rows=[],
        meta={"built_at": stale_iso, "rental_count": "1", "sale_count": "0"},
    )
    app_stale = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            required_businesses=("rental",),
            max_index_age_seconds=86400,
            rate_limit_enabled=False,
        ),
        now=lambda: now_dt,
    )
    h2 = TestClient(app_stale).get("/api/v1/health").json()["data"]
    assert h2["status"] == "degraded"
    assert "stale_index" in h2["degraded_reasons"]

    # 3. Missing geo_master & public_index -> degraded with missing reasons
    app_missing = create_app(
        settings=Settings(
            geo_master_db_path=str(tmp_path / "missing_geo.sqlite3"),
            public_index_db_path=str(tmp_path / "missing_idx.sqlite3"),
            required_businesses=("rental",),
            rate_limit_enabled=False,
        ),
        now=lambda: now_dt,
    )
    h3 = TestClient(app_missing).get("/api/v1/health").json()["data"]
    assert h3["status"] == "degraded"
    assert "geo_master_missing" in h3["degraded_reasons"]
    assert "public_index_missing" in h3["degraded_reasons"]

    # 4. Fresh & non-empty required business -> status == "ok"
    write_public_map_index_atomic(
        idx_db,
        listings=[rental_rec],
        community_rows=[],
        price_stats=[],
        fts_rows=[],
        meta={"built_at": fresh_iso, "rental_count": "1", "sale_count": "0"},
    )
    h4 = TestClient(app_stale).get("/api/v1/health").json()["data"]
    assert h4["status"] == "ok"
    assert h4["degraded_reasons"] == []


# ---------------------------------------------------------------------------
# P1-3: Image allowlist, publish eligibility, blocking sanitization gate, share schema
# ---------------------------------------------------------------------------


def test_p1_3_image_host_allowlist_eligibility_and_dropped_reasons(tmp_path: Path):
    # Direct allowlist checks
    assert normalize_cdn_base_url("/110000-inspection/a.jpg") == "https://img.ljcdn.com/110000-inspection/a.jpg"
    assert normalize_cdn_base_url("http://img.ljcdn.com/hdic-frame/a.jpg") == "https://img.ljcdn.com/hdic-frame/a.jpg"
    assert normalize_cdn_base_url("//img.ljcdn.com/hdic-frame/a.jpg") == "https://img.ljcdn.com/hdic-frame/a.jpg"
    for bad_url in (
        "https://evil.example.com/a.jpg",
        "http://img.ljcdn.com.attacker.com/a.jpg",
        "//evil.example.com/a.jpg",
        "javascript:alert(1)",
        "data:image/png;base64,AAAA",
        "file:///etc/passwd",
        "https://user:pass@img.ljcdn.com/a.jpg",
        "https://img.ljcdn.com:8443/a.jpg",
        "evil.example/foo.jpg",
    ):
        assert normalize_cdn_base_url(bad_url) is None, f"Should reject {bad_url}"

    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"
    sale_db = tmp_path / "sale.sqlite3"
    gm = _seed_basic_geo(geo_db)

    create_synthetic_rental_db(
        rental_db,
        [
            {
                "listing_id": "R_DIRTY_OK",
                "community": "基准小区 13912345678",
                "payload": {
                    "list": {
                        "resblock_id": "C_BASE",
                        "community": "基准小区",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": 2900.0,
                        "area_sqm": 76.0,
                        "bedroom_amount": 2,
                        "orientation": "南 13800138000",
                        "title_image_url": "https://evil.cdn.example/bad_cover.jpg",
                        "floor_plan_image_url": "javascript:alert(1)",
                    },
                    "detail": {
                        "prospect": {
                            "floor_plan_url": "https://attacker.org/plan.jpg",
                            "photos": [
                                {"url": "https://evil.cdn.example/p1.jpg", "room_name": "客厅"},
                                {"url": "http://img.ljcdn.com/110000-inspection/good.jpg", "room_name": "主卧 13912345678"},
                            ],
                        }
                    },
                },
            },
            {
                "listing_id": "R_DROP_INVALID",
                "community": "基准小区",
                "payload": {
                    "list": {
                        "resblock_id": "C_BASE",
                        "monthly_rent_yuan": 2500.0,
                        "del_status_desc": "失效",
                    }
                },
            },
            {
                "listing_id": "R_DROP_RENTED",
                "community": "基准小区",
                "payload": {
                    "list": {
                        "resblock_id": "C_BASE",
                        "monthly_rent_yuan": 2500.0,
                        "status_desc": "已租",
                    }
                },
            },
            {
                "listing_id": "R_DROP_HIDDEN",
                "community": "基准小区",
                "payload": {
                    "list": {
                        "resblock_id": "C_BASE",
                        "monthly_rent_yuan": 2500.0,
                        "is_hidden": True,
                    }
                },
            },
        ],
    )
    create_synthetic_sale_db(
        sale_db,
        [
            {
                "listing_id": "S_VALID_BAD_IMG",
                "community": "基准小区",
                "payload": {
                    "list": {
                        "community_id": "C_BASE",
                        "community": "基准小区",
                        "biz_circle": "牛市口",
                        "total_price_yuan": 2000000.0,
                        "area_sqm": 90.0,
                        "surface_image_url": "https://untrusted.example/sale.jpg",
                        "floor_plan_image_url": "data:image/png;base64,AAA",
                    }
                },
            },
            {
                "listing_id": "S_DROP_SOLD",
                "community": "基准小区",
                "payload": {
                    "list": {
                        "community_id": "C_BASE",
                        "total_price_yuan": 2000000.0,
                        "del_status_desc": "已成交",
                    }
                },
            },
        ],
    )

    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=["R_DIRTY_OK", "R_DROP_INVALID", "R_DROP_RENTED", "R_DROP_HIDDEN"],
        sale_ids=["S_VALID_BAD_IMG", "S_DROP_SOLD"],
    )
    rep = build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=str(sale_db),
        vision_db_path=None,
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )
    assert rep.rental_count == 1
    assert rep.sale_count == 1
    assert rep.businesses["rental"]["active_source_count"] == 4
    assert rep.businesses["rental"]["published_count"] == 1
    assert rep.businesses["rental"]["dropped_reasons"]["ineligible_status"] == 3
    assert rep.businesses["rental"]["dropped_reasons"]["blocked_image_host_count"] >= 3
    assert rep.businesses["sale"]["active_source_count"] == 2
    assert rep.businesses["sale"]["published_count"] == 1
    assert rep.businesses["sale"]["dropped_reasons"]["ineligible_status"] == 1
    assert rep.businesses["sale"]["dropped_reasons"]["blocked_image_host_count"] >= 2
    assert rep.dropped_reasons["ineligible_status"] == 4

    with sqlite3.connect(str(idx_db)) as conn:
        conn.row_factory = sqlite3.Row
        rows = {r["biz_type"]: dict(r) for r in conn.execute("SELECT * FROM public_listings").fetchall()}

    r_row = rows["rental"]
    assert r_row["cover_thumb_url"] is None
    assert r_row["cover_large_url"] is None
    assert r_row["floor_plan_url"] is None
    photos = json.loads(r_row["photos_json"])
    assert len(photos) == 1
    assert photos[0]["thumb_url"] == "https://img.ljcdn.com/110000-inspection/good.jpg.450x.jpg"
    assert scan_sensitive_leaks(r_row, forbidden_literals=["13912345678", "13800138000"]) == []

    s_row = rows["sale"]
    assert s_row["cover_thumb_url"] is None
    assert s_row["floor_plan_url"] is None


def test_p1_3_sanitization_gate_blocks_publish_and_cleans_tmp(tmp_path: Path):
    idx_db = tmp_path / "public_map_index.sqlite3"
    clean_rec = PublicListingRecord(
        public_code="CD-R-AAAA2222",
        biz_type="rental",
        del_type=2,
        rent_mode="整租",
        is_trusteeship=0,
        community_key="C_BASE",
        community_name="基准小区",
        district_id="510104",
        district_name="锦江区",
        biz_circle="牛市口",
        lat=30.644,
        lng=104.114,
        nearest_subway_line="2号线",
        nearest_subway_station="牛市口",
        nearest_subway_distance_m=100,
        price_num=2800.0,
        unit_price=36.0,
        area_sqm=78.0,
        bedrooms=2,
        halls=1,
        bathrooms=1,
        layout_text="2室1厅1卫",
        orientation="南",
        floor_band="中楼层",
        total_floors=20,
        fitment="精装",
        has_elevator=1,
        build_year=2020,
        listed_at="2026-12-06T00:00:00Z",
        cover_thumb_url="https://img.ljcdn.com/110000-inspection/a.jpg.450x.jpg",
        cover_large_url="https://img.ljcdn.com/110000-inspection/a.jpg.750x.jpg",
        floor_plan_url=None,
    )
    write_public_map_index_atomic(
        idx_db,
        listings=[clean_rec],
        community_rows=[],
        price_stats=[],
        fts_rows=[],
        meta={"built_at": "2026-12-06T00:00:00+00:00"},
    )
    orig_bytes = idx_db.read_bytes()

    # 1. Mobile leak injection blocks publish & never leaks raw phone in error message
    secret_phone = "13987654321"
    dirty_phone = PublicListingRecord(**{**clean_rec.__dict__, "community_name": f"泄密小区 {secret_phone}"})
    with pytest.raises(SanitizationGateError) as exc_info:
        write_public_map_index_atomic(
            idx_db,
            listings=[dirty_phone],
            community_rows=[],
            price_stats=[],
            fts_rows=[],
            meta={"built_at": "2026-12-06T01:00:00+00:00"},
        )
    assert "mobile_leak=1" in str(exc_info.value)
    assert secret_phone not in str(exc_info.value)
    assert idx_db.read_bytes() == orig_bytes
    assert not list(tmp_path.glob("*.tmp*"))

    # 2. Disallowed image domain blocks publish
    dirty_img = PublicListingRecord(**{**clean_rec.__dict__, "cover_thumb_url": "https://evil.example/a.jpg"})
    with pytest.raises(SanitizationGateError) as exc_img:
        write_public_map_index_atomic(
            idx_db, listings=[dirty_img], community_rows=[], price_stats=[], fts_rows=[], meta={}
        )
    assert "disallowed_image_url=1" in str(exc_img.value)
    assert idx_db.read_bytes() == orig_bytes
    assert not list(tmp_path.glob("*.tmp*"))

    # 3. Raw/invalid public_code blocks publish
    dirty_code = PublicListingRecord(**{**clean_rec.__dict__, "public_code": "105100111222"})
    with pytest.raises(SanitizationGateError) as exc_code:
        write_public_map_index_atomic(
            idx_db, listings=[dirty_code], community_rows=[], price_stats=[], fts_rows=[], meta={}
        )
    assert "invalid_public_code=1" in str(exc_code.value)
    assert idx_db.read_bytes() == orig_bytes


def test_p1_3_public_share_config_allowlist_and_leak_rejection(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    _seed_basic_geo(geo_db)
    write_public_map_index_atomic(
        idx_db,
        listings=[],
        community_rows=[],
        price_stats=[],
        fts_rows=[],
        meta={"built_at": datetime.now(UTC).isoformat()},
    )
    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            rate_limit_enabled=False,
        )
    )
    client = TestClient(app)

    # Non-allowlisted config fields rejected with 422
    assert (
        client.post(
            "/api/map/collections",
            json={"config": {"zoom": 15, "unlisted_field": "bad"}, "pinned_codes": []},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/map/collections",
            json={"config": {"filters": {"listing_id": "105100111222"}}, "pinned_codes": []},
        ).status_code
        == 422
    )

    # Sensitive text in allowlisted fields rejected with 400
    assert (
        client.post(
            "/api/map/collections",
            json={"title": "联系 13912345678", "pinned_codes": []},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/map/collections",
            json={"subtitle": "外网已呈现", "pinned_codes": []},
        ).status_code
        == 400
    )


# ---------------------------------------------------------------------------
# P1-4: Legacy 3-DB migration, idempotency, 8030 strict read-only geo_master
# ---------------------------------------------------------------------------


def test_p1_4_three_db_migration_idempotent_and_8030_strict_readonly(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    icm_db = tmp_path / "internal_code_map.sqlite3"
    share_db = tmp_path / "share_collections.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"

    gm = _seed_basic_geo(geo_db)
    now_iso = datetime.now(UTC).isoformat()
    # Inject legacy monolithic tables into geo_master (including share_collections without expires_at)
    with sqlite3.connect(str(geo_db)) as conn:
        conn.executescript(
            """
            CREATE TABLE public_code_map (
                public_code TEXT PRIMARY KEY,
                biz_type TEXT NOT NULL,
                raw_listing_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(biz_type, raw_listing_id)
            );
            CREATE TABLE share_collections (
                short_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                title TEXT,
                subtitle TEXT,
                default_biz TEXT NOT NULL DEFAULT 'rental',
                config_json TEXT NOT NULL,
                pinned_codes_json TEXT NOT NULL DEFAULT '[]',
                view_count INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE poi_geo_cache (
                query_norm TEXT PRIMARY KEY,
                raw_query TEXT NOT NULL,
                is_negative INTEGER NOT NULL DEFAULT 0,
                results_json TEXT NOT NULL,
                hit_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                expires_at TEXT
            );
            """
        )
        conn.execute(
            "INSERT INTO public_code_map VALUES ('CD-R-AAAA2222', 'rental', '105100111222', ?)",
            (now_iso,),
        )
        conn.execute(
            "INSERT INTO share_collections VALUES ('LEGACY01', 'agent_custom', '旧分享', NULL, 'rental', '{}', '[]', 3, 1, ?, ?)",
            (now_iso, now_iso),
        )
        conn.execute(
            "INSERT INTO poi_geo_cache VALUES ('天府广场', '天府广场', 0, '[]', 5, ?, NULL)",
            (now_iso,),
        )
        conn.commit()

    rep1 = migrate_legacy_geo_master(
        geo_db, internal_code_map_path=icm_db, share_db_path=share_db
    )
    assert rep1.geo_master_exists is True
    assert rep1.already_clean is False
    assert rep1.migrated_public_codes == 1
    assert rep1.migrated_share_collections == 1
    assert rep1.migrated_poi_cache_entries == 1
    assert set(rep1.dropped_tables) == {"public_code_map", "share_collections", "poi_geo_cache"}

    # Idempotent 2nd run
    rep2 = migrate_legacy_geo_master(
        geo_db, internal_code_map_path=icm_db, share_db_path=share_db
    )
    assert rep2.already_clean is True
    assert rep2.dropped_tables == ()

    # Verify geo_master physically dropped all 3 tables
    with sqlite3.connect(f"file:{geo_db.resolve()}?mode=ro", uri=True) as conn:
        gm_tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert "public_code_map" not in gm_tables
    assert "share_collections" not in gm_tables
    assert "poi_geo_cache" not in gm_tables

    assert InternalCodeMapStore(str(icm_db)).get_by_raw_id("rental", "105100111222") == "CD-R-AAAA2222"
    sh = ShareRuntimeStore(str(share_db))
    assert sh.get_share_collection("LEGACY01", increment_view=False) is not None
    assert sh.stats()["poi_total_hits"] == 5

    # Verify 8030 app holds geo_master strictly read-only & never opens internal_code_map
    write_public_map_index_atomic(
        idx_db, listings=[], community_rows=[], price_stats=[], fts_rows=[], meta={"built_at": now_iso}
    )
    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            share_db_path=str(share_db),
            rate_limit_enabled=False,
        )
    )
    assert app.state.geo_master.is_readonly is True
    assert not hasattr(app.state, "internal_code_store")
    with pytest.raises(PermissionError):
        app.state.geo_master.set_meta("tamper", "1")
    with app.state.geo_master._connect(readonly=True) as ro_conn:
        with pytest.raises(sqlite3.OperationalError):
            ro_conn.execute("INSERT INTO geo_meta(key, value) VALUES ('tamper', '1')")

    # Public POST /api/map/collections rejects agent_custom (422) and defaults to client_wishlist
    client = TestClient(app)
    assert (
        client.post(
            "/api/map/collections",
            json={"kind": "agent_custom", "title": "越权", "pinned_codes": []},
        ).status_code
        == 422
    )
    ok_wl = client.post(
        "/api/map/collections",
        json={"title": "正常心愿单", "pinned_codes": []},
    )
    assert ok_wl.status_code == 201
    assert ok_wl.json()["data"]["kind"] == "client_wishlist"
    assert ok_wl.json()["data"]["expires_at"] is not None


# ---------------------------------------------------------------------------
# P1-5: 3-listing District + Subway intersection consistency
# ---------------------------------------------------------------------------


def test_p1_5_district_plus_subway_intersection_3_listings(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"

    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts(
        [
            GeoDistrict("510104", "锦江区", 30.6400, 104.1100),
            GeoDistrict("510107", "武侯区", 30.6300, 104.0400),
        ]
    )
    gm.upsert_subway_lines([GeoSubwayLine("L2", "2号线", 2)])
    gm.upsert_subway_stations(
        [GeoSubwayStation("L2:S1", "L2", "牛市口", 30.6437, 104.1144, 1)]
    )
    gm.upsert_communities(
        [
            # A: 锦江区 + near 2号线 (~45m)
            GeoCommunity("C_A", "C_A", "交集小区A", None, "510104", "锦江区", "牛市口", 30.6440, 104.1142, "test"),
            # B: 锦江区 + far from 2号线 (>8km)
            GeoCommunity("C_B", "C_B", "仅区小区B", None, "510104", "锦江区", "三圣乡", 30.5700, 104.1800, "test"),
            # C: 武侯区 + near 2号线 (~70m)
            GeoCommunity("C_C", "C_C", "仅地铁小区C", None, "510107", "武侯区", "高攀", 30.6435, 104.1150, "test"),
        ]
    )
    recompute_all_subway_edges(gm)

    create_synthetic_rental_db(
        rental_db,
        [
            {
                "listing_id": "HOUSE_A_BOTH",
                "district_id": "510104",
                "community": "交集小区A",
                "payload": {"list": {"resblock_id": "C_A", "community": "交集小区A", "biz_circle": "牛市口", "monthly_rent_yuan": 3100.0, "area_sqm": 80.0, "bedroom_amount": 2}},
            },
            {
                "listing_id": "HOUSE_B_DIST_ONLY",
                "district_id": "510104",
                "community": "仅区小区B",
                "payload": {"list": {"resblock_id": "C_B", "community": "仅区小区B", "biz_circle": "三圣乡", "monthly_rent_yuan": 2400.0, "area_sqm": 75.0, "bedroom_amount": 2}},
            },
            {
                "listing_id": "HOUSE_C_SUBWAY_ONLY",
                "district_id": "510107",
                "community": "仅地铁小区C",
                "payload": {"list": {"resblock_id": "C_C", "community": "仅地铁小区C", "biz_circle": "高攀", "monthly_rent_yuan": 2900.0, "area_sqm": 78.0, "bedroom_amount": 2}},
            },
        ],
    )

    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=["HOUSE_A_BOTH", "HOUSE_B_DIST_ONLY", "HOUSE_C_SUBWAY_ONLY"],
    )
    build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=None,
        vision_db_path=None,
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )

    icm = InternalCodeMapStore(str(tmp_path / "internal_code_map.sqlite3"))
    code_a = icm.get_by_raw_id("rental", "HOUSE_A_BOTH")
    assert code_a is not None

    share_store = ShareRuntimeStore(str(tmp_path / "share_collections.sqlite3"))
    rec = share_store.create_share_collection(
        kind="agent_custom",
        title="锦江+2号线交集测试",
        subtitle=None,
        default_biz="rental",
        config={
            "district_id": "510104",
            "subway_line_id": "L2",
            "max_subway_distance_m": 1500,
        },
        pinned_codes=[],
        expires_at=None,
    )

    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            share_db_path=str(tmp_path / "share_collections.sqlite3"),
            rate_limit_enabled=False,
        )
    )
    client = TestClient(app)

    # Restore collection config and verify bubbles + listings match strictly House A
    col = client.get(f"/api/map/collections/{rec.short_id}").json()["data"]
    scope = {
        "biz_type": col["default_biz"],
        "district_id": col["config"]["district_id"],
        "subway_line_id": col["config"]["subway_line_id"],
        "max_subway_distance_m": col["config"]["max_subway_distance_m"],
    }

    for z in (12, 14, 16):
        b = client.post("/api/map/bubbles", json={**scope, "zoom": z}).json()["data"]
        assert b["total_count"] == 1
        assert len(b["bubbles"]) == 1
        assert b["bubbles"][0]["count"] == 1
        if z == 16:
            assert b["bubbles"][0]["id"] == "C_A"

    l_res = client.post("/api/map/listings", json=scope).json()["data"]
    assert l_res["total"] == 1
    assert [it["public_code"] for it in l_res["items"]] == [code_a]

    # Frontend single shared filter builder & race-guard contracts present
    app_js = (STATIC_DIR / "js" / "app.js").read_text(encoding="utf-8")
    assert "function buildSharedFilterScope()" in app_js
    assert "...scope," in app_js
    assert "listingsQuerySeq" in app_js
    assert "applyTileConfig" in app_js


# ---------------------------------------------------------------------------
# P2-1 / P2-2 / P2-3 / P2-4
# ---------------------------------------------------------------------------


def test_p2_1_cross_process_lock_and_cli_exit_49(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"
    gm = _seed_basic_geo(geo_db)
    create_synthetic_rental_db(rental_db, _make_rental_rows(2))
    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=["RENT_BATCH_000", "RENT_BATCH_001"],
    )

    lock_file = Path(f"{idx_db}.build.lock")
    holder_code = (
        "import os, sys\n"
        "lock_p = sys.argv[1]\n"
        "fd = os.open(lock_p, os.O_CREAT | os.O_RDWR, 0o644)\n"
        "if os.name == 'nt':\n"
        "    import msvcrt\n"
        "    if os.fstat(fd).st_size == 0:\n"
        "        os.write(fd, b'\\0')\n"
        "    os.lseek(fd, 0, os.SEEK_SET)\n"
        "    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)\n"
        "else:\n"
        "    import fcntl\n"
        "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "print('LOCKED', flush=True)\n"
        "sys.stdin.read()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(lock_file)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout.readline().strip() == "LOCKED"
        with pytest.raises(IndexBuildLockedError):
            build_public_map_index(
                gm,
                rental_db_path=str(rental_db),
                sale_db_path=None,
                vision_db_path=None,
                publication_file_path=pub_file,
                output_db_path=str(idx_db),
            )
        rc = build_main(
            [
                "--geo-master-db",
                str(geo_db),
                "--internal-code-map-db",
                str(tmp_path / "icm.sqlite3"),
                "--share-db",
                str(tmp_path / "share.sqlite3"),
                "--rental-db",
                str(rental_db),
                "--publication-file",
                str(pub_file),
                "--output-db",
                str(idx_db),
            ]
        )
        assert rc == 49
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=5)


def test_p2_2_stable_sort_public_code_asc_across_all_modes(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"
    gm = _seed_basic_geo(geo_db)

    # All 4 listings have identical price, area, bedrooms, and listed_at
    create_synthetic_rental_db(
        rental_db,
        [
            {
                "listing_id": f"TIE_{i}",
                "community": "基准小区",
                "payload": {
                    "list": {
                        "resblock_id": "C_BASE",
                        "community": "基准小区",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": 3000.0,
                        "area_sqm": 80.0,
                        "bedroom_amount": 2,
                        "create_time": "2026-12-06T00:00:00Z",
                    }
                },
            }
            for i in range(4)
        ],
    )
    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=[f"TIE_{i}" for i in range(4)],
    )
    build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=None,
        vision_db_path=None,
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )

    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            rate_limit_enabled=False,
        )
    )
    client = TestClient(app)
    expected_codes = sorted(
        it["public_code"]
        for it in client.post(
            "/api/map/listings", json={"biz_type": "rental", "page": 1, "page_size": 10}
        ).json()["data"]["items"]
    )
    assert len(expected_codes) == 4

    for sort_key in ("value_asc", "price_asc", "price_desc", "area_desc", "latest"):
        p1 = client.post(
            "/api/map/listings",
            json={"biz_type": "rental", "sort": sort_key, "page": 1, "page_size": 2},
        ).json()["data"]
        p2 = client.post(
            "/api/map/listings",
            json={"biz_type": "rental", "sort": sort_key, "page": 2, "page_size": 2},
        ).json()["data"]
        combined = [it["public_code"] for it in p1["items"] + p2["items"]]
        assert combined == expected_codes, f"Sort {sort_key} tie-break unstable: {combined}"


def test_p2_3_polygon_rtree_preclip_and_concave_accuracy(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"

    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts([GeoDistrict("510104", "锦江区", 30.65, 104.05)])
    # L-shape concave polygon: lat [30.60..30.70], lng [104.00..104.10] minus [30.65..30.70, 104.05..104.10]
    gm.upsert_communities(
        [
            GeoCommunity("C_IN", "C_IN", "多边形内", None, "510104", "锦江区", "商圈A", 30.62, 104.02, "test"),
            GeoCommunity("C_CUTOUT", "C_CUTOUT", "凹角外框内", None, "510104", "锦江区", "商圈B", 30.68, 104.08, "test"),
            GeoCommunity("C_FAR", "C_FAR", "远郊外", None, "510104", "锦江区", "商圈C", 30.80, 104.25, "test"),
        ]
    )
    create_synthetic_rental_db(
        rental_db,
        [
            {"listing_id": "P_IN", "community": "多边形内", "payload": {"list": {"resblock_id": "C_IN", "monthly_rent_yuan": 2500.0}}},
            {"listing_id": "P_CUT", "community": "凹角外框内", "payload": {"list": {"resblock_id": "C_CUTOUT", "monthly_rent_yuan": 2600.0}}},
            {"listing_id": "P_FAR", "community": "远郊外", "payload": {"list": {"resblock_id": "C_FAR", "monthly_rent_yuan": 2700.0}}},
        ],
    )
    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=["P_IN", "P_CUT", "P_FAR"],
    )
    build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=None,
        vision_db_path=None,
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )

    store = PublicIndexStore(str(idx_db))
    poly = [
        LatLng(lat=30.60, lng=104.00),
        LatLng(lat=30.60, lng=104.10),
        LatLng(lat=30.65, lng=104.10),
        LatLng(lat=30.65, lng=104.05),
        LatLng(lat=30.70, lng=104.05),
        LatLng(lat=30.70, lng=104.00),
    ]
    # R-Tree bounding box keeps C_IN + C_CUTOUT and drops C_FAR
    rtree_keys = set(
        store.rtree_community_keys_in_bounds(
            MapBounds(min_lat=30.60, max_lat=30.70, min_lng=104.00, max_lng=104.10)
        )
    )
    assert rtree_keys == {"C_IN", "C_CUTOUT"}

    lvl, bubbles = store.query_bubbles(biz_type="rental", bounds=None, zoom=16, polygon=poly)
    assert lvl == "community"
    assert [b["id"] for b in bubbles] == ["C_IN"]

    total, items = store.query_listings(biz_type="rental", polygon=poly)
    assert total == 1
    assert items[0]["community_key"] == "C_IN"


def test_p2_3_share_expiration_purge_and_throttled_view_flush(tmp_path: Path):
    share_db = tmp_path / "share_collections.sqlite3"
    t_mono = [100.0]
    store = ShareRuntimeStore(
        str(share_db),
        flush_interval_sec=30.0,
        flush_batch_size=3,
        clock=lambda: t_mono[0],
    )
    t0 = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)

    expired = store.create_share_collection(
        kind="client_wishlist",
        title="已过期心愿单",
        subtitle=None,
        default_biz="rental",
        config={},
        pinned_codes=[],
        expires_at=(t0 - timedelta(seconds=1)).isoformat(),
        now=t0,
    )
    active = store.create_share_collection(
        kind="client_wishlist",
        title="有效心愿单",
        subtitle=None,
        default_biz="rental",
        config={},
        pinned_codes=[],
        expires_at=(t0 + timedelta(days=90)).isoformat(),
        now=t0,
    )
    permanent = store.create_share_collection(
        kind="agent_custom",
        title="永久定制",
        subtitle=None,
        default_biz="rental",
        config={},
        pinned_codes=[],
        expires_at=None,
        now=t0,
    )

    # Expired returns None
    assert store.get_share_collection(expired.short_id, now=t0) is None

    # Reads 1 & 2 buffer in memory (SQLite still 0, avoiding per-read write locks)
    r1 = store.get_share_collection(active.short_id, increment_view=True, now=t0)
    r2 = store.get_share_collection(active.short_id, increment_view=True, now=t0)
    assert r1 is not None and r1.view_count == 1
    assert r2 is not None and r2.view_count == 2
    assert store.pending_view_count(active.short_id) == 2
    with sqlite3.connect(str(share_db)) as conn:
        raw_vc = conn.execute(
            "SELECT view_count FROM share_collections WHERE short_id = ?", (active.short_id,)
        ).fetchone()[0]
    assert raw_vc == 0

    # Read 3 hits flush_batch_size=3 -> flushes atomically to SQLite
    r3 = store.get_share_collection(active.short_id, increment_view=True, now=t0)
    assert r3 is not None and r3.view_count == 3
    assert store.pending_view_count() == 0
    with sqlite3.connect(str(share_db)) as conn:
        raw_vc = conn.execute(
            "SELECT view_count FROM share_collections WHERE short_id = ?", (active.short_id,)
        ).fetchone()[0]
    assert raw_vc == 3

    # Read 4 buffers; advancing clock past 30s triggers interval flush on Read 5
    store.get_share_collection(active.short_id, increment_view=True, now=t0)
    assert store.pending_view_count(active.short_id) == 1
    t_mono[0] += 31.0
    r5 = store.get_share_collection(active.short_id, increment_view=True, now=t0)
    assert r5 is not None and r5.view_count == 5
    assert store.pending_view_count() == 0

    # Purge removes only expired collection
    purged = store.purge_expired_collections(now=t0)
    assert purged == 1
    assert store.get_share_collection(active.short_id, increment_view=False, now=t0) is not None
    assert store.get_share_collection(permanent.short_id, increment_view=False, now=t0) is not None


def test_p2_4_init_tile_config_and_degraded_banner_static(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    _seed_basic_geo(geo_db)
    write_public_map_index_atomic(
        idx_db, listings=[], community_rows=[], price_stats=[], fts_rows=[], meta={}
    )
    custom_tpl = "https://tiles{s}.example.internal/{z}/{x}/{y}.png"
    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            tile_url_template=custom_tpl,
            tile_subdomains="ab",
            rate_limit_enabled=False,
        )
    )
    init_data = TestClient(app).get("/api/map/init").json()["data"]
    assert init_data["tile_config"] == {
        "url_template": custom_tpl,
        "subdomains": "ab",
        "attribution": "© 百度地图",
    }

    map_html = (STATIC_DIR / "map.html").read_text(encoding="utf-8")
    map_engine_js = (STATIC_DIR / "js" / "map_engine.js").read_text(encoding="utf-8")
    bd09_js = (STATIC_DIR / "js" / "bd09.js").read_text(encoding="utf-8")
    assert 'id="tile-degraded-banner"' in map_html
    assert "TILE_ERROR_THRESHOLD" in map_engine_js
    assert "tileerror" in map_engine_js
    assert "createBd09TileLayer" in bd09_js
    assert "ak=" not in bd09_js


def test_production_index_rejects_unapproved_snapshots(tmp_path):
    path = tmp_path / "production-index.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO index_meta VALUES ('publishable', 'false')")
    store = PublicIndexStore(str(path), require_publishable=True)
    assert not store.is_ready() and store.get_meta() == {}
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE index_meta SET value = 'true' WHERE key = 'publishable'")
    assert store.is_ready() and store.get_meta()["publishable"] == "true"


def test_all_active_biz_types_offline_etl_publishes_listings_media_and_guardrail(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    rental_db = tmp_path / "rental_archive.sqlite3"
    sale_db = tmp_path / "sale_archive.sqlite3"
    vision_db = tmp_path / "archive_vision.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    pub_file = tmp_path / "publication_manifest.json"
    _seed_basic_geo(geo_db)

    now = datetime(2026, 12, 8, 6, 0, tzinfo=UTC).isoformat()
    rental_rows = [
        (
            "R_ALL_1",
            "510104",
            2,
            "翡翠城",
            json.dumps(
                {
                    "list": {
                        "resblock_id": "C1",
                        "community": "翡翠城",
                        "monthly_rent_yuan": 3200,
                        "area_sqm": 80,
                        "layout": "2室1厅1卫",
                        "title_image_url": "https://img.ljcdn.com/r1_cover.jpg",
                        "floor_plan_image_url": "https://img.ljcdn.com/r1_fp.jpg",
                    },
                    "detail": {
                        "prospect": {
                            "photos": [{"url": "https://img.ljcdn.com/r1_living.jpg", "room_name": "客厅"}],
                            "floor_plan_url": "https://img.ljcdn.com/r1_fp.jpg",
                        }
                    },
                },
                ensure_ascii=False,
            ),
            now,
            1,
        ),
        (
            "R_DENY_FP",
            "510104",
            2,
            "翡翠城",
            json.dumps(
                {
                    "list": {
                        "resblock_id": "C1",
                        "community": "翡翠城",
                        "monthly_rent_yuan": 3500,
                        "area_sqm": 85,
                        "layout": "2室1厅1卫",
                        "title_image_url": "https://img.ljcdn.com/r2_cover.jpg",
                        "floor_plan_image_url": "https://img.ljcdn.com/r2_fp.jpg",
                    },
                    "detail": {
                        "prospect": {
                            "photos": [{"url": "https://img.ljcdn.com/r2_living.jpg", "room_name": "卧室"}],
                        }
                    },
                },
                ensure_ascii=False,
            ),
            now,
            1,
        ),
        (
            "R_REVOKED",
            "510104",
            2,
            "翡翠城",
            json.dumps(
                {
                    "list": {
                        "resblock_id": "C1",
                        "community": "翡翠城",
                        "monthly_rent_yuan": 3000,
                        "area_sqm": 70,
                        "layout": "1室1厅1卫",
                        "title_image_url": "https://img.ljcdn.com/r3_cover.jpg",
                    }
                },
                ensure_ascii=False,
            ),
            now,
            1,
        ),
        (
            "R_INACTIVE",
            "510104",
            2,
            "翡翠城",
            json.dumps(
                {
                    "list": {
                        "resblock_id": "C1",
                        "community": "翡翠城",
                        "monthly_rent_yuan": 2800,
                        "area_sqm": 65,
                        "layout": "1室1厅1卫",
                        "title_image_url": "https://img.ljcdn.com/r4_cover.jpg",
                    }
                },
                ensure_ascii=False,
            ),
            now,
            0,
        ),
    ]
    with sqlite3.connect(rental_db) as conn:
        conn.execute(
            "CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, district_id TEXT, "
            "del_type INTEGER, community TEXT, payload_json TEXT, first_seen_at TEXT, is_active INTEGER)"
        )
        conn.executemany("INSERT INTO listing_current VALUES (?, ?, ?, ?, ?, ?, ?)", rental_rows)

    sale_rows = [
        (
            "S_ALL_1",
            "510104",
            1,
            "翡翠城",
            json.dumps(
                {
                    "list": {
                        "community_id": "C1",
                        "community": "翡翠城",
                        "total_price_yuan": 2400000,
                        "area_sqm": 100,
                        "layout": "3室2厅2卫",
                        "surface_image_url": "https://img.ljcdn.com/s1_cover.jpg",
                        "floor_plan_image_url": "https://img.ljcdn.com/s1_fp.jpg",
                    },
                    "detail": {
                        "owner_recommend": {
                            "picture_urls": ["https://img.ljcdn.com/s1_real.jpg"]
                        }
                    },
                },
                ensure_ascii=False,
            ),
            now,
            1,
        ),
    ]
    with sqlite3.connect(sale_db) as conn:
        conn.execute(
            "CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, district_id TEXT, "
            "del_type INTEGER, community TEXT, payload_json TEXT, first_seen_at TEXT, is_active INTEGER)"
        )
        conn.executemany("INSERT INTO listing_current VALUES (?, ?, ?, ?, ?, ?, ?)", sale_rows)

    with sqlite3.connect(vision_db) as conn:
        conn.execute("CREATE TABLE listing_vision (biz TEXT, listing_id TEXT, is_photo_not_plan INTEGER)")
        conn.execute("CREATE TABLE listing_photo_vision (biz TEXT, listing_id TEXT)")
        conn.execute(
            "CREATE TABLE image_observation (image_url TEXT, status TEXT, labels_json TEXT, derived_json TEXT)"
        )

    pub_file.write_text(
        json.dumps(
            {
                "version": 1,
                "default_decision": "deny",
                "all_active_biz_types": ["rental", "sale"],
                "listings": {
                    "rental": {
                        "R_DENY_FP": {
                            "decision": "approved",
                            "images": {"floor_plan": False},
                        },
                        "R_REVOKED": {"decision": "revoked"},
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    report = build_public_map_index(
        GeoMasterStore(str(geo_db)),
        rental_db_path=str(rental_db),
        sale_db_path=str(sale_db),
        vision_db_path=str(vision_db),
        output_db_path=str(idx_db),
        publication_file_path=str(pub_file),
        required_businesses=("rental", "sale"),
    )
    assert report.publishable is True
    assert report.rental_count == 2
    assert report.sale_count == 1
    assert report.businesses["rental"]["all_active_scope"] is True
    assert report.businesses["sale"]["all_active_scope"] is True

    with sqlite3.connect(idx_db) as conn:
        conn.row_factory = sqlite3.Row
        rows = {
            (r["biz_type"], float(r["price_num"])): dict(r)
            for r in conn.execute("SELECT * FROM public_listings").fetchall()
        }
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM index_meta").fetchall()}

    assert meta["publication_all_active_biz_types"] == "rental,sale"
    r1 = rows[("rental", 3200.0)]
    assert r1["cover_thumb_url"] is not None and r1["cover_large_url"] is not None
    assert r1["floor_plan_url"] is not None
    assert len(json.loads(r1["photos_json"])) == 1

    r2 = rows[("rental", 3500.0)]
    assert r2["cover_thumb_url"] is not None
    assert len(json.loads(r2["photos_json"])) == 1
    assert r2["floor_plan_url"] is None  # explicit floor_plan: false honored

    s1 = rows[("sale", 240.0)]
    assert s1["cover_thumb_url"] is not None and s1["cover_large_url"] is not None
    assert s1["floor_plan_url"] is not None
    assert len(json.loads(s1["photos_json"])) == 2  # cover + real survey photo
