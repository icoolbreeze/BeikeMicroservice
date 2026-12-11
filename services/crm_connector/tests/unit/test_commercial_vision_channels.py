from __future__ import annotations

import json
import sqlite3
import sys
from datetime import UTC, datetime

from app.application import archive_photo_vision, archive_vision
from app.infrastructure.archive_vision_store import ArchiveVisionStore
from app.infrastructure.commercial_adapter import (
    parse_commercial_house_detail,
    parse_commercial_house_row,
)
from app.infrastructure.commercial_archive_sanitize import (
    as_archive_dict,
    sanitize_commercial_archive_payload,
)


NOW = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)  # 14:00 Asia/Shanghai


def _create_source_db(path, rows: list[tuple[str, dict, int]]) -> str:
    with sqlite3.connect(str(path)) as conn:
        conn.execute(
            """
            CREATE TABLE listing_current (
                listing_id TEXT PRIMARY KEY,
                district_id TEXT,
                payload_json TEXT NOT NULL,
                detail_status TEXT DEFAULT 'complete',
                detail_captured_at TEXT,
                is_active INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        for listing_id, payload, active in rows:
            conn.execute(
                "INSERT INTO listing_current (listing_id, district_id, payload_json, is_active) VALUES (?, '23009111', ?, ?)",
                (listing_id, json.dumps(payload, ensure_ascii=False), active),
            )
    return str(path)


def test_commercial_floor_plan_and_photo_vision_from_real_normalized_payloads(
    tmp_path, monkeypatch
) -> None:
    raw_code = "90002"
    rent_db = _create_source_db(
        tmp_path / "rental.sqlite3",
        [
            (
                raw_code,
                {
                    "listing_id": raw_code,
                    "list": {
                        "floor_plan_image_url": "https://img.ljcdn.com/rent/shared_fp.jpg",
                        "title_image_url": "https://img.ljcdn.com/rent/shared_living.jpg",
                    },
                    "detail": {"prospect": {"photos": [{"url": "https://img.ljcdn.com/rent/shared_living.jpg", "room_name": "客厅"}]}},
                },
                1,
            )
        ],
    )
    sale_db = _create_source_db(
        tmp_path / "sale.sqlite3",
        [
            (
                raw_code,
                {
                    "listing_id": raw_code,
                    "list": {
                        "floor_plan_image_url": "https://img.ljcdn.com/sale/shared_fp.jpg",
                        "surface_image_url": "https://img.ljcdn.com/sale/shared_cover.jpg",
                    },
                },
                1,
            )
        ],
    )

    # Real normalized shop rental (del_type=15) + office sale (del_type=14) sharing the SAME raw housedel_code 90002!
    shop_rent_list = parse_commercial_house_row(
        {
            "house_id": 88001,
            "housedel_code": int(raw_code),
            "del_type": 15,
            "city_id": 510100,
            "area": 48.38,
            "unit_price": 7.14,
            "month_price": 217.03,
            "total_price": 10500,
            "price_unit": 2,
            "resblock_name": "春熙路商街",
            "district_id": 23009111,
            "floor_type": "低层",
            "total_floor": 4,
        },
        default_trade_type="rental",
    )
    shop_rent_detail = parse_commercial_house_detail(
        {
            "housedel_code": int(raw_code),
            "del_type": 15,
            "house_info": {"resblock_name": "春熙路商街", "room_size": 48.38, "floor_type": "低层", "total_floor": 4},
        },
        {
            "errno": 0,
            "data": {
                "image_list": [
                    {"type": 1, "desc": "标准层户型图", "src": "https://img.ljcdn.com/comm_rent/shop_fp.jpg", "flag": 1, "is_main": 0},
                    {"type": 2, "desc": "门头", "src": "https://img.ljcdn.com/comm_rent/shop_front.jpg", "flag": 1, "is_main": 1},
                ],
                "upload_info": {"uploader_name": "SENSITIVE_UP"},
            },
        },
        listing_id=shop_rent_list.listing_id,
        trade_type="rental",
    )
    shop_rent_payload = sanitize_commercial_archive_payload(
        {
            "listing_id": shop_rent_list.listing_id,
            "raw_listing_id": shop_rent_list.raw_listing_id,
            "trade_type": "rental",
            "property_type": "shop",
            "del_type": 15,
            "list": as_archive_dict(shop_rent_list),
            "detail": as_archive_dict(shop_rent_detail),
        }
    )

    office_sale_list = parse_commercial_house_row(
        {
            "house_id": 88002,
            "housedel_code": int(raw_code),
            "del_type": 14,
            "city_id": 510100,
            "area": 82.48,
            "unit_price": 9457,
            "month_price": 0,
            "total_price": 780000,
            "price_unit": 1,
            "resblock_name": "天府写字楼",
            "district_id": 23009111,
            "floor_type": "高层",
            "total_floor": 30,
        },
        default_trade_type="sale",
    )
    office_sale_detail = parse_commercial_house_detail(
        {
            "housedel_code": int(raw_code),
            "del_type": 14,
            "house_info": {"resblock_name": "天府写字楼", "room_size": 82.48, "floor_type": "高层", "total_floor": 30},
        },
        {
            "errno": 0,
            "data": {
                "image_list": [
                    {"type": 1, "desc": "户型图", "src": "https://img.ljcdn.com/comm_sale/office_fp.jpg", "flag": 1, "is_main": 0},
                    {"type": 2, "desc": "办公区", "src": "https://img.ljcdn.com/comm_sale/office_desk.jpg", "flag": 1, "is_main": 1},
                ],
            },
        },
        listing_id=office_sale_list.listing_id,
        trade_type="sale",
    )
    office_sale_payload = sanitize_commercial_archive_payload(
        {
            "listing_id": office_sale_list.listing_id,
            "raw_listing_id": office_sale_list.raw_listing_id,
            "trade_type": "sale",
            "property_type": "office",
            "del_type": 14,
            "list": as_archive_dict(office_sale_list),
            "detail": as_archive_dict(office_sale_detail),
        }
    )

    comm_rent_db = _create_source_db(tmp_path / "commercial_rental.sqlite3", [(shop_rent_list.listing_id, shop_rent_payload, 1)])
    comm_sale_db = _create_source_db(tmp_path / "commercial_sale.sqlite3", [(office_sale_list.listing_id, office_sale_payload, 1)])
    vision_db = str(tmp_path / "vision.sqlite3")

    # Verify commercial floor-plan and real-photo extraction
    cr_refs = archive_vision.extract_image_refs(shop_rent_payload, "commercial_rental")
    assert [r.image_url for r in cr_refs] == ["https://img.ljcdn.com/comm_rent/shop_fp.jpg"]
    assert "商铺" in (archive_vision.extract_crm_hints(shop_rent_payload, "commercial_rental").house_usage or "")

    cr_photos = archive_photo_vision.extract_photo_refs(shop_rent_payload, "commercial_rental", max_photos=5)
    assert [(p.room_name, p.image_url) for p in cr_photos] == [
        ("门头", "https://img.ljcdn.com/comm_rent/shop_front.jpg")
    ]

    fp_bytes = b"\xff\xd8"
    fp_runner = archive_vision.ArchiveVisionRunner(
        rent_db,
        sale_db,
        vision_db,
        min_free_gib=0.0,
        downloader=lambda url: fp_bytes + url.encode("utf-8"),
        model_caller=lambda blob: (
            "户型图",
            "readable",
            ["写字楼"] if b"comm_sale" in blob else (["一楼临街门面", "商业"] if b"comm_rent" in blob else ["客厅"]),
            {"image_kind": "户型图", "readability": "readable", "labels": []},
        ),
        window_start="00:00",
        window_end="23:59",
        now=lambda: NOW,
        commercial_rental_db=comm_rent_db,
        commercial_sale_db=comm_sale_db,
    )
    fp_metrics = fp_runner.run()
    assert fp_metrics["success"] == 4
    assert fp_metrics["scanned"] == 4

    def fake_photo_model(blob: bytes, room: str) -> dict:
        if room == "门头":
            return {
                "property_type": "shop",
                "scene": "shopfront",
                "shop_is_street_level": True,
                "shop_has_glass_or_shutter": True,
                "features": ["临街门头", "玻璃门"],
            }
        if room == "办公区":
            return {
                "property_type": "office",
                "scene": "office_space",
                "office_has_workstations": True,
                "features": ["开放工位"],
            }
        return {"property_type": "residential", "scene": "living", "features": ["采光良好"]}

    photo_runner = archive_photo_vision.ArchivePhotoVisionRunner(
        rent_db,
        sale_db,
        vision_db,
        min_free_gib=0.0,
        downloader=lambda url: fp_bytes + url.encode("utf-8"),
        model_caller=fake_photo_model,
        window_start="00:00",
        window_end="23:59",
        now=lambda: NOW,
        commercial_rental_db=comm_rent_db,
        commercial_sale_db=comm_sale_db,
    )
    photo_metrics = photo_runner.run()
    assert photo_metrics["success"] == 4

    store = ArchiveVisionStore(vision_db)
    assert store.get_listing_vision("commercial_rental", "rental:shop:90002")["is_shop"] == 1
    assert store.get_listing_vision("commercial_sale", "sale:office:90002")["is_office"] == 1
    assert store.get_listing_vision("rent", raw_code)["is_shop"] is None
    assert store.get_listing_photo_vision("commercial_rental", "rental:shop:90002")["shop_is_street_level"] == 1
    assert store.get_listing_photo_vision("commercial_sale", "sale:office:90002")["office_has_workstations"] == 1
    assert store.get_listing_photo_vision("sale", raw_code)["property_type"] == "residential"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "archive_vision",
            "--commercial-rental-db",
            comm_rent_db,
            "--commercial-sale-db",
            comm_sale_db,
            "--vision-db",
            vision_db,
            "--rebuild-derived",
        ],
    )
    archive_vision.main()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "archive_photo_vision",
            "--commercial-rental-db",
            comm_rent_db,
            "--commercial-sale-db",
            comm_sale_db,
            "--vision-db",
            vision_db,
            "--rebuild-derived",
        ],
    )
    archive_photo_vision.main()
