"""Redline gate tests: zero sensitive leakage, URL normalization, fake-plan suppression, code stability."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from app.domain.models import GeoCommunity, GeoDistrict
from app.domain.sanitize import (
    PUBLIC_CODE_RE,
    format_cdn_url,
    normalize_cdn_base_url,
    normalize_floor_band,
    scan_sensitive_leaks,
)
from app.etl.build_public_map_index import build_public_map_index
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.settings import Settings
from app.main import create_app
from tests.fixtures_helper import (
    create_synthetic_publication_manifest,
    create_synthetic_rental_db,
    create_synthetic_sale_db,
    create_synthetic_vision_db,
)


def test_image_url_normalization_rules():
    assert (
        normalize_cdn_base_url("//img.ljcdn.com//110000-inspection/a.jpg.600x副本.jpg")
        == "https://img.ljcdn.com/110000-inspection/a.jpg"
    )
    assert (
        normalize_cdn_base_url("/hdic-frame/floor_abc.png!m_fit,h_630?ak=fake")
        == "https://img.ljcdn.com/hdic-frame/floor_abc.png"
    )
    assert (
        format_cdn_url("//img.ljcdn.com//hdic-frame/a.jpg", variant="thumb", del_type=2)
        == "https://img.ljcdn.com/hdic-frame/a.jpg.450x.jpg"
    )
    assert (
        format_cdn_url("/hdic-frame/a.jpg.450x.jpg", variant="large", del_type=1)
        == "https://img.ljcdn.com/hdic-frame/a.jpg.750x.jpg"
    )
    assert (
        format_cdn_url(
            "https://img.ljcdn.com//lease-image/house/demo.jpeg",
            variant="thumb",
            del_type=5,
        )
        == "https://img.ljcdn.com/lease-image/house/demo.jpeg!m_fill,h_450,w_600,l_fbk,ls_50,f_jpg"
    )
    assert (
        format_cdn_url(
            "https://img.ljcdn.com/lease-image/house/demo.jpeg!m_fill,h_450",
            variant="large",
            del_type=5,
        )
        == "https://img.ljcdn.com/lease-image/house/demo.jpeg!m_fit,h_630,w_516,l_bk,f_jpg"
    )


def test_floor_band_never_leaks_exact_floor():
    assert normalize_floor_band("低/18") == "低楼层"
    assert normalize_floor_band("中楼层") == "中楼层"
    assert normalize_floor_band("高楼层") == "高楼层"
    assert normalize_floor_band("地下室") == "地下室"
    assert normalize_floor_band("底层") == "一层"
    assert normalize_floor_band("顶层") == "顶层"
    assert normalize_floor_band("12层") is None
    assert normalize_floor_band("12/30") is None


def test_dirty_injection_zero_leak_and_fake_plan_hidden(tmp_path: Path):
    geo_db = tmp_path / "geo_master.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    rental_db = tmp_path / "rental.sqlite3"
    sale_db = tmp_path / "sale.sqlite3"
    vision_db = tmp_path / "vision.sqlite3"

    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts(
        [GeoDistrict(district_id="510104", name="锦江区", center_lat=30.64, center_lng=104.10)]
    )
    gm.upsert_communities(
        [
            GeoCommunity(
                community_key="990000111",
                resblock_id="990000111",
                name="合成花园",
                district_id="510104",
                district_name="锦江区",
                biz_circle="东湖",
                lat=30.635,
                lng=104.095,
                source="synthetic",
            )
        ]
    )

    # Synthetic secrets/forbidden payloads injected into raw archives
    raw_rental_id = "SYN_RENT_99887766"
    raw_trust_id = "SYN_TRUST_55443322"
    raw_sale_id = "SYN_SALE_11223344"
    injected_secrets = [
        raw_rental_id,
        raw_trust_id,
        raw_sale_id,
        "FAKE_HOUSE_ID_777",
        "FAKE_CELL_CODE_888",
        "13900001111",
        "13800138000",
        "FAKE_UCID_001",
        "FAKE_COOKIE_XYZ",
        "FAKE_FOLLOW_NOTE_SECRET",
        "FAKE_REMARK_SECRET",
        "987654_OWNER_LOWEST",
        "12楼3单元401",
        "lianjia_token=SYNTHETIC_TOK",
    ]

    create_synthetic_rental_db(
        rental_db,
        [
            {
                "listing_id": raw_rental_id,
                "del_type": 2,
                "community": "合成花园 13900001111",
                "payload": {
                    "list": {
                        "listing_id": raw_rental_id,
                        "resblock_id": "990000111",
                        "community": "合成花园",
                        "biz_circle": "东湖",
                        "monthly_rent_yuan": 3200.0,
                        "area_sqm": 85.0,
                        "bedroom_amount": 2,
                        "hall_amount": 1,
                        "bathroom_amount": 1,
                        "layout": "2室1厅1卫",
                        "orientation": "南 外网已呈现 A级:91.2",
                        "floor_desc": "中楼层",
                        "total_floors": 18,
                        "fitment_status_desc": "精装",
                        "rent_mode_label": "整租",
                        "title_image_url": "//img.ljcdn.com//110000-inspection/cover1.jpg",
                        "floor_plan_image_url": "/hdic-frame/fake_plan_photo.jpg",
                    },
                    "detail": {
                        "head": {
                            "listing_id": raw_rental_id,
                            "house_id": "FAKE_HOUSE_ID_777",
                            "house_grade": "A级",
                            "visible_scope": "外网已呈现",
                            "external_url_ke": "https://ke.example/123",
                            "external_url_lianjia": "https://lj.example/123",
                            "maintain_org": "测试门店A组",
                        },
                        "house_info": {
                            "hqi": {"total_score": "95"},
                            "maintain": {
                                "remark": "FAKE_REMARK_SECRET 13900001111",
                                "owner_lowest_price": "987654_OWNER_LOWEST",
                            },
                            "property_info": {
                                "building_year": 2018,
                                "building_type": "板楼",
                                "tenement_fee": "2.8",
                                "elevator": "有",
                                "signal_floor": "12楼3单元401",
                            },
                        },
                        "follows": [{"content": "FAKE_FOLLOW_NOTE_SECRET", "creator_name": "张三 13800138000"}],
                        "prospect": {
                            "floor_plan_url": "/hdic-frame/fake_plan_photo.jpg",
                            "photos": [
                                {
                                    "url": "//img.ljcdn.com//110000-inspection/room1.jpg",
                                    "room_name": "卧室 13900001111",
                                    "upload_user": "FAKE_UCID_001",
                                }
                            ],
                        },
                    },
                },
            },
            {
                "listing_id": raw_trust_id,
                "del_type": 5,
                "community": "合成花园",
                "payload": {
                    "list": {
                        "listing_id": raw_trust_id,
                        "resblock_id": "990000111",
                        "community": "合成花园",
                        "biz_circle": "东湖",
                        "monthly_rent_yuan": 2800.0,
                        "area_sqm": 65.0,
                        "bedroom_amount": 2,
                        "hall_amount": 1,
                        "bathroom_amount": 1,
                        "floor_desc": "高楼层",
                        "total_floors": 24,
                        "fitment_status_desc": "精装",
                        "rent_mode_label": "整租",
                        "title_image_url": "https://img.ljcdn.com//lease-image/house/trust_cover.jpeg",
                    },
                    "detail": {
                        "cell_code": "FAKE_CELL_CODE_888",
                        "head": {
                            "cell_code": "FAKE_CELL_CODE_888",
                            "house_del_code": raw_trust_id,
                            "hqi_score": "A级:90",
                            "out_show_desc": "外网已呈现",
                            "manager": {"user_name": "管家人", "phone": "13800138000"},
                            "house_type_images": ["https://img.ljcdn.com/hdic-frame/real_plan.jpg"],
                            "prospects": [
                                {
                                    "name": "01间-主卧",
                                    "url": "https://img.ljcdn.com/lease-image/house/trust_cover.jpeg",
                                    "primary_flag": True,
                                }
                            ],
                        },
                    },
                },
            },
        ],
    )

    create_synthetic_sale_db(
        sale_db,
        [
            {
                "listing_id": raw_sale_id,
                "community": "合成花园",
                "payload": {
                    "list": {
                        "listing_id": raw_sale_id,
                        "community_id": "990000111",
                        "community": "合成花园",
                        "biz_circle": "东湖",
                        "total_price_yuan": 1850000.0,
                        "unit_price_yuan_per_sqm": 20555.0,
                        "area_sqm": 90.0,
                        "layout": "3-1-1-1",
                        "orientation": "南",
                        "floor_desc": "12/30",
                        "floor_type": "中楼层",
                        "holder_level": "A",
                        "maintainer_tag": "A级",
                        "surface_image_url": "/110000-inspection/sale1.jpg",
                        "floor_plan_image_url": "/hdic-frame/sale_plan.jpg",
                    },
                    "detail": {
                        "head": {
                            "listing_id": raw_sale_id,
                            "del_grade": "B级",
                            "broker_grade": "A级:88.0分",
                            "owner_reserve_price": "190万底价",
                            "net_work_status": 1,
                            "external_url_beike": "https://beike.example/sale",
                            "build_year": 2018,
                            "has_lift": "有",
                            "school_info": "合成小学 lianjia_token=SYNTHETIC_TOK",
                        },
                        "follows": [{"content": "FAKE_FOLLOW_NOTE_SECRET", "creator_name": "李四 13900001111"}],
                    },
                },
            }
        ],
    )

    create_synthetic_vision_db(
        vision_db,
        [
            {
                "biz": "rent",
                "listing_id": raw_rental_id,
                "has_balcony": 1,
                "balcony_count": 1,
                "is_photo_not_plan": 1,
                "rooms_conflict": 1,
            },
            {
                "biz": "rent",
                "listing_id": raw_trust_id,
                "has_balcony": 1,
                "balcony_count": 2,
                "is_photo_not_plan": 0,
            },
            {
                "biz": "sale",
                "listing_id": raw_sale_id,
                "has_study": 1,
                "is_photo_not_plan": 0,
            },
        ],
        photo_vision_rows=[
            {
                "biz": "rent",
                "listing_id": raw_rental_id,
                "has_wet_dry_separation": 1,
                "lighting": "明亮",
            }
        ],
    )

    pub_file = create_synthetic_publication_manifest(
        tmp_path / "publication_manifest.json",
        rental_ids=[raw_rental_id, raw_trust_id],
        sale_ids=[raw_sale_id],
    )
    rep1 = build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=str(sale_db),
        vision_db_path=str(vision_db),
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )
    assert rep1.rental_count == 2
    assert rep1.sale_count == 1
    assert rep1.filtered_fake_plan_count == 1

    # Verify DB contents have ZERO forbidden values and public_code is valid & stable
    conn = sqlite3.connect(str(idx_db))
    conn.row_factory = sqlite3.Row
    db_rows = [dict(r) for r in conn.execute("SELECT * FROM public_listings").fetchall()]
    conn.close()
    assert len(db_rows) == 3
    for dr in db_rows:
        assert PUBLIC_CODE_RE.match(dr["public_code"])
        assert not any(c in dr["public_code"] for c in "0O1I")
        leaks = scan_sensitive_leaks(dr, forbidden_literals=injected_secrets)
        assert leaks == [], f"DB leak found: {leaks}"
        if dr["del_type"] == 2:
            assert dr["is_photo_not_plan"] == 1
            assert dr["floor_plan_url"] is None
        else:
            assert dr["floor_plan_url"] is not None

    # Verify public_code stability across index rebuilds
    codes_round1 = sorted(dr["public_code"] for dr in db_rows)
    rep2 = build_public_map_index(
        gm,
        rental_db_path=str(rental_db),
        sale_db_path=str(sale_db),
        vision_db_path=str(vision_db),
        publication_file_path=pub_file,
        output_db_path=str(idx_db),
    )
    assert rep2.total_count == 3
    conn = sqlite3.connect(str(idx_db))
    codes_round2 = sorted(
        r[0] for r in conn.execute("SELECT public_code FROM public_listings").fetchall()
    )
    conn.close()
    assert codes_round1 == codes_round2

    # Verify all HTTP responses pass redline leak scanner
    app = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(idx_db),
            rate_limit_enabled=False,
        )
    )
    client = TestClient(app)

    for method, url, body in [
        ("GET", "/api/v1/health", None),
        ("GET", "/api/map/init", None),
        ("POST", "/api/map/bubbles", {"biz_type": "rental", "zoom": 16}),
        ("POST", "/api/map/listings", {"biz_type": "rental"}),
        ("POST", "/api/map/listings", {"biz_type": "sale"}),
        ("GET", "/api/map/suggest?q=合成", None),
    ]:
        resp = client.request(method, url, json=body)
        assert resp.status_code == 200
        payload = resp.json()
        leaks = scan_sensitive_leaks(payload, forbidden_literals=injected_secrets)
        assert leaks == [], f"HTTP leak on {url}: {leaks}"

    for code in codes_round2:
        dresp = client.get(f"/api/map/listings/{code}")
        assert dresp.status_code == 200
        djson = dresp.json()
        leaks = scan_sensitive_leaks(djson, forbidden_literals=injected_secrets)
        assert leaks == [], f"Detail leak on {code}: {leaks}"
        if djson["data"]["vision"]["is_photo_not_plan"]:
            assert djson["data"]["floor_plan_url"] is None
            assert any("实拍" in n for n in djson["data"]["vision"]["notices"])
