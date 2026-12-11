"""Unit tests for expanded floor-plan features and real-photo visual pipeline."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.application.archive_photo_vision import (
    ArchivePhotoVisionRunner,
    derive_photo_observation,
    extract_photo_refs,
    rebuild_photo_derived,
)
from app.application.archive_vision import derive_labels, run_pipeline
from app.infrastructure.archive_vision_store import ArchiveVisionStore


def test_floor_plan_extended_derived_fields_and_filters(tmp_path: Path) -> None:
    d = derive_labels(
        "户型图",
        "readable",
        [
            "一层",
            "二层",
            "楼梯间",
            "衣帽间",
            "储物间A",
            "餐厅",
            "开放厨房",
            "地下室",
            "屋顶",
            "车库",
            "多功能间",
            "临街",
            "商铺",
            "卧室A",
            "阳台A",
            "阳台B",
            "入户花园",
        ],
    )
    assert d.status == "ok"
    assert d.has_walk_in_closet == 1
    assert d.has_storage_room == 1
    assert d.has_dining_room == 1
    assert d.has_open_kitchen == 1
    assert d.is_duplex == 1
    assert d.has_basement == 1
    assert d.has_rooftop == 1
    assert d.has_garage == 1
    assert d.has_multipurpose_room == 1
    assert d.is_street_facing == 1
    assert d.is_ground_shop is None
    assert d.balcony_count == 2
    assert d.garden_position == "entry"

    rental_db = tmp_path / "rental.db"
    vision_db = tmp_path / "vision.db"
    with sqlite3.connect(rental_db) as conn:
        conn.execute("CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, payload_json TEXT, is_active INTEGER DEFAULT 1)")
        payload = {"listing_id": "r-ext-1", "list": {"floor_plan_image_url": "/ext1.jpg"}}
        conn.execute("INSERT INTO listing_current VALUES ('r-ext-1', ?, 1)", (json.dumps(payload),))

    run_pipeline(
        str(rental_db),
        None,
        str(vision_db),
        downloader=lambda _: b"\xff\xd8fake",
        model_caller=lambda _: (
            "户型图",
            "readable",
            ["卧室", "衣帽间", "储物间", "开放厨房", "餐厅", "楼梯间", "一层", "二层", "阳台A", "阳台B", "入户花园"],
            {},
        ),
    )
    store = ArchiveVisionStore(str(vision_db))
    assert store.filter_listing_ids(
        "rent",
        has_walk_in_closet=1,
        has_storage_room=1,
        has_open_kitchen=1,
        has_dining_room=1,
        is_duplex=1,
        has_garden=1,
        garden_position="entry",
        min_balcony_count=2,
    ) == ["r-ext-1"]
    assert store.filter_listing_ids("rent", has_basement=1) == []


def test_extract_photo_refs_prioritizes_key_rooms() -> None:
    payload = {
        "listing_id": "r-photo-1",
        "detail": {
            "prospect": {
                "photos": [
                    {"url": "/p/other1.jpg", "room_name": "其他"},
                    {"url": "/p/living1.jpg", "room_name": "客厅"},
                    {"url": "/p/living2.jpg", "room_name": "客厅"},
                    {"url": "/p/bed1.jpg", "room_name": "卧室A"},
                    {"url": "/p/bed2.jpg", "room_name": "卧室B"},
                    {"url": "/p/kitchen1.jpg", "room_name": "厨房"},
                    {"url": "/p/bath1.jpg", "room_name": "卫生间"},
                    {"url": "/p/balc1.jpg", "room_name": "阳台"},
                ]
            }
        },
    }
    refs = extract_photo_refs(payload, "rent", max_photos=5)
    assert len(refs) == 5
    assert [r.room_name for r in refs] == ["卫生间", "厨房", "客厅", "卧室A", "阳台"]


def test_derive_photo_observation_normalizes_string_null_and_scene_gates() -> None:
    bath_raw = {
        "scene": "bathroom",
        "toilet_type": "sitting",
        "has_smart_toilet": None,
        "has_wet_dry_separation": None,
        "has_bathtub": False,
        "has_window": True,
        "kitchen_open": None,
        "stove_type": "null",
        "balcony_enclosed": "null",
        "decoration_level": "rough",
        "decoration_style": "other",
        "condition": "normal",
        "lighting": "bright",
        "floor_material": "tile",
        "ac_type": "null",
        "is_unfurnished": True,
        "features": ["坐便器", "淋浴房", "热水器"],
    }
    d_bath = derive_photo_observation(bath_raw, room_hint="卫生间")
    assert d_bath.status == "ok"
    assert d_bath.toilet_type == "sitting"
    assert d_bath.has_wet_dry_separation == 1
    assert d_bath.has_bright_bathroom == 1
    assert d_bath.has_water_heater == 1
    assert d_bath.is_unfurnished is None
    assert d_bath.ac_type is None

    squat_raw = dict(bath_raw, toilet_type="null", features=["蹲便器", "洗衣机"])
    d_squat = derive_photo_observation(squat_raw, room_hint="卫生间")
    assert d_squat.toilet_type == "squat"
    assert d_squat.has_washing_machine == 1


def test_photo_rollup_and_combined_filter(tmp_path: Path) -> None:
    rental_db = tmp_path / "rental.db"
    vision_db = tmp_path / "vision.db"
    payload = {
        "listing_id": "r-combo-1",
        "list": {"floor_plan_image_url": "/fp1.jpg"},
        "detail": {
            "prospect": {
                "photos": [
                    {"url": "/ph/bath.jpg", "room_name": "卫生间"},
                    {"url": "/ph/kitchen.jpg", "room_name": "厨房"},
                    {"url": "/ph/living.jpg", "room_name": "客厅"},
                    {"url": "/ph/balc.jpg", "room_name": "阳台"},
                ]
            }
        },
    }
    with sqlite3.connect(rental_db) as conn:
        conn.execute("CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, payload_json TEXT, is_active INTEGER DEFAULT 1)")
        conn.execute("INSERT INTO listing_current VALUES ('r-combo-1', ?, 1)", (json.dumps(payload),))

    run_pipeline(
        str(rental_db),
        None,
        str(vision_db),
        downloader=lambda _: b"\xff\xd8fp",
        model_caller=lambda _: ("户型图", "readable", ["卧室", "客厅", "阳台", "花园"], {}),
    )

    def fake_photo_model(_blob: bytes, room: str) -> dict:
        base = {
            "scene": "other",
            "toilet_type": None,
            "has_smart_toilet": None,
            "has_wet_dry_separation": None,
            "has_bathtub": None,
            "has_window": None,
            "kitchen_open": None,
            "stove_type": None,
            "balcony_enclosed": None,
            "decoration_level": None,
            "decoration_style": None,
            "condition": "normal",
            "lighting": "bright",
            "floor_material": None,
            "ac_type": None,
            "is_unfurnished": None,
            "features": [],
        }
        if room == "卫生间":
            base.update(
                scene="bathroom",
                toilet_type="sitting",
                has_smart_toilet=True,
                has_wet_dry_separation=True,
                has_window=True,
                decoration_level="rough",
                features=["坐便器", "智能马桶", "淋浴房"],
            )
        elif room == "厨房":
            base.update(
                scene="kitchen",
                kitchen_open=False,
                stove_type="gas",
                has_window=True,
                features=["燃气灶", "抽油烟机", "冰箱"],
            )
        elif room == "客厅":
            base.update(
                scene="living",
                decoration_level="fine",
                decoration_style="modern",
                floor_material="wood",
                ac_type="central",
                is_unfurnished=False,
                features=["沙发", "电视", "落地窗", "中央空调"],
            )
        elif room == "阳台":
            base.update(
                scene="balcony",
                balcony_enclosed="enclosed",
                features=["洗衣机", "阳台晾衣架", "壁挂炉"],
            )
        return base

    runner = ArchivePhotoVisionRunner(
        str(rental_db),
        None,
        str(vision_db),
        batch_size=10,
        downloader=lambda u: b"\xff\xd8" + u.encode(),
        model_caller=fake_photo_model,
    )
    metrics = runner.run(watch=False)
    assert metrics["success"] == 4
    assert metrics["error"] == 0

    store = ArchiveVisionStore(str(vision_db))
    pv = store.get_listing_photo_vision("rent", "r-combo-1")
    assert pv is not None
    assert pv["photo_status"] == "ready"
    assert pv["toilet_type"] == "sitting"
    assert pv["has_smart_toilet"] == 1
    assert pv["has_wet_dry_separation"] == 1
    assert pv["has_bright_bathroom"] == 1
    assert pv["has_bright_kitchen"] == 1
    assert pv["stove_type"] == "gas"
    assert pv["balcony_enclosed"] == "enclosed"
    assert pv["decoration_level"] == "fine"
    assert pv["decoration_style"] == "modern"
    assert pv["floor_material"] == "wood"
    assert pv["ac_type"] == "central"
    assert pv["is_unfurnished"] == 0
    assert pv["has_washing_machine"] == 1
    assert pv["has_fridge"] == 1
    assert pv["has_range_hood"] == 1
    assert pv["has_wall_boiler"] == 1
    assert pv["has_floor_to_ceiling_window"] == 1

    assert store.filter_listing_ids(
        "rent",
        has_balcony=1,
        has_garden=1,
        toilet_type="sitting",
        has_smart_toilet=1,
        has_wet_dry_separation=1,
        decoration_level="fine",
        ac_type="central",
        has_floor_to_ceiling_window=1,
    ) == ["r-combo-1"]
    assert store.filter_listing_ids("rent", toilet_type="squat") == []

    rebuild_photo_derived(str(rental_db), None, str(vision_db))
    pv2 = store.get_listing_photo_vision("rent", "r-combo-1")
    assert pv2 is not None and pv2["toilet_type"] == "sitting"


def test_floor_plan_warehouse_office_shop_and_crm_compat() -> None:
    from app.application.archive_vision import CrmHints, ImageRef, normalize_image_url, rollup_listing

    d_wh = derive_labels("户型图", "readable", ["仓库", "车间", "卸货区"])
    assert d_wh.status == "ok"
    assert d_wh.is_warehouse == 1
    assert d_wh.use_kind == "仓库"

    ref = ImageRef(biz="sale", listing_id="s-wh", source="sale_list_floor_plan", image_url=normalize_image_url("/wh.jpg"))
    lv_wh = rollup_listing([(ref, d_wh)], crm=CrmHints(house_usage="厂房仓库"))
    assert lv_wh.is_warehouse == 1
    assert lv_wh.use_kind == "仓库"
    assert lv_wh.use_conflict is None

    d_off = derive_labels("户型图", "readable", ["写字楼", "经理室", "茶水间", "会议室"])
    assert d_off.is_office == 1
    assert d_off.use_kind == "写字楼"
    lv_off = rollup_listing([(ref, d_off)], crm=CrmHints(house_usage="商业办公类"))
    assert lv_off.use_kind == "写字楼"
    assert lv_off.use_conflict is None

    d_shop = derive_labels("户型图", "readable", ["展厅", "首层", "门头"])
    assert d_shop.is_shop == 1
    assert d_shop.is_ground_shop == 1
    assert d_shop.use_kind == "商铺"
    lv_shop = rollup_listing([(ref, d_shop)], crm=CrmHints(house_usage="底商"))
    assert lv_shop.use_kind == "商铺"
    assert lv_shop.use_conflict is None


def test_photo_commercial_office_warehouse_and_anti_echo_guard(tmp_path: Path) -> None:
    echo_raw = {
        "property_type": "residential",
        "scene": "living",
        "features": ["坐便器", "淋浴房", "燃气灶", "抽油烟机", "床", "衣柜", "花园", "独立小院"],
    }
    d_echo = derive_photo_observation(echo_raw)
    assert d_echo.features == []
    assert d_echo.has_fridge is None
    assert d_echo.has_photo_garden is None

    comma_raw = {
        "property_type": "residential",
        "scene": "living",
        "features": ["沙发,电视,落地窗"],
    }
    d_comma = derive_photo_observation(comma_raw)
    assert d_comma.features == ["沙发", "电视", "落地窗"]
    assert d_comma.has_floor_to_ceiling_window == 1

    sale_db = tmp_path / "sale.db"
    vision_db = tmp_path / "vision.db"
    with sqlite3.connect(sale_db) as conn:
        conn.execute("CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, payload_json TEXT, is_active INTEGER DEFAULT 1)")
        for lid, img in [("s-shop", "/shop.jpg"), ("s-office", "/office.jpg"), ("s-wh", "/wh.jpg")]:
            p = {"listing_id": lid, "list": {"surface_image_url": img}}
            conn.execute("INSERT INTO listing_current VALUES (?, ?, 1)", (lid, json.dumps(p)))

    def fake_model(blob: bytes, _room: str) -> dict:
        if b"shop" in blob:
            return {
                "property_type": "shop",
                "scene": "shopfront",
                "shop_is_street_level": True,
                "shop_has_glass_or_shutter": True,
                "shop_has_signboard_space": True,
                "shop_suitable_catering": True,
                "features": ["卷帘门", "门头", "排烟"],
            }
        if b"office" in blob:
            return {
                "property_type": "office",
                "scene": "office_space",
                "office_layout": "open_plan",
                "office_has_workstations": True,
                "office_has_meeting_room": True,
                "office_has_ceiling_grid": True,
                "ac_type": "central",
                "features": ["工位", "会议室", "中央空调"],
            }
        return {
            "property_type": "warehouse",
            "scene": "warehouse_space",
            "warehouse_high_ceiling": True,
            "warehouse_has_shelving": True,
            "warehouse_has_roll_door": True,
            "warehouse_has_heavy_floor": True,
            "floor_material": "epoxy",
            "features": ["钢结构", "货架", "卷闸门", "环氧地坪"],
        }

    runner = ArchivePhotoVisionRunner(
        None,
        str(sale_db),
        str(vision_db),
        batch_size=10,
        downloader=lambda u: b"\xff\xd8" + u.encode(),
        model_caller=fake_model,
    )
    m = runner.run(watch=False)
    assert m["success"] == 3 and m["error"] == 0

    store = ArchiveVisionStore(str(vision_db))
    assert store.filter_listing_ids("sale", photo_property_type="shop", shop_is_street_level=1, shop_suitable_catering=1) == ["s-shop"]
    assert store.filter_listing_ids("sale", photo_property_type="office", office_layout="open_plan", office_has_workstations=1, ac_type="central") == ["s-office"]
    assert store.filter_listing_ids("sale", photo_property_type="warehouse", warehouse_high_ceiling=1, warehouse_has_roll_door=1, floor_material="epoxy") == ["s-wh"]


def test_photo_runner_outside_window_zero_network_and_preserves_history(tmp_path: Path) -> None:
    import threading
    import time
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.application import archive_dashboard as dashboard

    sh = ZoneInfo("Asia/Shanghai")
    sale_db = tmp_path / "sale.db"
    vision_db = tmp_path / "vision.db"
    with sqlite3.connect(sale_db) as conn:
        conn.execute("CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, payload_json TEXT, is_active INTEGER DEFAULT 1)")
        conn.execute(
            "INSERT INTO listing_current VALUES ('s-1', ?, 1)",
            (json.dumps({"listing_id": "s-1", "list": {"surface_image_url": "/s1.jpg"}}),),
        )

    downloads: list[str] = []
    model_calls: list[bytes] = []

    def down(url: str) -> bytes:
        downloads.append(url)
        return b"\xff\xd8" + url.encode()

    def mod(blob: bytes, _room: str) -> dict:
        model_calls.append(blob)
        return {"property_type": "residential", "scene": "living", "features": ["落地窗"]}

    # 1. Outside window with missing vision_db: 0 network calls, DB not created
    outside_now = datetime(2026, 11, 26, 21, 0, 0, tzinfo=sh)
    out_runner = ArchivePhotoVisionRunner(
        None, str(sale_db), str(vision_db),
        batch_size=5, min_free_gib=0.0, min_request_interval=0.0,
        downloader=down, model_caller=mod,
        window_start="09:00", window_end="21:00",
        now=lambda: outside_now,
    )
    out_metrics = out_runner.run(watch=False)
    assert out_metrics["status"] == "outside_window"
    assert out_metrics["attempted"] == 0
    assert out_metrics["within_window"] is False
    assert downloads == [] and model_calls == []
    assert not vision_db.exists()
    assert (tmp_path / "vision.db.photo.status.json").exists()

    # 2. Inside window populates DB and last_success_at
    inside_now = datetime(2026, 11, 26, 9, 0, 0, tzinfo=sh)
    in_runner = ArchivePhotoVisionRunner(
        None, str(sale_db), str(vision_db),
        batch_size=5, min_free_gib=0.0, min_request_interval=0.0,
        downloader=down, model_caller=mod,
        window_start="09:00", window_end="21:00",
        now=lambda: inside_now,
    )
    in_metrics = in_runner.run(watch=False)
    assert in_metrics["status"] == "ok" and in_metrics["attempted"] == 1
    assert in_metrics["within_window"] is True
    hb_before = json.loads(ArchiveVisionStore(str(vision_db)).get_meta("photo_dashboard:heartbeat"))
    saved_success = hb_before["last_success_at"]
    assert saved_success is not None

    # 3. Watch mode outside window emits outside_window, preserves last_success_at, and stops promptly on stop_event
    watch_runner = ArchivePhotoVisionRunner(
        None, str(sale_db), str(vision_db),
        batch_size=5, poll_interval=60.0, min_free_gib=0.0, min_request_interval=0.0,
        downloader=down, model_caller=mod,
        window_start="09:00", window_end="21:00",
        now=lambda: outside_now,
    )
    thread = threading.Thread(target=watch_runner.run, kwargs={"watch": True}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 3.0
        st = None
        while time.monotonic() < deadline:
            st = dashboard.vision_status(str(vision_db), {"sale": str(sale_db)})
            if st["photo_vision"]["worker_state"] == "outside_window":
                break
            time.sleep(0.02)
        assert st is not None and st["photo_vision"]["worker_state"] == "outside_window"
        assert st["photo_vision"]["runtime"]["window_start"] == "09:00"
        assert st["photo_vision"]["runtime"]["window_end"] == "21:00"
        assert st["photo_vision"]["runtime"]["within_window"] is False
        assert st["photo_vision"]["heartbeat"]["last_success_at"] == saved_success
        assert len(downloads) == 1 and len(model_calls) == 1
    finally:
        watch_runner._stop_event.set()
        thread.join(timeout=2.0)
        assert not thread.is_alive()


def test_photo_cli_window_env_fallback_outside_window(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys
    from datetime import datetime
    from zoneinfo import ZoneInfo

    sh = ZoneInfo("Asia/Shanghai")
    now_sh = datetime.now(sh)
    bad_hour = (now_sh.hour + 12) % 24
    sale_db = tmp_path / "sale.db"
    vision_db = tmp_path / "vision.db"
    with sqlite3.connect(sale_db) as conn:
        conn.execute("CREATE TABLE listing_current (listing_id TEXT PRIMARY KEY, payload_json TEXT, is_active INTEGER DEFAULT 1)")
        conn.execute("INSERT INTO listing_current VALUES ('s-1', '{}', 1)")

    env = os.environ.copy()
    env["VISION_WINDOW_START"] = f"{bad_hour:02d}:00"
    env["VISION_WINDOW_END"] = f"{bad_hour:02d}:05"
    p = subprocess.run(
        [
            sys.executable, "-m", "app.application.archive_photo_vision",
            "--sale-db", str(sale_db), "--vision-db", str(vision_db),
            "--backfill", "--min-free-gib", "0",
        ],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["status"] == "outside_window"
    assert out["attempted"] == 0
    assert not vision_db.exists()
