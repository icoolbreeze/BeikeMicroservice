"""Offline real-photo visual feature pipeline for Beike crm_connector archives.

Distinguishes property types (residential, apartment, shop, office, warehouse,
parking) and extracts visual attributes not present on floor plans or in CRM:
- Commercial / Shop: street-level storefront, glass/shutter front, signboard space, catering exhaust/stove
- Office: open-plan vs partitioned vs bare, workstations, meeting room, office ceiling grid
- Warehouse / Factory: high ceiling / steel truss, shelving, large roll door, industrial floor
- Residential: toilet type (sitting vs squat), smart toilet, wet/dry separation, bright bath/kitchen,
  decoration level & style, condition, lighting, floor material, AC type, appliances, windows, garden/terrace.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from app.application.archive_telemetry import WorkerTelemetry, new_model_stats
from app.application.archive_vision import (
    MODEL_ID,
    PERMANENT_ERROR_CODES,
    PERMANENT_ERROR_COOLDOWN_SECONDS,
    TRANSIENT_ERROR_COOLDOWN_SECONDS,
    ArchiveVisionLock,
    _ImageProcessingError,
    _advance_source_cursor,
    _download_image_checked,
    _finish_or_refill_source_page,
    _payload,
    _preflight_source_db,
    _prepare_scan_state,
    _reconcile_vision_page,
    _source_active_ids,
    _source_rows,
    default_download_image,
    image_set_fingerprint,
    is_placeholder_floor_plan_url,
    normalize_image_url,
)
from app.application.archive_vision_backend import (
    MOMA_MODEL_ID,
    NIM_MODEL_ID,
    active_model_id_for,
    call_vision_chat_completion,
    clear_last_response_model,
    consume_last_response_model,
    resolve_vision_provider,
    resolve_vision_window,
    validate_provider_credentials,
    within_work_window,
)
from app.infrastructure.archive_vision_store import ArchiveVisionStore

logger = logging.getLogger(__name__)

PHOTO_PROMPT_VERSION = "archive-photo-features-v2"
PHOTO_SCHEMA_VERSION = "1.0"
PHOTO_RULES_VERSION = "2026-11-26-p2"

PHOTO_PROMPT_TEXT = (
    "你是房产实拍图结构化分析器。只输出一个严格JSON对象，不要markdown代码块或多余说明。\n"
    "严格基于图片中肉眼清晰可见的内容判断；未拍到、看不清或不适用本场景的字段一律填null，禁止猜测或编造。\n"
    "必须包含以下键：\n"
    "{\n"
    '  "property_type": "residential|apartment|shop|office|warehouse|parking|unknown",\n'
    '  "scene": "bathroom|kitchen|living|bedroom|balcony|shopfront|shop_interior|office_space|warehouse_space|parking_space|exterior|floor_plan|other",\n'
    '  "toilet_type": "null|sitting|squat|both",\n'
    '  "has_smart_toilet": null/true/false,\n'
    '  "has_wet_dry_separation": null/true/false,\n'
    '  "has_bathtub": null/true/false,\n'
    '  "has_window": null/true/false,\n'
    '  "kitchen_open": null/true/false,\n'
    '  "stove_type": "null|gas|induction",\n'
    '  "balcony_enclosed": "null|enclosed|open",\n'
    '  "shop_is_street_level": null/true/false,\n'
    '  "shop_has_glass_or_shutter": null/true/false,\n'
    '  "shop_has_signboard_space": null/true/false,\n'
    '  "shop_suitable_catering": null/true/false,\n'
    '  "office_layout": "null|open_plan|partitioned|bare",\n'
    '  "office_has_workstations": null/true/false,\n'
    '  "office_has_meeting_room": null/true/false,\n'
    '  "office_has_ceiling_grid": null/true/false,\n'
    '  "warehouse_high_ceiling": null/true/false,\n'
    '  "warehouse_has_shelving": null/true/false,\n'
    '  "warehouse_has_roll_door": null/true/false,\n'
    '  "warehouse_has_heavy_floor": null/true/false,\n'
    '  "decoration_level": "null|rough|simple|fine|luxury",\n'
    '  "decoration_style": "null|modern|nordic|chinese|cream|vintage|industrial|other",\n'
    '  "condition": "null|new_clean|normal|aged_worn",\n'
    '  "lighting": "null|bright|normal|dim",\n'
    '  "floor_material": "null|wood|tile|cement|epoxy",\n'
    '  "ac_type": "null|wall|standing|central",\n'
    '  "is_unfurnished": null/true/false,\n'
    '  "features": []\n'
    "}\n"
    "规则：\n"
    "1. property_type：普通居住选residential，酒店式/LOFT公寓选apartment，临街门面/底商/餐饮店/展厅选shop，写字楼/办公室/工位区选office，仓库/库房/厂房/车间选warehouse，车位/车库选parking，无法判断选unknown。\n"
    "2. 仅填写与当前场景对应的字段，其余一律填null（例如非卫生间图toilet_type填null，非商铺图shop_*填null，非办公图office_*填null，非仓库厂房图warehouse_*填null，画面没拍到空调ac_type填null）。\n"
    "3. features：最多8个简短中文词，仅写画面里实际看到的物体或设施（每个数组元素只能是一个词，禁止用逗号把多词拼在一个字符串里）。"
)

_REQUIRED_PHOTO_KEYS = frozenset({"property_type", "scene", "features"})

_VALID_PROPERTY_TYPES = frozenset({"residential", "apartment", "shop", "office", "warehouse", "parking", "unknown"})
_VALID_SCENES = frozenset(
    {
        "bathroom",
        "kitchen",
        "living",
        "bedroom",
        "balcony",
        "shopfront",
        "shop_interior",
        "office_space",
        "warehouse_space",
        "parking_space",
        "exterior",
        "floor_plan",
        "other",
    }
)
_VALID_TOILET = frozenset({"sitting", "squat", "both"})
_VALID_STOVE = frozenset({"gas", "induction"})
_VALID_BALCONY_ENCLOSED = frozenset({"enclosed", "open"})
_VALID_OFFICE_LAYOUT = frozenset({"open_plan", "partitioned", "bare"})
_VALID_DECOR_LEVEL = frozenset({"rough", "simple", "fine", "luxury"})
_VALID_DECOR_STYLE = frozenset({"modern", "nordic", "chinese", "cream", "vintage", "industrial", "other"})
_VALID_CONDITION = frozenset({"new_clean", "normal", "aged_worn"})
_VALID_LIGHTING = frozenset({"bright", "normal", "dim"})
_VALID_FLOOR = frozenset({"wood", "tile", "cement", "epoxy"})
_VALID_AC = frozenset({"wall", "standing", "central"})

_PHOTO_SEMAPHORE = threading.Semaphore(2)
_PHOTO_RATE_LOCK = threading.Lock()
_PHOTO_LAST_REQUEST = 0.0


@dataclass(frozen=True)
class PhotoRef:
    biz: str
    listing_id: str
    room_name: str
    source: str
    image_url: str


@dataclass(frozen=True)
class DerivedPhoto:
    property_type: str
    scene: str
    status: str
    shop_is_street_level: int | None = None
    shop_has_glass_or_shutter: int | None = None
    shop_has_signboard_space: int | None = None
    shop_suitable_catering: int | None = None
    office_layout: str | None = None
    office_has_workstations: int | None = None
    office_has_meeting_room: int | None = None
    office_has_ceiling_grid: int | None = None
    warehouse_high_ceiling: int | None = None
    warehouse_has_shelving: int | None = None
    warehouse_has_roll_door: int | None = None
    warehouse_has_heavy_floor: int | None = None
    toilet_type: str | None = None
    has_smart_toilet: int | None = None
    has_wet_dry_separation: int | None = None
    has_bathtub: int | None = None
    has_bright_bathroom: int | None = None
    has_bright_kitchen: int | None = None
    kitchen_open: int | None = None
    stove_type: str | None = None
    balcony_enclosed: str | None = None
    decoration_level: str | None = None
    decoration_style: str | None = None
    condition: str | None = None
    lighting: str | None = None
    floor_material: str | None = None
    ac_type: str | None = None
    is_unfurnished: int | None = None
    has_washing_machine: int | None = None
    has_fridge: int | None = None
    has_range_hood: int | None = None
    has_water_heater: int | None = None
    has_wall_boiler: int | None = None
    has_floor_to_ceiling_window: int | None = None
    has_bay_window: int | None = None
    has_photo_garden: int | None = None
    has_photo_terrace: int | None = None
    has_laundry_setup: int | None = None
    has_sofa: int | None = None
    has_tv: int | None = None
    has_bed: int | None = None
    has_wardrobe: int | None = None
    has_desk: int | None = None
    features: list[str] = ()  # type: ignore[assignment]


@dataclass(frozen=True)
class ListingPhotoVision:
    biz: str
    listing_id: str
    photo_status: str
    photo_count: int = 0
    analyzed_photo_count: int = 0
    property_type: str | None = None
    shop_is_street_level: int | None = None
    shop_has_glass_or_shutter: int | None = None
    shop_has_signboard_space: int | None = None
    shop_suitable_catering: int | None = None
    office_layout: str | None = None
    office_has_workstations: int | None = None
    office_has_meeting_room: int | None = None
    office_has_ceiling_grid: int | None = None
    warehouse_high_ceiling: int | None = None
    warehouse_has_shelving: int | None = None
    warehouse_has_roll_door: int | None = None
    warehouse_has_heavy_floor: int | None = None
    toilet_type: str | None = None
    has_smart_toilet: int | None = None
    has_wet_dry_separation: int | None = None
    has_bathtub: int | None = None
    has_bright_bathroom: int | None = None
    has_bright_kitchen: int | None = None
    kitchen_open: int | None = None
    stove_type: str | None = None
    balcony_enclosed: str | None = None
    decoration_level: str | None = None
    decoration_style: str | None = None
    condition: str | None = None
    lighting: str | None = None
    floor_material: str | None = None
    ac_type: str | None = None
    is_unfurnished: int | None = None
    has_washing_machine: int | None = None
    has_fridge: int | None = None
    has_range_hood: int | None = None
    has_water_heater: int | None = None
    has_wall_boiler: int | None = None
    has_floor_to_ceiling_window: int | None = None
    has_bay_window: int | None = None
    has_photo_garden: int | None = None
    has_photo_terrace: int | None = None
    has_laundry_setup: int | None = None
    has_sofa: int | None = None
    has_tv: int | None = None
    has_bed: int | None = None
    has_wardrobe: int | None = None
    has_desk: int | None = None
    features_json: str | None = None
    image_set_sha256: str | None = None
    model_id: str | None = None
    prompt_version: str | None = None
    labeled_at: str | None = None
    schema_version: str | None = None
    rules_version: str | None = None


def _norm_enum(val: Any, allowed: frozenset[str]) -> str | None:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip().lower()
    if not s or s in ("null", "none", "unknown", "n/a"):
        return None
    return s if s in allowed else None


def _norm_bool(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return 1 if val else 0
    if isinstance(val, (int, float)) and val in (0, 1):
        return int(val)
    s = str(val).strip().lower()
    if s in ("true", "1", "yes"):
        return 1
    if s in ("false", "0", "no"):
        return 0
    return None


def _room_bucket(room_name: str) -> str:
    rn = (room_name or "").strip()
    if any(k in rn for k in ("卫生间", "洗手间", "淋浴", "卫")):
        return "bathroom"
    if "厨房" in rn:
        return "kitchen"
    if any(k in rn for k in ("客厅", "餐厅")):
        return "living"
    if any(k in rn for k in ("卧室", "主卧", "次卧", "房间")):
        return "bedroom"
    if any(k in rn for k in ("阳台", "花园", "院子", "露台")):
        return "balcony"
    if any(k in rn for k in ("商铺", "门面", "店铺", "门头", "铺面", "营业厅", "展厅")):
        return "shopfront"
    if any(k in rn for k in ("办公", "写字楼", "工位", "会议室", "前台")):
        return "office_space"
    if any(k in rn for k in ("仓库", "库房", "厂房", "车间", "仓储")):
        return "warehouse_space"
    if any(k in rn for k in ("车位", "车库")):
        return "parking_space"
    return "other"


def _sanitize_features(raw_feats: Any) -> list[str]:
    """Split comma-joined tokens and guard against prompt-echo hallucination lists."""
    if not isinstance(raw_feats, list):
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for item in raw_feats:
        if not isinstance(item, str):
            continue
        for part in re.split(r"[,，、;；/|]+", item):
            t = part.strip()
            if t and len(t) <= 20 and t not in seen:
                seen.add(t)
                tokens.append(t)
    # Guard against VLM echoing an entire multi-room vocabulary list on a single image
    if len(tokens) > 14:
        return []
    joined = " ".join(tokens)
    contradictory_groups = sum(
        1
        for group in (
            ("坐便器", "蹲便器", "淋浴房"),
            ("燃气灶", "抽油烟机"),
            ("床", "衣柜"),
            ("独立小院", "花园"),
        )
        if any(k in joined for k in group)
    )
    if contradictory_groups >= 3:
        return []
    return tokens


def extract_photo_refs(payload: dict, biz: str, *, max_photos: int = 5) -> list[PhotoRef]:
    """Select representative real photos prioritizing high-value rooms and commercial facades."""
    if not isinstance(payload, dict) or max_photos <= 0:
        return []
    listing_id = str(
        payload.get("listing_id")
        or payload.get("listingId")
        or payload.get("del_code")
        or payload.get("delCode")
        or payload.get("house_del_code")
        or payload.get("houseDelCode")
        or payload.get("id")
        or ""
    )
    list_data = payload.get("list") if isinstance(payload.get("list"), dict) else payload
    detail_data = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}

    candidates: list[PhotoRef] = []
    seen_urls: set[str] = set()

    def add_candidate(raw_url: Any, room_name: str, source: str) -> None:
        if not raw_url:
            return
        norm = normalize_image_url(str(raw_url))
        if not norm or norm in seen_urls or is_placeholder_floor_plan_url(norm):
            return
        seen_urls.add(norm)
        candidates.append(
            PhotoRef(biz=biz, listing_id=listing_id, room_name=room_name or "其他", source=source, image_url=norm)
        )

    if biz == "rent":
        prospect = detail_data.get("prospect") if isinstance(detail_data.get("prospect"), dict) else {}
        photos = prospect.get("photos") or []
        if isinstance(photos, (list, tuple)):
            for item in photos:
                if isinstance(item, dict):
                    add_candidate(item.get("url"), str(item.get("room_name") or "").strip(), "prospect_photo")
                elif isinstance(item, str):
                    add_candidate(item, "其他", "prospect_photo")
        if not candidates:
            title_url = list_data.get("title_image_url") or list_data.get("titleImageUrl")
            if title_url:
                add_candidate(title_url, "封面", "list_title_photo")
    elif biz == "sale":
        surface_url = list_data.get("surface_image_url") or list_data.get("surfaceImageUrl")
        if surface_url:
            add_candidate(surface_url, "封面", "sale_surface_photo")
    elif biz in ("commercial_rental", "commercial_sale"):
        head = detail_data.get("head") if isinstance(detail_data.get("head"), dict) else {}
        prospect = detail_data.get("prospect") if isinstance(detail_data.get("prospect"), dict) else {}
        fp_urls: set[str] = set()
        for container in (detail_data, prospect, head, list_data):
            if not container:
                continue
            for key in ("floor_plan_image_url", "floorPlanImage"):
                raw_fp = container.get(key)
                if raw_fp:
                    fp_norm = normalize_image_url(str(raw_fp))
                    if fp_norm:
                        fp_urls.add(fp_norm)
            for key in ("floor_plan_images", "floorPlanImages"):
                for fp_item in container.get(key) or []:
                    fp_raw = fp_item.get("src") or fp_item.get("url") if isinstance(fp_item, dict) else fp_item
                    if fp_raw:
                        fp_norm = normalize_image_url(str(fp_raw))
                        if fp_norm:
                            fp_urls.add(fp_norm)
        for container, source_name in (
            (detail_data, f"{biz}_detail_photo"),
            (prospect, f"{biz}_detail_photo"),
            (head, f"{biz}_detail_photo"),
            (list_data, f"{biz}_list_photo"),
        ):
            if not container:
                continue
            for key in ("photos", "real_photos", "realPhotos", "image_list"):
                items = container.get(key) or []
                if not isinstance(items, (list, tuple)):
                    continue
                for item in items:
                    if isinstance(item, dict):
                        kind = str(item.get("kind") or "").strip().lower()
                        room = str(item.get("room_name") or item.get("desc") or item.get("name") or "").strip()
                        if kind == "floor_plan" or "户型图" in room or room in ("户型", "平面图"):
                            continue
                        raw_url = item.get("src") or item.get("url") or item.get("imageUrl") or item.get("imgUrl")
                        add_candidate(raw_url, room, source_name)
                    elif isinstance(item, str):
                        add_candidate(item, "其他", source_name)
        if not candidates:
            for container, key in (
                (detail_data, "title_image_url"),
                (detail_data, "titleImageUrl"),
                (list_data, "title_image_url"),
                (list_data, "titleImageUrl"),
                (list_data, "surface_image_url"),
                (list_data, "surfaceImageUrl"),
            ):
                raw_url = container.get(key)
                if raw_url:
                    norm_url = normalize_image_url(str(raw_url))
                    if norm_url and norm_url not in fp_urls:
                        add_candidate(raw_url, "封面", f"{biz}_title_photo")
                        break

    if len(candidates) <= max_photos:
        return candidates

    priority_order = ("bathroom", "kitchen", "living", "bedroom", "balcony", "shopfront", "office_space", "warehouse_space")
    selected: list[PhotoRef] = []
    used_urls: set[str] = set()
    for bucket in priority_order:
        for ref in candidates:
            if len(selected) >= max_photos:
                break
            if ref.image_url not in used_urls and _room_bucket(ref.room_name) == bucket:
                selected.append(ref)
                used_urls.add(ref.image_url)
                break
    for ref in candidates:
        if len(selected) >= max_photos:
            break
        if ref.image_url not in used_urls:
            selected.append(ref)
            used_urls.add(ref.image_url)
    return selected


def derive_photo_observation(parsed: dict[str, Any], room_hint: str = "") -> DerivedPhoto:
    """Apply scene-gating, anti-hallucination filtering, and feature cross-reinforcement."""
    if not isinstance(parsed, dict):
        return DerivedPhoto(property_type="unknown", scene="other", status="miss", features=[])

    raw_scene = _norm_enum(parsed.get("scene"), _VALID_SCENES) or "other"
    if raw_scene == "floor_plan":
        return DerivedPhoto(property_type="unknown", scene="floor_plan", status="miss", features=[])

    hint_bucket = _room_bucket(room_hint)
    scene = raw_scene
    if scene == "other" and hint_bucket != "other":
        scene = hint_bucket

    features = _sanitize_features(parsed.get("features"))
    feat_text = " ".join(features)

    def has_any_feat(*keywords: str) -> bool:
        return any(k in feat_text for k in keywords)

    # Property type determination with scene & feature consistency
    property_type = _norm_enum(parsed.get("property_type"), _VALID_PROPERTY_TYPES) or "unknown"
    if property_type == "unknown":
        if scene in ("shopfront", "shop_interior") or has_any_feat("门头", "招牌", "收银台", "货架展示", "橱窗"):
            property_type = "shop"
        elif scene == "office_space" or has_any_feat("工位", "办公桌", "会议室", "前台", "矿棉板"):
            property_type = "office"
        elif scene == "warehouse_space" or has_any_feat("仓库", "厂房", "货架", "钢结构", "叉车", "托盘"):
            property_type = "warehouse"
        elif scene == "parking_space" or has_any_feat("车位", "地库", "停车位", "车位线"):
            property_type = "parking"
        elif scene in ("bathroom", "kitchen", "living", "bedroom", "balcony"):
            property_type = "residential"

    # Commercial / Shop fields
    shop_is_street_level = None
    shop_has_glass_or_shutter = None
    shop_has_signboard_space = None
    shop_suitable_catering = None
    if property_type == "shop" or scene in ("shopfront", "shop_interior"):
        shop_is_street_level = _norm_bool(parsed.get("shop_is_street_level"))
        shop_has_glass_or_shutter = _norm_bool(parsed.get("shop_has_glass_or_shutter"))
        if has_any_feat("卷帘门", "卷闸门", "玻璃门", "橱窗", "落地玻璃"):
            shop_has_glass_or_shutter = 1
        shop_has_signboard_space = _norm_bool(parsed.get("shop_has_signboard_space"))
        if has_any_feat("门头", "招牌", "灯箱"):
            shop_has_signboard_space = 1
        shop_suitable_catering = _norm_bool(parsed.get("shop_suitable_catering"))
        if has_any_feat("排烟", "烟道", "商用灶", "后厨"):
            shop_suitable_catering = 1

    # Office fields
    office_layout = None
    office_has_workstations = None
    office_has_meeting_room = None
    office_has_ceiling_grid = None
    if property_type == "office" or scene == "office_space":
        office_layout = _norm_enum(parsed.get("office_layout"), _VALID_OFFICE_LAYOUT)
        office_has_workstations = _norm_bool(parsed.get("office_has_workstations"))
        if has_any_feat("工位", "办公桌", "办公椅"):
            office_has_workstations = 1
        office_has_meeting_room = _norm_bool(parsed.get("office_has_meeting_room"))
        if has_any_feat("会议室", "会议桌", "洽谈室"):
            office_has_meeting_room = 1
        office_has_ceiling_grid = _norm_bool(parsed.get("office_has_ceiling_grid"))
        if has_any_feat("格栅吊顶", "矿棉板", "铝扣板", "裸顶"):
            office_has_ceiling_grid = 1

    # Warehouse / Factory fields
    warehouse_high_ceiling = None
    warehouse_has_shelving = None
    warehouse_has_roll_door = None
    warehouse_has_heavy_floor = None
    if property_type == "warehouse" or scene == "warehouse_space":
        warehouse_high_ceiling = _norm_bool(parsed.get("warehouse_high_ceiling"))
        if has_any_feat("挑高", "钢结构", "厂房顶", "行车"):
            warehouse_high_ceiling = 1
        warehouse_has_shelving = _norm_bool(parsed.get("warehouse_has_shelving"))
        if has_any_feat("货架", "重型货架", "托盘", "栈板"):
            warehouse_has_shelving = 1
        warehouse_has_roll_door = _norm_bool(parsed.get("warehouse_has_roll_door"))
        if has_any_feat("卷闸门", "卷帘门", "装卸门", "大铁门"):
            warehouse_has_roll_door = 1
        warehouse_has_heavy_floor = _norm_bool(parsed.get("warehouse_has_heavy_floor"))
        if has_any_feat("环氧地坪", "混凝土地坪", "金刚砂", "水泥地坪"):
            warehouse_has_heavy_floor = 1

    # Bathroom fields
    toilet_type = None
    has_smart_toilet = None
    has_wet_dry = None
    has_bathtub = None
    has_bright_bathroom = None
    if scene == "bathroom":
        toilet_type = _norm_enum(parsed.get("toilet_type"), _VALID_TOILET)
        has_sitting_kw = has_any_feat("坐便器", "马桶")
        has_squat_kw = has_any_feat("蹲便器", "蹲坑", "蹲便")
        if has_sitting_kw and has_squat_kw:
            toilet_type = "both"
        elif toilet_type is None:
            if has_sitting_kw:
                toilet_type = "sitting"
            elif has_squat_kw:
                toilet_type = "squat"
        has_smart_toilet = _norm_bool(parsed.get("has_smart_toilet"))
        if has_any_feat("智能马桶", "智能坐便"):
            has_smart_toilet = 1
            if toilet_type is None:
                toilet_type = "sitting"
        has_wet_dry = _norm_bool(parsed.get("has_wet_dry_separation"))
        if has_any_feat("淋浴房", "玻璃隔断", "干湿分离"):
            has_wet_dry = 1
        has_bathtub = _norm_bool(parsed.get("has_bathtub"))
        if has_any_feat("浴缸"):
            has_bathtub = 1
        has_bright_bathroom = _norm_bool(parsed.get("has_window"))

    # Kitchen fields
    kitchen_open = None
    stove_type = None
    has_bright_kitchen = None
    if scene == "kitchen":
        kitchen_open = _norm_bool(parsed.get("kitchen_open"))
        if has_any_feat("开放式厨房", "开放厨房"):
            kitchen_open = 1
        stove_type = _norm_enum(parsed.get("stove_type"), _VALID_STOVE)
        if stove_type is None:
            if has_any_feat("燃气灶", "煤气灶"):
                stove_type = "gas"
            elif has_any_feat("电磁炉"):
                stove_type = "induction"
        has_bright_kitchen = _norm_bool(parsed.get("has_window"))

    # Balcony fields
    balcony_enclosed = None
    if scene == "balcony":
        balcony_enclosed = _norm_enum(parsed.get("balcony_enclosed"), _VALID_BALCONY_ENCLOSED)

    decoration_level = _norm_enum(parsed.get("decoration_level"), _VALID_DECOR_LEVEL)
    decoration_style = _norm_enum(parsed.get("decoration_style"), _VALID_DECOR_STYLE)
    condition = _norm_enum(parsed.get("condition"), _VALID_CONDITION)
    lighting = _norm_enum(parsed.get("lighting"), _VALID_LIGHTING)
    floor_material = _norm_enum(parsed.get("floor_material"), _VALID_FLOOR)
    is_unfurnished = (
        _norm_bool(parsed.get("is_unfurnished"))
        if scene in ("living", "bedroom", "office_space", "shop_interior")
        else None
    )

    ac_type = _norm_enum(parsed.get("ac_type"), _VALID_AC)
    if ac_type is None:
        if has_any_feat("中央空调"):
            ac_type = "central"
        elif has_any_feat("立式空调", "柜机"):
            ac_type = "standing"
        elif has_any_feat("空调", "挂机"):
            ac_type = "wall"

    has_washing_machine = 1 if has_any_feat("洗衣机") else None
    has_fridge = 1 if has_any_feat("冰箱") else None
    has_range_hood = 1 if has_any_feat("抽油烟机", "油烟机") else None
    has_water_heater = 1 if has_any_feat("热水器") else None
    has_wall_boiler = 1 if has_any_feat("壁挂炉") else None
    has_floor_to_ceiling_window = 1 if has_any_feat("落地窗", "落地玻璃") else None
    has_bay_window = 1 if has_any_feat("飘窗") else None
    has_photo_garden = 1 if has_any_feat("花园", "独立小院", "小院", "庭院", "院子") else None
    has_photo_terrace = 1 if has_any_feat("露台") else None
    has_laundry_setup = 1 if has_any_feat("阳台晾衣架", "晾衣架", "晾衣绳", "洗衣池") else None
    has_sofa = 1 if has_any_feat("沙发") else None
    has_tv = 1 if has_any_feat("电视") else None
    has_bed = 1 if any(f in ("床", "双人床", "单人床", "大床", "上下铺") for f in features) else None
    has_wardrobe = 1 if has_any_feat("衣柜") else None
    has_desk = 1 if has_any_feat("书桌", "办公桌") else None

    has_any_signal = (
        property_type != "unknown"
        or any(
            v is not None
            for v in (
                shop_is_street_level,
                shop_has_glass_or_shutter,
                shop_has_signboard_space,
                shop_suitable_catering,
                office_layout,
                office_has_workstations,
                office_has_meeting_room,
                office_has_ceiling_grid,
                warehouse_high_ceiling,
                warehouse_has_shelving,
                warehouse_has_roll_door,
                warehouse_has_heavy_floor,
                toilet_type,
                has_smart_toilet,
                has_wet_dry,
                has_bathtub,
                has_bright_bathroom,
                has_bright_kitchen,
                kitchen_open,
                stove_type,
                balcony_enclosed,
                decoration_level,
                condition,
                lighting,
                floor_material,
                ac_type,
                is_unfurnished,
                has_washing_machine,
                has_fridge,
                has_range_hood,
                has_water_heater,
                has_wall_boiler,
                has_floor_to_ceiling_window,
                has_bay_window,
                has_photo_garden,
                has_photo_terrace,
            )
        )
        or bool(features)
    )

    return DerivedPhoto(
        property_type=property_type,
        scene=scene,
        status="ok" if has_any_signal else "miss",
        shop_is_street_level=shop_is_street_level,
        shop_has_glass_or_shutter=shop_has_glass_or_shutter,
        shop_has_signboard_space=shop_has_signboard_space,
        shop_suitable_catering=shop_suitable_catering,
        office_layout=office_layout,
        office_has_workstations=office_has_workstations,
        office_has_meeting_room=office_has_meeting_room,
        office_has_ceiling_grid=office_has_ceiling_grid,
        warehouse_high_ceiling=warehouse_high_ceiling,
        warehouse_has_shelving=warehouse_has_shelving,
        warehouse_has_roll_door=warehouse_has_roll_door,
        warehouse_has_heavy_floor=warehouse_has_heavy_floor,
        toilet_type=toilet_type,
        has_smart_toilet=has_smart_toilet,
        has_wet_dry_separation=has_wet_dry,
        has_bathtub=has_bathtub,
        has_bright_bathroom=has_bright_bathroom,
        has_bright_kitchen=has_bright_kitchen,
        kitchen_open=kitchen_open,
        stove_type=stove_type,
        balcony_enclosed=balcony_enclosed,
        decoration_level=decoration_level,
        decoration_style=decoration_style,
        condition=condition,
        lighting=lighting,
        floor_material=floor_material,
        ac_type=ac_type,
        is_unfurnished=is_unfurnished,
        has_washing_machine=has_washing_machine,
        has_fridge=has_fridge,
        has_range_hood=has_range_hood,
        has_water_heater=has_water_heater,
        has_wall_boiler=has_wall_boiler,
        has_floor_to_ceiling_window=has_floor_to_ceiling_window,
        has_bay_window=has_bay_window,
        has_photo_garden=has_photo_garden,
        has_photo_terrace=has_photo_terrace,
        has_laundry_setup=has_laundry_setup,
        has_sofa=has_sofa,
        has_tv=has_tv,
        has_bed=has_bed,
        has_wardrobe=has_wardrobe,
        has_desk=has_desk,
        features=features,
    )


def _active_photo_model_id() -> str:
    return active_model_id_for(MODEL_ID)


def rollup_listing_photos(
    refs_and_derived: list[tuple[PhotoRef, DerivedPhoto]],
    *,
    biz: str = "",
    listing_id: str = "",
    model_id: str | None = None,
) -> ListingPhotoVision:
    resolved_model_id = model_id or _active_photo_model_id()
    if not refs_and_derived:
        return ListingPhotoVision(
            biz=biz,
            listing_id=listing_id,
            photo_status="absent",
            photo_count=0,
            analyzed_photo_count=0,
            image_set_sha256=image_set_fingerprint([]),
            model_id=resolved_model_id,
            prompt_version=PHOTO_PROMPT_VERSION,
            labeled_at=datetime.now(UTC).isoformat(),
            schema_version=PHOTO_SCHEMA_VERSION,
            rules_version=PHOTO_RULES_VERSION,
        )

    biz = biz or refs_and_derived[0][0].biz
    listing_id = listing_id or refs_and_derived[0][0].listing_id
    urls = [r.image_url for r, _ in refs_and_derived]
    ok_items = [d for _, d in refs_and_derived if d.status == "ok"]
    err_count = sum(1 for _, d in refs_and_derived if d.status == "error")
    miss_count = sum(1 for _, d in refs_and_derived if d.status == "miss")

    if not ok_items:
        st = "error" if err_count == len(refs_and_derived) else ("miss" if miss_count > 0 else "error")
        return ListingPhotoVision(
            biz=biz,
            listing_id=listing_id,
            photo_status=st,
            photo_count=len(refs_and_derived),
            analyzed_photo_count=0,
            image_set_sha256=image_set_fingerprint(urls),
            model_id=resolved_model_id,
            prompt_version=PHOTO_PROMPT_VERSION,
            labeled_at=datetime.now(UTC).isoformat(),
            schema_version=PHOTO_SCHEMA_VERSION,
            rules_version=PHOTO_RULES_VERSION,
        )

    def any_pos(attr: str) -> int | None:
        vals = [getattr(d, attr) for d in ok_items if getattr(d, attr) is not None]
        if any(v == 1 for v in vals):
            return 1
        if vals and all(v == 0 for v in vals):
            return 0
        return None

    # Property type majority vote, prioritizing distinctive non-residential types when explicitly matched
    pt_counts: dict[str, int] = {}
    for d in ok_items:
        if d.property_type and d.property_type != "unknown":
            pt_counts[d.property_type] = pt_counts.get(d.property_type, 0) + 1
    if not pt_counts:
        property_type = None
    elif len(pt_counts) == 1:
        property_type = next(iter(pt_counts))
    else:
        # Prefer the most frequent; break ties toward more specific non-residential categories
        tie_rank = ("warehouse", "shop", "office", "parking", "apartment", "residential")
        property_type = max(pt_counts.keys(), key=lambda k: (pt_counts[k], -tie_rank.index(k) if k in tie_rank else -99))

    office_layouts = [d.office_layout for d in ok_items if d.office_layout]
    office_layout = (
        "partitioned"
        if "partitioned" in office_layouts
        else ("open_plan" if "open_plan" in office_layouts else ("bare" if "bare" in office_layouts else None))
    )

    toilets = {d.toilet_type for d in ok_items if d.toilet_type}
    if "both" in toilets or ("sitting" in toilets and "squat" in toilets):
        toilet_type = "both"
    elif "sitting" in toilets:
        toilet_type = "sitting"
    elif "squat" in toilets:
        toilet_type = "squat"
    else:
        toilet_type = None

    stoves = [d.stove_type for d in ok_items if d.stove_type]
    stove_type = "gas" if "gas" in stoves else (stoves[0] if stoves else None)

    balc_vals = {d.balcony_enclosed for d in ok_items if d.balcony_enclosed}
    balcony_enclosed = next(iter(balc_vals)) if len(balc_vals) == 1 else None

    ac_vals = {d.ac_type for d in ok_items if d.ac_type}
    ac_type = "central" if "central" in ac_vals else ("standing" if "standing" in ac_vals else ("wall" if "wall" in ac_vals else None))

    primary_items = [d for d in ok_items if d.scene in ("living", "bedroom", "office_space", "shop_interior", "warehouse_space")]
    aesthetic_pool = primary_items or [d for d in ok_items if d.scene not in ("bathroom", "balcony")] or ok_items

    def pick_ranked(pool: list[DerivedPhoto], attr: str, rank: tuple[str, ...]) -> str | None:
        vals = [getattr(d, attr) for d in pool if getattr(d, attr)]
        for candidate in rank:
            if candidate in vals:
                return candidate
        return vals[0] if vals else None

    decoration_level = pick_ranked(aesthetic_pool, "decoration_level", ("luxury", "fine", "simple", "rough"))
    decoration_style = pick_ranked(aesthetic_pool, "decoration_style", ("modern", "cream", "nordic", "chinese", "industrial", "vintage", "other"))
    condition = pick_ranked(aesthetic_pool, "condition", ("new_clean", "normal", "aged_worn"))
    lighting = pick_ranked(aesthetic_pool, "lighting", ("bright", "normal", "dim"))
    floor_material = pick_ranked(primary_items or aesthetic_pool, "floor_material", ("epoxy", "wood", "tile", "cement"))

    unfurn_vals = [d.is_unfurnished for d in primary_items if d.is_unfurnished is not None]
    has_furniture = any(any_pos(a) == 1 for a in ("has_sofa", "has_bed", "has_wardrobe", "has_tv", "has_desk", "office_has_workstations"))
    if has_furniture or any(v == 0 for v in unfurn_vals):
        is_unfurnished = 0
    elif unfurn_vals and all(v == 1 for v in unfurn_vals):
        is_unfurnished = 1
    else:
        is_unfurnished = None

    all_features = sorted({f for d in ok_items for f in d.features if f})
    photo_status = "ready" if err_count == 0 else "partial"

    return ListingPhotoVision(
        biz=biz,
        listing_id=listing_id,
        photo_status=photo_status,
        photo_count=len(refs_and_derived),
        analyzed_photo_count=len(ok_items),
        property_type=property_type,
        shop_is_street_level=any_pos("shop_is_street_level"),
        shop_has_glass_or_shutter=any_pos("shop_has_glass_or_shutter"),
        shop_has_signboard_space=any_pos("shop_has_signboard_space"),
        shop_suitable_catering=any_pos("shop_suitable_catering"),
        office_layout=office_layout,
        office_has_workstations=any_pos("office_has_workstations"),
        office_has_meeting_room=any_pos("office_has_meeting_room"),
        office_has_ceiling_grid=any_pos("office_has_ceiling_grid"),
        warehouse_high_ceiling=any_pos("warehouse_high_ceiling"),
        warehouse_has_shelving=any_pos("warehouse_has_shelving"),
        warehouse_has_roll_door=any_pos("warehouse_has_roll_door"),
        warehouse_has_heavy_floor=any_pos("warehouse_has_heavy_floor"),
        toilet_type=toilet_type,
        has_smart_toilet=any_pos("has_smart_toilet"),
        has_wet_dry_separation=any_pos("has_wet_dry_separation"),
        has_bathtub=any_pos("has_bathtub"),
        has_bright_bathroom=any_pos("has_bright_bathroom"),
        has_bright_kitchen=any_pos("has_bright_kitchen"),
        kitchen_open=any_pos("kitchen_open"),
        stove_type=stove_type,
        balcony_enclosed=balcony_enclosed,
        decoration_level=decoration_level,
        decoration_style=decoration_style,
        condition=condition,
        lighting=lighting,
        floor_material=floor_material,
        ac_type=ac_type,
        is_unfurnished=is_unfurnished,
        has_washing_machine=any_pos("has_washing_machine"),
        has_fridge=any_pos("has_fridge"),
        has_range_hood=any_pos("has_range_hood"),
        has_water_heater=any_pos("has_water_heater"),
        has_wall_boiler=any_pos("has_wall_boiler"),
        has_floor_to_ceiling_window=any_pos("has_floor_to_ceiling_window"),
        has_bay_window=any_pos("has_bay_window"),
        has_photo_garden=any_pos("has_photo_garden"),
        has_photo_terrace=any_pos("has_photo_terrace"),
        has_laundry_setup=any_pos("has_laundry_setup"),
        has_sofa=any_pos("has_sofa"),
        has_tv=any_pos("has_tv"),
        has_bed=any_pos("has_bed"),
        has_wardrobe=any_pos("has_wardrobe"),
        has_desk=any_pos("has_desk"),
        features_json=json.dumps(all_features, ensure_ascii=False) if all_features else None,
        image_set_sha256=image_set_fingerprint(urls),
        model_id=resolved_model_id,
        prompt_version=PHOTO_PROMPT_VERSION,
        labeled_at=datetime.now(UTC).isoformat(),
        schema_version=PHOTO_SCHEMA_VERSION,
        rules_version=PHOTO_RULES_VERSION,
    )


def default_call_photo_model(
    img_bytes: bytes,
    *,
    room_hint: str = "",
    stop_event: threading.Event | None = None,
    min_request_interval: float = 0.0,
    telemetry: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    user_parts: list[dict[str, Any]] = []
    if room_hint:
        user_parts.append({"type": "text", "text": f"该实拍图标注位置为：{room_hint}。请严格按JSON输出可见物业类型与特征。"})
    user_parts.append(
        {
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(img_bytes).decode('utf-8')}"},
        }
    )

    messages = [
        {"role": "system", "content": PHOTO_PROMPT_TEXT},
        {"role": "user", "content": user_parts},
    ]
    result = call_vision_chat_completion(
        messages,
        max_tokens=512,
        semaphore=_PHOTO_SEMAPHORE,
        rate_lock=_PHOTO_RATE_LOCK,
        get_last_request=lambda: _PHOTO_LAST_REQUEST,
        set_last_request=lambda ts: globals().__setitem__("_PHOTO_LAST_REQUEST", ts),
        nim_model_id=_active_photo_model_id() if MODEL_ID != MOMA_MODEL_ID else NIM_MODEL_ID,
        nim_user_agent="BeikeMicroservice-ArchivePhotoVision/2.0",
        stop_event=stop_event,
        min_request_interval=min_request_interval,
        telemetry=telemetry,
    )
    if result is None:
        return None
    parsed, _recorded_model = result
    if not _REQUIRED_PHOTO_KEYS.issubset(parsed.keys()):
        return None
    if not isinstance(parsed.get("features"), list):
        return None
    return parsed


def _current_photo_observation(obs: dict | None) -> bool:
    return bool(
        obs
        and obs.get("model_id") == _active_photo_model_id()
        and obs.get("prompt_version") == PHOTO_PROMPT_VERSION
        and obs.get("schema_version") in (None, PHOTO_SCHEMA_VERSION)
    )


def _process_photo(
    store: ArchiveVisionStore,
    ref: PhotoRef,
    metrics: dict[str, Any],
    downloader: Callable[[str], bytes | None],
    model_caller: Callable[[bytes, str], dict[str, Any] | None],
    offline: bool = False,
) -> bool:
    obs = store.get_photo_observation(ref.image_url)
    if _current_photo_observation(obs) and obs.get("status") in ("ok", "miss"):
        metrics["cache_hit"] += 1
        metrics["url_cache_hit"] += 1
        return True
    if offline:
        return True
    if _current_photo_observation(obs) and obs.get("status") == "error":
        cooldown = (
            PERMANENT_ERROR_COOLDOWN_SECONDS
            if obs.get("error") in PERMANENT_ERROR_CODES
            else TRANSIENT_ERROR_COOLDOWN_SECONDS
        )
        try:
            age = (datetime.now(UTC) - datetime.fromisoformat(obs["labeled_at"])).total_seconds()
            if age < cooldown:
                metrics["cooldown"] += 1
                return True
        except (ValueError, TypeError, KeyError):
            pass
    if metrics["budget"] is not None and metrics["attempted"] >= metrics["budget"]:
        metrics["pending"] += 1
        return False
    metrics["attempted"] += 1
    active_model = _active_photo_model_id()
    values: dict[str, Any] = dict(
        room_hint=ref.room_name,
        model_id=active_model,
        prompt_version=PHOTO_PROMPT_VERSION,
        schema_version=PHOTO_SCHEMA_VERSION,
        rules_version=PHOTO_RULES_VERSION,
        labeled_at=datetime.now(UTC).isoformat(),
        error=None,
    )
    try:
        if downloader is default_download_image:
            blob = _download_image_checked(ref.image_url)
        else:
            blob = downloader(ref.image_url)
            if not blob:
                raise _ImageProcessingError("download_failed")
            if not blob.startswith(b"\xff\xd8"):
                raise _ImageProcessingError("download_not_jpeg")
        values["image_sha256"] = hashlib.sha256(blob).hexdigest()
        with store._connect() as conn:
            cached = conn.execute(
                "SELECT * FROM photo_observation WHERE image_sha256=? AND model_id=? AND prompt_version=? "
                "AND (schema_version=? OR schema_version IS NULL) AND status IN ('ok','miss') LIMIT 1",
                (values["image_sha256"], active_model, PHOTO_PROMPT_VERSION, PHOTO_SCHEMA_VERSION),
            ).fetchone()
        if cached and cached["raw_json"]:
            parsed = json.loads(cached["raw_json"])
            metrics["cache_hit"] += 1
            metrics["sha_cache_hit"] += 1
        else:
            clear_last_response_model()
            parsed = model_caller(blob, ref.room_name)
            recorded_model = consume_last_response_model()
            if parsed is None:
                raise _ImageProcessingError("model_call_failed")
            if recorded_model and MODEL_ID == MOMA_MODEL_ID:
                values["model_id"] = recorded_model
        derived = derive_photo_observation(parsed, room_hint=ref.room_name)
        values.update(
            scene=derived.scene,
            status=derived.status,
            raw_json=json.dumps(parsed, ensure_ascii=False),
            derived_json=json.dumps(asdict(derived), ensure_ascii=False),
        )
        metrics["success" if derived.status == "ok" else "miss"] += 1
    except _ImageProcessingError as err:
        values.update(status="error", error=err.code, scene=None, raw_json=None, derived_json=None)
        metrics["error"] += 1
        metrics["has_failure"] = True
    except Exception:
        values.update(status="error", error="photo_processing_failed", scene=None, raw_json=None, derived_json=None)
        metrics["error"] += 1
        metrics["has_failure"] = True
    store.upsert_photo_observation(ref.image_url, **values)
    return True


def _publish_listing_photos(
    store: ArchiveVisionStore,
    biz: str,
    listing_id: str,
    payload: dict,
    *,
    max_photos: int = 5,
    force_stale: bool = False,
    conn: sqlite3.Connection | None = None,
    skip_unobserved_new: bool = False,
) -> None:
    refs = extract_photo_refs(payload, biz, max_photos=max_photos)
    observations, pairs = [], []
    unsettled = force_stale
    for ref in refs:
        obs = store.get_photo_observation(ref.image_url, conn=conn)
        observations.append(obs)
        if not _current_photo_observation(obs) or obs.get("status") not in ("ok", "miss", "error"):
            unsettled = True
        if not obs or obs.get("status") == "error":
            derived = DerivedPhoto(property_type="unknown", scene="other", status="error", features=[])
        else:
            raw = json.loads(obs.get("raw_json") or "{}")
            derived = derive_photo_observation(raw, room_hint=ref.room_name)
        pairs.append((ref, derived))
    if skip_unobserved_new and refs and all(o is None for o in observations):
        if conn is not None:
            exists = conn.execute(
                "SELECT 1 FROM listing_photo_vision WHERE biz=? AND listing_id=?", (biz, listing_id)
            ).fetchone()
        else:
            exists = store.get_listing_photo_vision(biz, listing_id)
        if not exists:
            return
    store.update_photo_links(biz, listing_id, [(r.image_url, r.room_name, r.source) for r in refs], conn=conn)
    obs_models = {o.get("model_id") for o in observations if o and o.get("model_id")}
    resolved_model_id = next(iter(obs_models)) if len(obs_models) == 1 else _active_photo_model_id()
    result = asdict(rollup_listing_photos(pairs, biz=biz, listing_id=listing_id, model_id=resolved_model_id))
    result.pop("biz", None)
    result.pop("listing_id", None)
    if unsettled:
        result["photo_status"] = "stale"
    store.upsert_listing_photo_vision(biz, listing_id, result, conn=conn)


def _new_photo_metrics(budget: int | None = None) -> dict[str, Any]:
    return dict(
        success=0,
        miss=0,
        error=0,
        cache_hit=0,
        url_cache_hit=0,
        sha_cache_hit=0,
        pending=0,
        cooldown=0,
        attempted=0,
        scanned=0,
        has_failure=False,
        budget=budget,
        pass_complete=False,
    )


def _photo_source_pairs(
    rental_db: str | None,
    sale_db: str | None,
    commercial_rental_db: str | None = None,
    commercial_sale_db: str | None = None,
) -> list[tuple[str, str]]:
    return [
        (biz, path)
        for biz, path in (
            ("rent", rental_db),
            ("sale", sale_db),
            ("commercial_rental", commercial_rental_db),
            ("commercial_sale", commercial_sale_db),
        )
        if path
    ]


def _photo_inactive(store: ArchiveVisionStore, biz: str, listing_id: str) -> None:
    with store._connect() as conn:
        conn.execute(
            "UPDATE listing_photo_vision SET photo_status='inactive' WHERE biz=? AND listing_id=?",
            (biz, listing_id),
        )


def _reconcile_photo_page(
    store: ArchiveVisionStore,
    biz: str,
    path: str,
    *,
    max_photos_per_listing: int = 5,
    size: int = 64,
) -> None:
    _reconcile_vision_page(
        store,
        biz,
        path,
        table="listing_photo_vision",
        status_col="photo_status",
        meta_prefix="photo_reconcile:",
        sync_links_fn=lambda st, b, lid, payload: st.update_photo_links(
            b,
            lid,
            [(r.image_url, r.room_name, r.source) for r in extract_photo_refs(payload, b, max_photos=max_photos_per_listing)],
        ),
        inactive_fn=_photo_inactive,
        size=size,
    )


def _photo_batch(
    rental_db: str | None,
    sale_db: str | None,
    vision_db: str,
    budget: int | None,
    scan_size: int,
    max_photos_per_listing: int,
    downloader: Callable[[str], bytes | None],
    model_caller: Callable[[bytes, str], dict[str, Any] | None],
    stop_event: threading.Event | None = None,
    *,
    commercial_rental_db: str | None = None,
    commercial_sale_db: str | None = None,
) -> dict[str, Any]:
    store = ArchiveVisionStore(vision_db)
    metrics = _new_photo_metrics(budget)
    sources = _photo_source_pairs(rental_db, sale_db, commercial_rental_db, commercial_sale_db)
    state_key = "photo-scan-v2:" + hashlib.sha256(json.dumps(sources).encode()).hexdigest()[:16]
    state, pages, loaded_counts = _prepare_scan_state(
        store,
        state_key,
        sources,
        scan_size,
        vision_table="listing_photo_vision",
        status_col="photo_status",
        inactive_fn=_photo_inactive,
        reconcile_fn=lambda st, b, p: _reconcile_photo_page(
            st, b, p, max_photos_per_listing=max_photos_per_listing
        ),
    )
    while metrics["scanned"] < scan_size:
        if stop_event and stop_event.is_set():
            break
        available = [i for i, (b, _) in enumerate(sources) if b in pages]
        if not available:
            break
        index = next((i for i in available if i >= state["next"]), available[0])
        biz, path = sources[index]
        state["next"] = (index + 1) % len(sources)
        item = state["sources"][biz]
        page_buf, is_short = pages[biz]
        if not page_buf:
            _finish_or_refill_source_page(
                store,
                biz,
                path,
                item,
                pages,
                loaded_counts,
                scan_size,
                is_short=is_short,
                reached_bound=False,
                allow_refill=True,
                vision_table="listing_photo_vision",
                status_col="photo_status",
                inactive_fn=_photo_inactive,
            )
            continue
        row = page_buf.popleft()
        listing_id = row["listing_id"]
        if not row["is_active"]:
            _photo_inactive(store, biz, listing_id)
            reached_bound = _advance_source_cursor(item, row, listing_id)
            metrics["scanned"] += 1
            if not page_buf:
                _finish_or_refill_source_page(
                    store,
                    biz,
                    path,
                    item,
                    pages,
                    loaded_counts,
                    scan_size,
                    is_short=is_short,
                    reached_bound=reached_bound,
                    allow_refill=metrics["scanned"] < scan_size,
                    vision_table="listing_photo_vision",
                    status_col="photo_status",
                    inactive_fn=_photo_inactive,
                )
            store.set_meta(state_key, json.dumps(state))
            continue
        payload = _payload(row)
        refs = extract_photo_refs(payload, biz, max_photos=max_photos_per_listing)
        store.update_photo_links(biz, listing_id, [(r.image_url, r.room_name, r.source) for r in refs])
        complete = True
        for ref in refs:
            if stop_event and stop_event.is_set():
                complete = False
                break
            if not _process_photo(store, ref, metrics, downloader, model_caller):
                complete = False
        # Never publish the pre-request source snapshot after a long inference.
        fresh = _source_rows(path, listing_id=listing_id)
        if not fresh or not fresh[0]["is_active"]:
            _photo_inactive(store, biz, listing_id)
        else:
            fresh_payload = _payload(fresh[0])
            fresh_refs = extract_photo_refs(fresh_payload, biz, max_photos=max_photos_per_listing)
            changed = {r.image_url for r in refs} != {r.image_url for r in fresh_refs}
            _publish_listing_photos(
                store,
                biz,
                listing_id,
                fresh_payload,
                max_photos=max_photos_per_listing,
                force_stale=changed or not complete,
            )
            if changed:
                complete = False
        metrics["scanned"] += 1
        budget_hit = budget is not None and metrics["attempted"] >= budget
        if complete:
            reached_bound = _advance_source_cursor(item, row, listing_id)
            if not page_buf:
                _finish_or_refill_source_page(
                    store,
                    biz,
                    path,
                    item,
                    pages,
                    loaded_counts,
                    scan_size,
                    is_short=is_short,
                    reached_bound=reached_bound,
                    allow_refill=(not budget_hit and metrics["scanned"] < scan_size),
                    vision_table="listing_photo_vision",
                    status_col="photo_status",
                    inactive_fn=_photo_inactive,
                )
        else:
            item["resume_id"] = listing_id
        store.set_meta(state_key, json.dumps(state))
        if not complete or budget_hit:
            if metrics["pending"] == 0 and not all(s["done"] for s in state["sources"].values()):
                metrics["pending"] = 1
            break
    metrics["pass_complete"] = all(s["done"] for s in state["sources"].values())
    store.set_meta(state_key, json.dumps(state))
    metrics.pop("budget")
    return metrics


class ArchivePhotoVisionRunner:
    """Bounded scanner for real-photo feature extraction; uses its own .photo.lock."""

    def __init__(
        self,
        rental_db: str | None,
        sale_db: str | None,
        vision_db: str,
        batch_size: int = 20,
        poll_interval: float = 60.0,
        scan_size: int = 200,
        max_photos_per_listing: int = 5,
        min_free_gib: float = 2.0,
        min_request_interval: float = 3.5,
        limit: int | None = None,
        downloader: Callable[[str], bytes | None] | None = None,
        model_caller: Callable[[bytes, str], dict[str, Any] | None] | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        now: Callable[[], datetime] | None = None,
        *,
        commercial_rental_db: str | None = None,
        commercial_sale_db: str | None = None,
    ) -> None:
        if batch_size < 1 or scan_size < 1 or scan_size > 1000 or max_photos_per_listing < 1 or poll_interval <= 0:
            raise ValueError("Invalid photo worker limits")
        self.rental_db, self.sale_db, self.vision_db = rental_db, sale_db, vision_db
        self.commercial_rental_db = commercial_rental_db
        self.commercial_sale_db = commercial_sale_db
        self.batch_size, self.poll_interval, self.scan_size = batch_size, poll_interval, scan_size
        self.max_photos_per_listing = max_photos_per_listing
        self.min_free_gib, self.min_request_interval, self.limit = min_free_gib, min_request_interval, limit
        self.window_start, self.window_end = resolve_vision_window(window_start, window_end)
        self._now = now or (lambda: datetime.now(UTC))
        self.downloader, self.model_caller = downloader, model_caller
        self._stop_event = threading.Event()
        self._lock: ArchiveVisionLock | None = None
        self._telemetry: WorkerTelemetry | None = None

    def _runtime_meta(self) -> dict[str, Any]:
        try:
            provider = resolve_vision_provider()
        except ValueError:
            provider = "unknown"
        return {
            "provider": provider,
            "model_id": _active_photo_model_id(),
            "rules_version": PHOTO_RULES_VERSION,
            "prompt_version": PHOTO_PROMPT_VERSION,
            "min_request_interval": self.min_request_interval,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "within_window": within_work_window(self.window_start, self.window_end, now=self._now()),
        }

    def _validate(self) -> None:
        sources = _photo_source_pairs(
            self.rental_db,
            self.sale_db,
            self.commercial_rental_db,
            self.commercial_sale_db,
        )
        if not sources:
            raise ValueError("At least one archive database is required")
        for _, path in sources:
            _preflight_source_db(path)
        if any(Path(path).resolve() == Path(self.vision_db).resolve() for _, path in sources):
            raise ValueError("Vision database must differ from archive databases")
        if self.model_caller is None:
            validate_provider_credentials()

    def _storage_ok(self) -> bool:
        parent = Path(self.vision_db).resolve().parent
        while not parent.exists():
            parent = parent.parent
        free = shutil.disk_usage(parent).free / 1024**3
        if self._telemetry:
            self._telemetry.state("running", disk_free_gib=round(free, 3))
        return free >= self.min_free_gib

    def run(self, watch: bool = False) -> dict[str, Any]:
        self._validate()
        lock = ArchiveVisionLock(Path(str(self.vision_db) + ".photo.lock"))
        if not lock.acquire():
            raise RuntimeError("Another archive photo vision process is already running")
        self._lock = lock
        initial_runtime = self._runtime_meta()
        self._telemetry = WorkerTelemetry(
            self.vision_db,
            self.min_free_gib,
            prefix="photo_dashboard",
            sidecar_suffix=".photo.status.json",
            runtime=initial_runtime,
            initial_state="idle" if initial_runtime["within_window"] else "outside_window",
        )
        self._telemetry.__enter__()
        total = _new_photo_metrics()
        total.pop("budget")
        remaining = self.limit
        try:
            while not self._stop_event.is_set():
                runtime = self._runtime_meta()
                if not runtime["within_window"]:
                    if self._telemetry:
                        self._telemetry.state(
                            "outside_window",
                            window_start=self.window_start,
                            window_end=self.window_end,
                            within_window=False,
                        )
                    pause_metrics = _new_photo_metrics()
                    pause_metrics.pop("budget")
                    pause_metrics["status"] = "outside_window"
                    pause_metrics.update(runtime)
                    logger.info("archive_photo_vision %s", json.dumps(pause_metrics))
                    total.update(
                        status="outside_window",
                        window_start=self.window_start,
                        window_end=self.window_end,
                        within_window=False,
                    )
                    if not watch:
                        break
                    self._stop_event.wait(max(60.0, self.poll_interval))
                    continue
                if self._telemetry:
                    self._telemetry.state("running", **runtime)
                if not self._storage_ok():
                    pause_metrics = _new_photo_metrics()
                    pause_metrics.pop("budget")
                    pause_metrics["status"] = "paused_storage"
                    pause_metrics.update(runtime)
                    if self._telemetry:
                        self._telemetry.batch(pause_metrics)
                    total["status"] = "paused_storage"
                    if not watch:
                        break
                    self._stop_event.wait(max(60.0, self.poll_interval))
                    continue
                started = time.monotonic()
                budget = self.batch_size if remaining is None else min(self.batch_size, remaining)
                model_stats = new_model_stats()
                base_caller = self.model_caller or (
                    lambda blob, room: default_call_photo_model(
                        blob,
                        room_hint=room,
                        stop_event=self._stop_event,
                        min_request_interval=self.min_request_interval,
                        telemetry=model_stats,
                    )
                )

                def caller(blob: bytes, room: str) -> dict[str, Any] | None:
                    call_started = time.monotonic()
                    model_stats["model_calls"] += 1
                    try:
                        return base_caller(blob, room)
                    finally:
                        model_stats["model_seconds"] += time.monotonic() - call_started

                result = _photo_batch(
                    self.rental_db,
                    self.sale_db,
                    self.vision_db,
                    budget,
                    self.scan_size,
                    self.max_photos_per_listing,
                    self.downloader or default_download_image,
                    caller,
                    self._stop_event,
                    commercial_rental_db=self.commercial_rental_db,
                    commercial_sale_db=self.commercial_sale_db,
                )
                elapsed = max(0.0, round(time.monotonic() - started, 3))
                result["status"] = "ok"
                result.update(model_stats)
                result.update(runtime)
                result["batch_elapsed_seconds"] = elapsed
                result["calls_per_minute"] = (
                    round(model_stats["model_calls"] / elapsed * 60.0, 2)
                    if elapsed > 0 and model_stats["model_calls"] > 0
                    else (0.0 if elapsed > 0 else None)
                )
                result["average_model_seconds"] = (
                    model_stats["model_seconds"] / model_stats["model_calls"] if model_stats["model_calls"] else None
                )
                if self._telemetry:
                    self._telemetry.batch(result)
                logger.info("archive_photo_vision %s", json.dumps(result))
                for key in (
                    "success",
                    "miss",
                    "error",
                    "cache_hit",
                    "url_cache_hit",
                    "sha_cache_hit",
                    "pending",
                    "cooldown",
                    "attempted",
                    "scanned",
                ):
                    total[key] += result[key]
                total["has_failure"] |= result["has_failure"]
                total.update(
                    status=result["status"],
                    pass_complete=result["pass_complete"],
                    window_start=result.get("window_start"),
                    window_end=result.get("window_end"),
                    within_window=result.get("within_window"),
                )
                if remaining is not None:
                    remaining -= result["attempted"]
                if remaining == 0 or (result["pass_complete"] and not watch):
                    break
                if watch:
                    wait_seconds = (
                        min(5.0, self.poll_interval)
                        if (not result["pass_complete"] and result.get("pending", 0) > 0)
                        else self.poll_interval
                    )
                    self._stop_event.wait(wait_seconds)
                elif result["scanned"] == 0 and not result["pass_complete"]:
                    raise RuntimeError("Photo scanner made no progress")
            return total
        finally:
            if self._telemetry:
                self._telemetry.close(error=sys.exc_info()[0] is not None)
                self._telemetry = None
            lock.release()
            self._lock = None


def rebuild_photo_derived(
    rental_db: str | None,
    sale_db: str | None,
    vision_db: str,
    *,
    max_photos_per_listing: int = 5,
    commercial_rental_db: str | None = None,
    commercial_sale_db: str | None = None,
) -> None:
    sources = _photo_source_pairs(rental_db, sale_db, commercial_rental_db, commercial_sale_db)
    if not sources:
        raise ValueError("At least one archive database is required")
    for _, path in sources:
        _preflight_source_db(path)
    if any(Path(path).resolve() == Path(vision_db).resolve() for _, path in sources):
        raise ValueError("Vision database must differ from archive databases")
    lock = ArchiveVisionLock(Path(str(vision_db) + ".photo.lock"))
    if not lock.acquire():
        raise RuntimeError("Another archive photo vision process is already running")
    try:
        store = ArchiveVisionStore(vision_db)
        after = ""
        while True:
            with store._connect() as conn:
                rows = list(
                    conn.execute(
                        "SELECT * FROM photo_observation WHERE image_url>? ORDER BY image_url LIMIT 500", (after,)
                    )
                )
            if not rows:
                break
            with store._connect() as conn:
                for row in rows:
                    after = row["image_url"]
                    if row["status"] not in ("ok", "miss") or not row["raw_json"]:
                        continue
                    derived = derive_photo_observation(json.loads(row["raw_json"]), room_hint=row["room_hint"] or "")
                    conn.execute(
                        "UPDATE photo_observation SET scene=?,status=?,derived_json=?,schema_version=?,rules_version=? WHERE image_url=?",
                        (
                            derived.scene,
                            derived.status,
                            json.dumps(asdict(derived), ensure_ascii=False),
                            PHOTO_SCHEMA_VERSION,
                            PHOTO_RULES_VERSION,
                            after,
                        ),
                    )
        for biz, path in sources:
            after_id, upper = "", _source_rows(path)
            while True:
                rows = _source_rows(path, after_id, upper)
                if not rows:
                    break
                with store._connect() as conn:
                    for row in rows:
                        after_id = row["listing_id"]
                        if row["is_active"]:
                            _publish_listing_photos(
                                store,
                                biz,
                                after_id,
                                _payload(row),
                                max_photos=max_photos_per_listing,
                                conn=conn,
                                skip_unobserved_new=True,
                            )
                        else:
                            conn.execute(
                                "UPDATE listing_photo_vision SET photo_status='inactive' WHERE biz=? AND listing_id=?",
                                (biz, after_id),
                            )
            cursor = ""
            while True:
                with store._connect() as conn:
                    ids = [
                        r[0]
                        for r in conn.execute(
                            "SELECT listing_id FROM listing_photo_vision WHERE biz=? AND listing_id>? ORDER BY listing_id LIMIT 500",
                            (biz, cursor),
                        )
                    ]
                if not ids:
                    break
                active_ids = _source_active_ids(path, ids)
                inactive_ids = [lid for lid in ids if lid not in active_ids]
                if inactive_ids:
                    with store._connect() as conn:
                        conn.executemany(
                            "UPDATE listing_photo_vision SET photo_status='inactive' WHERE biz=? AND listing_id=?",
                            [(biz, lid) for lid in inactive_ids],
                        )
                cursor = ids[-1]
    finally:
        lock.release()


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent real-photo visual feature worker")
    parser.add_argument("--rental-db")
    parser.add_argument("--sale-db")
    parser.add_argument("--commercial-rental-db")
    parser.add_argument("--commercial-sale-db")
    parser.add_argument("--vision-db", required=True)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--batch-size", type=int, default=20)
    parser.add_argument("--scan-size", type=int, default=200)
    parser.add_argument("--max-photos", type=int, default=5)
    parser.add_argument("--poll-interval", type=float, default=60.0)
    parser.add_argument("--min-free-gib", type=float, default=2.0)
    parser.add_argument("--min-request-interval", type=float, default=3.5)
    parser.add_argument("--window-start", default=None)
    parser.add_argument("--window-end", default=None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--backfill", action="store_true")
    mode.add_argument("--watch", action="store_true")
    mode.add_argument("--rebuild-derived", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.rebuild_derived:
            rebuild_photo_derived(
                args.rental_db,
                args.sale_db,
                args.vision_db,
                max_photos_per_listing=args.max_photos,
                commercial_rental_db=args.commercial_rental_db,
                commercial_sale_db=args.commercial_sale_db,
            )
            return
        window_start, window_end = resolve_vision_window(args.window_start, args.window_end)
        runner = ArchivePhotoVisionRunner(
            args.rental_db,
            args.sale_db,
            args.vision_db,
            batch_size=args.batch_size,
            poll_interval=args.poll_interval,
            scan_size=args.scan_size,
            max_photos_per_listing=args.max_photos,
            min_free_gib=args.min_free_gib,
            min_request_interval=args.min_request_interval,
            limit=args.limit,
            window_start=window_start,
            window_end=window_end,
            commercial_rental_db=args.commercial_rental_db,
            commercial_sale_db=args.commercial_sale_db,
        )
        previous = {}
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, lambda signum, frame: runner._stop_event.set())
        try:
            metrics = runner.run(watch=args.watch)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
        print(json.dumps(metrics, ensure_ascii=False))
        if runner._stop_event.is_set():
            return
        if metrics.get("status") == "paused_storage":
            raise SystemExit(75)
        if metrics.get("has_failure"):
            raise SystemExit(1)
    except (ValueError, RuntimeError, OSError):
        logger.error("archive_photo_vision startup_or_runtime_error")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
