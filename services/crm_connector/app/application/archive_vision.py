"""Offline floor-plan label pipeline for Beike crm_connector archives."""

from __future__ import annotations

import argparse
import base64
import email.utils
import hashlib
import json
import logging
import os
import re
import signal
import shutil
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, fields, asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from app.infrastructure.archive_vision_store import ArchiveVisionStore
from app.application.archive_telemetry import WorkerTelemetry, new_model_stats
from app.application.archive_vision_backend import (
    MOMA_MODEL_ID,
    NIM_MODEL_ID,
    PROVIDER_MOMA,
    PROVIDER_NIM,
    active_model_id_for,
    call_vision_chat_completion,
    clear_last_response_model,
    consume_last_response_model,
    parse_retry_after as _parse_retry_after,
    resolve_vision_provider,
    resolve_vision_window,
    validate_provider_credentials,
    within_work_window,
)

logger = logging.getLogger(__name__)

PROMPT_VERSION = "archive-print-labels-flat-v3"
MODEL_ID = MOMA_MODEL_ID
SCHEMA_VERSION = "1.0"
RULES_VERSION = "2026-11-26-v5"

TRANSIENT_ERROR_COOLDOWN_SECONDS = 900
PERMANENT_ERROR_COOLDOWN_SECONDS = 86400
PERMANENT_ERROR_CODES = frozenset({"download_http_404", "download_http_410", "download_http_415"})
_AREA_TOKEN_RE = re.compile(r"\s*\d+(?:\.\d+)?\s*(?:m[\u00b22]?|\u33a1|\u5e73\u7c73|\u5e73\u65b9\u7c73)\s*$", re.IGNORECASE)
_PLACEHOLDER_FLOOR_PLAN_RE = re.compile(r"/hdic-frame/standard_\d{2}\.jpeg$", re.IGNORECASE)


def is_placeholder_floor_plan_url(url: str) -> bool:
    return bool(url and _PLACEHOLDER_FLOOR_PLAN_RE.search(url))


class _ImageProcessingError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

PROMPT_TEXT = (
    "你是户型图文字提取器。只输出一个JSON对象，恰好包含image_kind、readability、labels三个字段。\n"
    "image_kind只能是\"户型图\"、\"实拍\"、\"其他\"、\"unknown\"。车位平面图属于户型图。readability只能是\"readable\"、\"partial\"、\"unreadable\"、\"no_text\"。\n"
    "labels为原始印字字符串数组，只提取房间、设施、用途、楼层文字。包括阳台(保留A/B等编号及否定词)、花园、院子、露台、书房,、卧室、主卧、次卧、客厅、餐厅、厨房、卫生间、WC、商铺、店铺、门面、营业厅、办公室、办公区、工位、前台、会议室、车位，以及一层、首层、1F、二层、屋面、屋顶、临街等。\n"
    "逐字保留原文。不要改写、归一化或补字；\"无阳台\"不能改成\"阳台\"；\"入户花园\"保留完整短语。房间名编号A/B/C/D要保留。\n"
    "不要输出尺寸/面积数字、指北针、小区名称、水印、广告语。不要从线条、家具、植物和飘窗推测设施，不猜实际用途、产权或楼层。\n"
    "实拍或其他图片的labels一律为[]。未提取到目标印字用[]，不使用false或0表示设施不存在。\n"
    "示例：{\"image_kind\":\"户型图\",\"readability\":\"readable\",\"labels\":[\"小阳台\",\"卧室\",\"厨房\",\"客厅\"]}"
)


@dataclass(frozen=True)
class ImageRef:
    biz: str
    listing_id: str
    source: str
    image_url: str


@dataclass(frozen=True)
class CrmHints:
    layout: str | None = None
    floor_desc: str | None = None
    stat_function: str | None = None
    house_usage: str | None = None
    floor_type: str | None = None
    property_purpose: str | None = None


@dataclass(frozen=True)
class Derived:
    image_kind: str
    readability: str
    labels: list[str]
    status: str
    has_balcony: int | None = None
    has_garden: int | None = None
    has_terrace: int | None = None
    has_study: int | None = None
    has_walk_in_closet: int | None = None
    has_storage_room: int | None = None
    has_dining_room: int | None = None
    has_open_kitchen: int | None = None
    is_duplex: int | None = None
    has_basement: int | None = None
    has_rooftop: int | None = None
    is_street_facing: int | None = None
    has_garage: int | None = None
    has_multipurpose_room: int | None = None
    is_shop: int | None = None
    is_office: int | None = None
    is_warehouse: int | None = None
    is_residential: int | None = None
    is_parking: int | None = None
    is_ground_shop: int | None = None
    shop_level: str | None = None
    garden_position: str | None = None
    balcony_count: int | None = None
    balcony_kinds: str | None = None
    garden_kind: str | None = None
    room_counts: dict[str, int | None] | None = None
    rooms_conflict: int | None = None
    use_conflict: int | None = None
    use_kind: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class ListingVision:
    biz: str
    listing_id: str
    floor_plan_status: str
    vision_status: str
    has_balcony: int | None = None
    has_garden: int | None = None
    has_terrace: int | None = None
    has_study: int | None = None
    has_walk_in_closet: int | None = None
    has_storage_room: int | None = None
    has_dining_room: int | None = None
    has_open_kitchen: int | None = None
    is_duplex: int | None = None
    has_basement: int | None = None
    has_rooftop: int | None = None
    is_street_facing: int | None = None
    has_garage: int | None = None
    has_multipurpose_room: int | None = None
    is_shop: int | None = None
    is_office: int | None = None
    is_warehouse: int | None = None
    is_residential: int | None = None
    is_parking: int | None = None
    is_ground_shop: int | None = None
    is_photo_not_plan: int | None = None
    rooms_conflict: int | None = None
    use_conflict: int | None = None
    use_kind: str | None = None
    balcony_count: int | None = None
    balcony_kinds: str | None = None
    garden_kind: str | None = None
    garden_position: str | None = None
    shop_level: str | None = None
    source_url: str | None = None
    image_set_sha256: str | None = None
    model_id: str | None = None
    prompt_version: str | None = None
    labeled_at: str | None = None
    schema_version: str | None = None
    rules_version: str | None = None


def normalize_image_url(url: str) -> str:
    if not url:
        return ""
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    elif not url.startswith(("http://", "https://")):
        if url.startswith("/"):
            url = "https://img.ljcdn.com" + url
        else:
            url = "https://img.ljcdn.com/" + url
    if "!" in url:
        url = url.split("!")[0]
    url = re.sub(r'(?:[.!]\d+x(?:\.jpg)?)+$', '', url, flags=re.IGNORECASE)
    if url.endswith("!"):
        url = url[:-1]
    if url.endswith("."):
        url = url[:-1]
    if "://" in url:
        scheme, rest = url.split("://", 1)
        url = scheme + "://" + re.sub(r"/{2,}", "/", rest)
    return url


_FLOOR_PLAN_SOURCES = frozenset({
    "list_floor_plan",
    "prospect_floor_plan",
    "trusteeship_house_type",
    "sale_list_floor_plan",
    "commercial_rental_list_floor_plan",
    "commercial_rental_detail_floor_plan",
    "commercial_sale_list_floor_plan",
    "commercial_sale_detail_floor_plan",
})


def _iter_commercial_floor_plan_urls(container: dict) -> list[str]:
    urls: list[str] = []
    for key in ("floor_plan_image_url", "floorPlanImage", "floor_plan_url", "floorPlanUrl"):
        val = container.get(key)
        if val:
            urls.append(str(val))
    for key in ("floor_plan_images", "floorPlanImages", "house_type_images", "houseTypeImages"):
        items = container.get(key) or []
        if isinstance(items, (list, tuple)):
            for img in items:
                raw = (img.get("src") or img.get("url") or img.get("imageUrl") or img.get("imgUrl")) if isinstance(img, dict) else (img if isinstance(img, str) else None)
                if raw:
                    urls.append(str(raw))
    for key in ("photos", "image_list"):
        photos = container.get(key) or []
        if isinstance(photos, (list, tuple)):
            for item in photos:
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("kind") or "").strip().lower()
                room = str(item.get("room_name") or item.get("desc") or item.get("name") or "").strip()
                if kind == "floor_plan" or "户型图" in room or room in ("户型", "平面图"):
                    raw = item.get("src") or item.get("url") or item.get("imageUrl") or item.get("imgUrl")
                    if raw:
                        urls.append(str(raw))
    return urls


def extract_image_refs(payload: dict, biz: str) -> list[ImageRef]:
    refs = []
    if not isinstance(payload, dict):
        return refs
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

    if biz == "rent":
        fp_url = list_data.get("floor_plan_image_url") or list_data.get("floorPlanImage")
        if fp_url:
            norm = normalize_image_url(str(fp_url))
            if norm and not is_placeholder_floor_plan_url(norm):
                refs.append(ImageRef(biz="rent", listing_id=listing_id, source="list_floor_plan", image_url=norm))

        prospect = detail_data.get("prospect") if isinstance(detail_data.get("prospect"), dict) else {}
        p_url = prospect.get("floor_plan_url") or prospect.get("floorPlanUrl")
        if p_url:
            norm = normalize_image_url(str(p_url))
            if norm and not is_placeholder_floor_plan_url(norm):
                refs.append(ImageRef(biz="rent", listing_id=listing_id, source="prospect_floor_plan", image_url=norm))

        head = detail_data.get("head") if isinstance(detail_data.get("head"), dict) else {}
        hti = head.get("house_type_images") or head.get("houseTypeImages") or detail_data.get("house_type_images") or []
        if isinstance(hti, (list, tuple)):
            for img in hti:
                img_url = img.get("url") if isinstance(img, dict) else (img if isinstance(img, str) else None)
                if img_url:
                    norm = normalize_image_url(str(img_url))
                    if norm and not is_placeholder_floor_plan_url(norm):
                        refs.append(ImageRef(biz="rent", listing_id=listing_id, source="trusteeship_house_type", image_url=norm))
    elif biz == "sale":
        fp_url = list_data.get("floor_plan_image_url") or list_data.get("floorPlanImage")
        if fp_url:
            norm = normalize_image_url(str(fp_url))
            if norm and not is_placeholder_floor_plan_url(norm):
                refs.append(ImageRef(biz="sale", listing_id=listing_id, source="sale_list_floor_plan", image_url=norm))
    elif biz in ("commercial_rental", "commercial_sale"):
        seen_urls: set[str] = set()
        head = detail_data.get("head") if isinstance(detail_data.get("head"), dict) else {}
        prospect = detail_data.get("prospect") if isinstance(detail_data.get("prospect"), dict) else {}
        for container, source_name in (
            (list_data, f"{biz}_list_floor_plan"),
            (detail_data, f"{biz}_detail_floor_plan"),
            (head, f"{biz}_detail_floor_plan"),
            (prospect, f"{biz}_detail_floor_plan"),
        ):
            if not container:
                continue
            for raw_url in _iter_commercial_floor_plan_urls(container):
                norm = normalize_image_url(raw_url)
                if norm and norm not in seen_urls and not is_placeholder_floor_plan_url(norm):
                    seen_urls.add(norm)
                    refs.append(ImageRef(biz=biz, listing_id=listing_id, source=source_name, image_url=norm))

    return refs


def image_set_fingerprint(urls: list[str]) -> str:
    sorted_urls = sorted(set(urls))
    content = "\n".join(sorted_urls).encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def derive_labels(image_kind: str, readability: str, labels: list[str]) -> Derived:
    image_kind = image_kind.strip() if image_kind else "unknown"
    readability = readability.strip() if readability else "no_text"
    if not isinstance(labels, list):
        labels = []

    if image_kind in ("实拍", "其他", "unknown") or readability in ("unreadable", "no_text") or image_kind != "户型图":
        return Derived(
            image_kind=image_kind,
            readability=readability,
            labels=labels,
            status="miss",
        )

    if not labels:
        return Derived(image_kind=image_kind, readability=readability, labels=labels, status="miss")

    balcony_pos = {"阳台", "小阳台", "生活阳台", "景观阳台"}
    balcony_suffixes = {"A", "B", "C", "D"}
    
    garden_pos = {"花园", "入户花园", "私家花园", "屋顶花园", "屋面花园", "一层花园", "首层花园", "宅前", "院子", "庭院"}
    terrace_pos = {"露台"}
    terrace_suffixes = {"A", "B", "C", "D"}
    study_pos = {"书房"}
    shop_pos = {"商铺", "店铺", "门面", "铺面", "营业厅", "商业", "展厅", "卖场", "档口", "摊位", "门头", "餐饮"}
    office_pos = {"写字楼", "办公室", "办公区", "办公", "工位", "前台", "会议室", "经理室", "财务室", "洽谈室", "接待室", "茶水间", "工作区"}
    office_suffixes = {"A", "B", "C", "D"}
    warehouse_pos = {"仓库", "库房", "厂房", "车间", "仓储", "冷库", "物流区", "卸货区", "堆场"}
    
    core_residential_pos = {"卧室", "主卧", "次卧", "客厅", "大客厅", "餐厅", "厨房", "开放厨房", "开放式厨房"}
    auxiliary_residential_pos = {"卫生间", "洗手间", "主卫", "客卫", "公卫", "WC"}
    parking_pos = {"车位"}
    
    ground_level_tokens = {"一层", "首层", "1F", "1层"}
    upper_level_tokens = {"二层", "三层", "四层", "五层", "六层", "七层", "八层", "九层", "十层", "2F", "3F", "4F", "5F", "6F", "7F", "8F", "9F", "2层", "3层", "4层", "5层", "6层", "7层", "8层", "9层", "10层"}
    roof_level_tokens = {"屋面", "屋顶", "楼顶"}
    basement_tokens = {"地下室", "负一层", "负二层", "地下一层", "地下二层", "B1", "B2"}
    duplex_tokens = {"楼梯间", "挑空", "复式", "跃层", "阁楼", "夹层"}
    closet_tokens = {"衣帽间", "步入式衣帽间"}
    storage_tokens = {"储物间", "储藏室", "储藏间", "储藏区", "杂物间"}
    garage_tokens = {"车库", "私家车库"}
    street_tokens = {"临街"}
    multipurpose_tokens = {"多功能间", "多功能房"}

    ignored_tokens = {"幸福花园", "门厅", "飘窗"}

    matched_balconies = set()
    neg_balconies = set()
    
    matched_gardens = set()
    neg_gardens = set()
    
    matched_terraces = set()
    neg_terraces = set()
    
    matched_studies = set()
    neg_studies = set()
    
    matched_shops = set()
    neg_shops = set()
    
    matched_offices = set()
    neg_offices = set()

    matched_warehouses = set()
    neg_warehouses = set()
    
    matched_core_residential = set()
    matched_aux_residential = set()
    neg_residential = set()
    
    matched_parking = set()
    neg_parking = set()
    
    matched_ground = set()
    matched_upper = set()
    matched_roof = set()
    matched_basement = set()
    matched_duplex = set()
    matched_closet = set()
    neg_closet = set()
    matched_storage = set()
    neg_storage = set()
    matched_dining = set()
    matched_open_kitchen = set()
    matched_street = set()
    matched_garage = set()
    matched_multipurpose = set()

    bed_tokens_found = set()
    living_tokens_found = set()
    bath_tokens_found = set()
    kitchen_tokens_found = set()

    has_positive = False
    has_negation = False

    for token in labels:
        if not isinstance(token, str):
            continue
        token = token.strip()
        if not token or token in ignored_tokens:
            continue
        if _AREA_TOKEN_RE.search(token):
            token = _AREA_TOKEN_RE.sub("", token).strip()
        if not token or token in ignored_tokens or "²" in token or "㎡" in token:
            continue

        negated = None
        for prefix in ("没有", "无", "非"):
            if token.startswith(prefix) and len(token) > len(prefix):
                negated = token[len(prefix):].strip()
                break

        target = negated if negated is not None else token
        is_pos = False

        b_matched = False
        for bp in balcony_pos:
            if target == bp:
                b_matched = True
                break
            for suf in balcony_suffixes:
                if target == f"{bp}{suf}":
                    b_matched = True
                    break
            if b_matched:
                break
        if b_matched:
            if negated is not None:
                neg_balconies.add(target)
                has_negation = True
            else:
                matched_balconies.add(target)
                is_pos = True

        g_matched = any(target == gp for gp in garden_pos)
        if g_matched:
            if negated is not None:
                neg_gardens.add(target)
                has_negation = True
            else:
                matched_gardens.add(target)
                is_pos = True

        t_matched = False
        for tp in terrace_pos:
            if target == tp:
                t_matched = True
                break
            for suf in terrace_suffixes:
                if target == f"{tp}{suf}":
                    t_matched = True
                    break
            if t_matched:
                break
        if t_matched:
            if negated is not None:
                neg_terraces.add(target)
                has_negation = True
            else:
                matched_terraces.add(target)
                is_pos = True

        if target == "书房":
            if negated is not None:
                neg_studies.add(target)
                has_negation = True
            else:
                matched_studies.add(target)
                is_pos = True

        if target in shop_pos or any(target.startswith(sp) and target[len(sp):].isascii() and target[len(sp):].isalnum() for sp in shop_pos):
            if negated is not None:
                neg_shops.add(target)
                has_negation = True
            else:
                matched_shops.add(target)
                is_pos = True

        if target in warehouse_pos or any(target.startswith(wp) and target[len(wp):].isascii() and target[len(wp):].isalnum() for wp in warehouse_pos):
            if negated is not None:
                neg_warehouses.add(target)
                has_negation = True
            else:
                matched_warehouses.add(target)
                is_pos = True

        o_matched = False
        for op in office_pos:
            if target == op:
                o_matched = True
                break
            for suf in office_suffixes:
                if target == f"{op}{suf}":
                    o_matched = True
                    break
            if o_matched:
                break
        if o_matched:
            if negated is not None:
                neg_offices.add(target)
                has_negation = True
            else:
                matched_offices.add(target)
                is_pos = True

        r_matched = False
        for rp in core_residential_pos:
            if target == rp:
                r_matched = True
                break
            if target.startswith(rp) and len(target) > len(rp):
                suf = target[len(rp):]
                if suf.isalnum():
                    r_matched = True
                    break
            if r_matched:
                break
        if r_matched:
            if negated is not None:
                neg_residential.add(target)
                has_negation = True
            else:
                matched_core_residential.add(target)
                is_pos = True
                if any(target.startswith(b) for b in ("卧室", "主卧", "次卧")):
                    bed_tokens_found.add(target)
                elif any(target.startswith(lv) for lv in ("客厅", "大客厅", "餐厅")):
                    living_tokens_found.add(target)
                    if target.startswith("餐厅"):
                        matched_dining.add(target)
                elif any(target.startswith(k) for k in ("厨房", "开放厨房", "开放式厨房")):
                    kitchen_tokens_found.add(target)
                    if target.startswith("开放厨房") or target.startswith("开放式厨房"):
                        matched_open_kitchen.add(target)

        aux_matched = False
        for ap in auxiliary_residential_pos:
            if target == ap or (target.startswith(ap) and target[len(ap):].isascii() and target[len(ap):].isalnum()):
                aux_matched = True
                break
        if not aux_matched and (target == "卫" or (target.startswith("卫") and len(target) > 1 and target[1:].isascii() and target[1:].isalnum())):
            aux_matched = True
        if aux_matched:
            if negated is not None:
                has_negation = True
            else:
                matched_aux_residential.add(target)
                is_pos = True
                bath_tokens_found.add(target)

        if target == "车位":
            if negated is not None:
                neg_parking.add(target)
                has_negation = True
            else:
                matched_parking.add(target)
                is_pos = True

        if target in ground_level_tokens:
            matched_ground.add(target)
            is_pos = True
        if target in upper_level_tokens:
            matched_upper.add(target)
            is_pos = True
        if target in roof_level_tokens:
            matched_roof.add(target)
            is_pos = True
        if target in basement_tokens or target.upper() in {"B1", "B2"}:
            matched_basement.add(target)
            is_pos = True
        if target in duplex_tokens or any(target.startswith(dt) and target[len(dt):].isascii() and target[len(dt):].isalnum() for dt in ("楼梯间", "挑空")):
            matched_duplex.add(target)
            is_pos = True
        if any(target == ct or (target.startswith(ct) and target[len(ct):].isascii() and target[len(ct):].isalnum()) for ct in closet_tokens):
            if negated is not None:
                neg_closet.add(target)
                has_negation = True
            else:
                matched_closet.add(target)
                is_pos = True
        if any(target == st or (target.startswith(st) and target[len(st):].isascii() and target[len(st):].isalnum()) for st in storage_tokens):
            if negated is not None:
                neg_storage.add(target)
                has_negation = True
            else:
                matched_storage.add(target)
                is_pos = True
        if any(target == gt or (target.startswith(gt) and target[len(gt):].isascii() and target[len(gt):].isalnum()) for gt in garage_tokens):
            matched_garage.add(target)
            is_pos = True
        if target in street_tokens:
            matched_street.add(target)
            is_pos = True
        if any(target == mt or (target.startswith(mt) and target[len(mt):].isascii() and target[len(mt):].isalnum()) for mt in multipurpose_tokens):
            matched_multipurpose.add(target)
            is_pos = True

        if is_pos:
            has_positive = True

    if not has_positive and not has_negation:
        return Derived(image_kind=image_kind, readability=readability, labels=labels, status="miss")

    has_balcony = 1 if (matched_balconies and not neg_balconies) else (0 if (neg_balconies and not matched_balconies) else None)
    has_garden = 1 if (matched_gardens and not neg_gardens) else (0 if (neg_gardens and not matched_gardens) else None)
    has_terrace = 1 if (matched_terraces and not neg_terraces) else (0 if (neg_terraces and not matched_terraces) else None)
    has_study = 1 if (matched_studies and not neg_studies) else (0 if (neg_studies and not matched_studies) else None)
    has_walk_in_closet = 1 if (matched_closet and not neg_closet) else (0 if (neg_closet and not matched_closet) else None)
    has_storage_room = 1 if (matched_storage and not neg_storage) else (0 if (neg_storage and not matched_storage) else None)
    has_dining_room = 1 if matched_dining else None
    has_open_kitchen = 1 if matched_open_kitchen else None
    has_basement = 1 if matched_basement else None
    has_rooftop = 1 if matched_roof else None
    is_street_facing = 1 if matched_street else None
    has_garage = 1 if matched_garage else None
    has_multipurpose_room = 1 if matched_multipurpose else None
    is_duplex = 1 if (matched_duplex or (matched_ground and matched_upper) or len(matched_upper) >= 2) else None
    is_shop = 1 if (matched_shops and not neg_shops) else (0 if (neg_shops and not matched_shops) else None)
    is_office = 1 if (matched_offices and not neg_offices) else (0 if (neg_offices and not matched_offices) else None)
    is_warehouse = 1 if (matched_warehouses and not neg_warehouses) else (0 if (neg_warehouses and not matched_warehouses) else None)
    is_residential = 1 if (matched_core_residential and not neg_residential) else (0 if (neg_residential and not matched_core_residential) else None)
    is_parking = 1 if (matched_parking and not neg_parking) else (0 if (neg_parking and not matched_parking) else None)

    shop_level = None
    if matched_ground and not matched_upper:
        shop_level = "ground"
    elif matched_upper and not matched_ground:
        shop_level = "upper"
    elif matched_ground and matched_upper:
        shop_level = None  # conflict

    is_ground_shop = 1 if (is_shop == 1 and shop_level == "ground") else None

    garden_positions_matched = set()
    if matched_gardens:
        if any("入户花园" in g for g in matched_gardens):
            garden_positions_matched.add("entry")
        if any("私家花园" in g or g in ("院子", "庭院", "一层花园", "首层花园", "宅前") for g in matched_gardens):
            garden_positions_matched.add("ground_yard")
        if any("屋顶花园" in g or "屋面花园" in g for g in matched_gardens):
            garden_positions_matched.add("roof")

    garden_position = None
    if len(garden_positions_matched) == 1:
        garden_position = list(garden_positions_matched)[0]
    elif len(garden_positions_matched) > 1:
        garden_position = None  # conflict

    garden_kind = None
    if garden_position == "entry":
        garden_kind = "入户花园"
    elif garden_position == "ground_yard":
        garden_kind = next((g for g in matched_gardens if g in ("院子", "庭院", "私家花园", "宅前", "一层花园", "首层花园")), "花园")
    elif garden_position == "roof":
        garden_kind = next((g for g in matched_gardens if "屋顶" in g or "屋面" in g), "屋顶花园")
    elif matched_gardens and garden_position is None and len(garden_positions_matched) == 0:
        garden_kind = list(matched_gardens)[0]

    balcony_count = len(matched_balconies) if matched_balconies else None
    balcony_kinds = json.dumps(sorted(list(matched_balconies)), ensure_ascii=False) if matched_balconies else None

    use_kind = None
    if is_warehouse == 1 and is_residential != 1 and is_shop != 1 and is_office != 1 and is_parking != 1:
        use_kind = "仓库"
    elif is_parking == 1 and is_shop != 1 and is_residential != 1 and is_office != 1 and is_warehouse != 1:
        use_kind = "车位"
    elif is_shop == 1 and bed_tokens_found:
        use_kind = "商住"
    elif is_shop == 1 and is_residential != 1 and is_parking != 1:
        use_kind = "商铺"
    elif is_office == 1 and is_shop != 1 and is_residential != 1 and is_parking != 1 and is_warehouse != 1:
        use_kind = "写字楼"
    elif is_residential == 1 and is_shop != 1 and is_office != 1 and is_parking != 1 and is_warehouse != 1:
        use_kind = "住宅"

    room_counts = {
        "bedroom": len(bed_tokens_found) if bed_tokens_found else None,
        "living": len(living_tokens_found) if living_tokens_found else None,
        "bathroom": len(bath_tokens_found) if bath_tokens_found else None,
        "kitchen": len(kitchen_tokens_found) if kitchen_tokens_found else None,
    }
    if all(v is None for v in room_counts.values()):
        room_counts = None

    return Derived(
        image_kind=image_kind,
        readability=readability,
        labels=labels,
        status="ok",
        has_balcony=has_balcony,
        has_garden=has_garden,
        has_terrace=has_terrace,
        has_study=has_study,
        has_walk_in_closet=has_walk_in_closet,
        has_storage_room=has_storage_room,
        has_dining_room=has_dining_room,
        has_open_kitchen=has_open_kitchen,
        is_duplex=is_duplex,
        has_basement=has_basement,
        has_rooftop=has_rooftop,
        is_street_facing=is_street_facing,
        has_garage=has_garage,
        has_multipurpose_room=has_multipurpose_room,
        is_shop=is_shop,
        is_office=is_office,
        is_warehouse=is_warehouse,
        is_residential=is_residential,
        is_parking=is_parking,
        is_ground_shop=is_ground_shop,
        shop_level=shop_level,
        garden_position=garden_position,
        balcony_count=balcony_count,
        balcony_kinds=balcony_kinds,
        garden_kind=garden_kind,
        room_counts=room_counts,
        use_kind=use_kind,
    )


def parse_crm_layout(layout_str: str) -> dict[str, int | None]:
    if not layout_str:
        return {}
    layout_str = layout_str.strip()
    res: dict[str, int | None] = {}
    m_chi = re.match(r'^(\d+)室(?:(\d+)厅)?(?:(\d+)厨)?(?:(\d+)卫)?$', layout_str)
    if m_chi:
        res["bedroom"] = int(m_chi.group(1)) if m_chi.group(1) is not None else None
        res["living"] = int(m_chi.group(2)) if m_chi.group(2) is not None else None
        res["kitchen"] = int(m_chi.group(3)) if m_chi.group(3) is not None else None
        res["bathroom"] = int(m_chi.group(4)) if m_chi.group(4) is not None else None
        return res
    parts = layout_str.split('-')
    if len(parts) >= 3 and all(p.strip().isdigit() for p in parts if p.strip()):
        digits = [int(p.strip()) for p in parts]
        res["bedroom"] = digits[0]
        res["living"] = digits[1]
        if len(digits) == 4:
            res["kitchen"] = digits[2]
            res["bathroom"] = digits[3]
        elif len(digits) == 3:
            res["kitchen"] = None
            res["bathroom"] = digits[2]
        return res
    return {}


def rollup_listing(refs_and_derived: list, *, crm: CrmHints, observations: list[dict | None] | None = None) -> ListingVision:
    model_id = _active_model_id()
    prompt_version = PROMPT_VERSION
    schema_version = SCHEMA_VERSION
    rules_version = RULES_VERSION

    if observations is not None:
        prov_tuples = set()
        for o in observations:
            if o:
                prov_tuples.add((o.get("model_id"), o.get("prompt_version"), o.get("schema_version"), o.get("rules_version")))
            else:
                prov_tuples.add((None, None, None, None))
        if len(prov_tuples) == 1:
            t_mi, t_pv, t_sv, t_rv = list(prov_tuples)[0]
            model_id = t_mi
            prompt_version = t_pv
            schema_version = t_sv
            rules_version = t_rv
        else:
            model_id = None
            prompt_version = None
            schema_version = None
            rules_version = None

    if not refs_and_derived:
        return ListingVision(
            biz="",
            listing_id="",
            floor_plan_status="absent",
            vision_status="none",
            model_id=model_id,
            prompt_version=prompt_version,
            schema_version=schema_version or SCHEMA_VERSION,
            rules_version=rules_version or RULES_VERSION,
        )

    biz = refs_and_derived[0][0].biz if isinstance(refs_and_derived[0], (tuple, list)) else refs_and_derived[0].get("biz", "")
    listing_id = refs_and_derived[0][0].listing_id if isinstance(refs_and_derived[0], (tuple, list)) else refs_and_derived[0].get("listing_id", "")
    first_ref = refs_and_derived[0][0] if isinstance(refs_and_derived[0], (tuple, list)) else refs_and_derived[0]["ref"]
    source_url = first_ref.image_url
    urls = [r.image_url for r, _ in refs_and_derived] if isinstance(refs_and_derived[0], (tuple, list)) else [item["ref"].image_url for item in refs_and_derived]
    image_set_sha256 = image_set_fingerprint(urls)

    all_errored = True
    has_ok = False
    has_miss = False
    ok_derived = []
    has_err = any(
        (d.status == "error") for item in refs_and_derived for _, d in [item if isinstance(item, (tuple, list)) else (item["ref"], item["derived"])]
    )

    is_photo_not_plan = None
    any_parking = False

    for item in refs_and_derived:
        ref, derived = item if isinstance(item, (tuple, list)) else (item["ref"], item["derived"])
        if derived.status == "error":
            continue
        all_errored = False
        if derived.status == "ok":
            has_ok = True
            ok_derived.append(derived)
        elif derived.status == "miss":
            has_miss = True

        if ref.source in _FLOOR_PLAN_SOURCES:
            if derived.image_kind == "实拍":
                is_photo_not_plan = 1
        if derived.is_parking == 1:
            any_parking = True

    if all_errored and refs_and_derived:
        return ListingVision(
            biz=biz,
            listing_id=listing_id,
            floor_plan_status="error",
            vision_status="partial",
            is_photo_not_plan=is_photo_not_plan,
            source_url=source_url,
            image_set_sha256=image_set_sha256,
            model_id=model_id,
            prompt_version=prompt_version,
            labeled_at=datetime.now(UTC).isoformat(),
            schema_version=schema_version or SCHEMA_VERSION,
            rules_version=rules_version or RULES_VERSION,
        )

    if not has_ok and has_miss:
        return ListingVision(
            biz=biz,
            listing_id=listing_id,
            floor_plan_status="miss",
            vision_status="partial",
            is_photo_not_plan=is_photo_not_plan,
            source_url=source_url,
            image_set_sha256=image_set_sha256,
            model_id=model_id,
            prompt_version=prompt_version,
            labeled_at=datetime.now(UTC).isoformat(),
            schema_version=schema_version or SCHEMA_VERSION,
            rules_version=rules_version or RULES_VERSION,
        )

    if not has_ok and not has_miss:
        return ListingVision(
            biz=biz,
            listing_id=listing_id,
            floor_plan_status="absent",
            vision_status="none",
            model_id=model_id,
            prompt_version=prompt_version,
            schema_version=schema_version or SCHEMA_VERSION,
            rules_version=rules_version or RULES_VERSION,
        )

    has_conflict = False

    def rollup_tri_state(attr: str) -> int | None:
        nonlocal has_conflict
        vals = [getattr(d, attr) for d in ok_derived]
        has_1 = any(v == 1 for v in vals)
        has_0 = any(v == 0 for v in vals)
        has_none = any(v is None for v in vals)

        if has_1 and has_0:
            has_conflict = True
            return None
        if has_1:
            return 1
        if has_0 and has_err:
            return None
        if has_none:
            return None
        if has_0:
            return 0
        return None

    has_balcony = rollup_tri_state("has_balcony")
    has_garden = rollup_tri_state("has_garden")
    has_terrace = rollup_tri_state("has_terrace")
    has_study = rollup_tri_state("has_study")
    has_walk_in_closet = rollup_tri_state("has_walk_in_closet")
    has_storage_room = rollup_tri_state("has_storage_room")
    has_dining_room = rollup_tri_state("has_dining_room")
    has_open_kitchen = rollup_tri_state("has_open_kitchen")
    is_duplex = rollup_tri_state("is_duplex")
    has_basement = rollup_tri_state("has_basement")
    has_rooftop = rollup_tri_state("has_rooftop")
    is_street_facing = rollup_tri_state("is_street_facing")
    has_garage = rollup_tri_state("has_garage")
    has_multipurpose_room = rollup_tri_state("has_multipurpose_room")
    is_shop = rollup_tri_state("is_shop")
    is_office = rollup_tri_state("is_office")
    is_warehouse = rollup_tri_state("is_warehouse")
    is_residential = rollup_tri_state("is_residential")
    is_parking = 1 if any_parking or rollup_tri_state("is_parking") == 1 else rollup_tri_state("is_parking")
    is_ground_shop = rollup_tri_state("is_ground_shop")

    if any_parking:
        is_parking = 1

    use_kinds = {d.use_kind for d in ok_derived if d.use_kind}
    use_conflict = None
    use_kind = None
    floor_plan_status = "ok"

    if len(use_kinds) > 1 or has_conflict:
        use_conflict = 1 if len(use_kinds) > 1 else None
        use_kind = None
        floor_plan_status = "conflict"
    elif len(use_kinds) == 1:
        use_kind = list(use_kinds)[0]

    # CRM use comparison
    if crm and use_kind:
        use_texts = [crm.property_purpose or "", crm.stat_function or "", crm.house_usage or ""]
        for ut in use_texts:
            ut = ut.strip()
            if not ut or ut.isdigit():
                continue
            chinese_words = {"住宅", "商铺", "底商", "商业", "写字楼", "办公", "车位", "车库", "仓库", "厂房", "仓储"}
            present_words = {w for w in chinese_words if w in ut}
            if present_words:
                if "商业" in present_words and "办公" in present_words:
                    if use_kind not in ("商铺", "写字楼", "商住"):
                        use_conflict = 1
                elif "住宅" in present_words and use_kind not in ("住宅", "商住"):
                    use_conflict = 1
                elif ("商铺" in present_words or "底商" in present_words or "商业" in present_words) and use_kind not in ("商铺", "商住"):
                    use_conflict = 1
                elif ("写字楼" in present_words or "办公" in present_words) and use_kind != "写字楼":
                    use_conflict = 1
                elif ("仓库" in present_words or "厂房" in present_words or "仓储" in present_words) and use_kind != "仓库":
                    use_conflict = 1
                elif ("车位" in present_words or "车库" in present_words) and use_kind != "车位":
                    use_conflict = 1

    if use_conflict == 1:
        use_kind = None
        is_ground_shop = None
        floor_plan_status = "conflict"

    # Rooms conflict
    rooms_conflict = None
    if crm and crm.layout:
        crm_rooms = parse_crm_layout(crm.layout)
        if crm_rooms:
            vis_bed = max([d.room_counts.get("bedroom") or 0 for d in ok_derived if d.room_counts and d.room_counts.get("bedroom")], default=0) if ok_derived else 0
            vis_liv = max([d.room_counts.get("living") or 0 for d in ok_derived if d.room_counts and d.room_counts.get("living")], default=0) if ok_derived else 0
            vis_kit = max([d.room_counts.get("kitchen") or 0 for d in ok_derived if d.room_counts and d.room_counts.get("kitchen")], default=0) if ok_derived else 0
            vis_bath = max([d.room_counts.get("bathroom") or 0 for d in ok_derived if d.room_counts and d.room_counts.get("bathroom")], default=0) if ok_derived else 0

            c_bed = crm_rooms.get("bedroom")
            c_liv = crm_rooms.get("living")
            c_kit = crm_rooms.get("kitchen")
            c_bath = crm_rooms.get("bathroom")

            conflict = False
            if c_bed is not None and vis_bed > 0 and c_bed != vis_bed:
                conflict = True
            if c_liv is not None and vis_liv > 0 and c_liv != vis_liv:
                conflict = True
            if c_bath is not None and vis_bath > 0 and c_bath != vis_bath:
                conflict = True
            if c_kit is not None and vis_kit is not None and vis_kit > 0 and c_kit != vis_kit:
                conflict = True
            if conflict:
                rooms_conflict = 1
                floor_plan_status = "conflict"

    balcony_counts = [d.balcony_count for d in ok_derived if d.balcony_count is not None]
    balcony_count = max(balcony_counts) if balcony_counts else None

    all_balcony_tokens = set()
    for d in ok_derived:
        if d.balcony_kinds:
            try:
                bk = json.loads(d.balcony_kinds)
                if isinstance(bk, list):
                    all_balcony_tokens.update(bk)
            except Exception:
                pass
    balcony_kinds = json.dumps(sorted(list(all_balcony_tokens)), ensure_ascii=False) if all_balcony_tokens else None

    garden_kinds = {d.garden_kind for d in ok_derived if d.garden_kind}
    garden_kind = list(garden_kinds)[0] if len(garden_kinds) == 1 else None

    garden_pos_set = {d.garden_position for d in ok_derived if d.garden_position}
    garden_position = list(garden_pos_set)[0] if len(garden_pos_set) == 1 else None

    shop_levels = {d.shop_level for d in ok_derived if d.shop_level is not None}
    if len(shop_levels) == 1:
        shop_level = next(iter(shop_levels))
    else:
        shop_level = None
        if len(shop_levels) > 1:
            is_ground_shop = None

    vision_status = "ready" if floor_plan_status in ("ok", "conflict") else "partial"

    return ListingVision(
        biz=biz,
        listing_id=listing_id,
        floor_plan_status=floor_plan_status,
        vision_status=vision_status,
        has_balcony=has_balcony,
        has_garden=has_garden,
        has_terrace=has_terrace,
        has_study=has_study,
        has_walk_in_closet=has_walk_in_closet,
        has_storage_room=has_storage_room,
        has_dining_room=has_dining_room,
        has_open_kitchen=has_open_kitchen,
        is_duplex=is_duplex,
        has_basement=has_basement,
        has_rooftop=has_rooftop,
        is_street_facing=is_street_facing,
        has_garage=has_garage,
        has_multipurpose_room=has_multipurpose_room,
        is_shop=is_shop,
        is_office=is_office,
        is_warehouse=is_warehouse,
        is_residential=is_residential,
        is_parking=is_parking,
        is_ground_shop=is_ground_shop,
        is_photo_not_plan=is_photo_not_plan,
        rooms_conflict=rooms_conflict,
        use_conflict=use_conflict,
        use_kind=use_kind,
        balcony_count=balcony_count,
        balcony_kinds=balcony_kinds,
        garden_kind=garden_kind,
        garden_position=garden_position,
        shop_level=shop_level,
        source_url=source_url,
        image_set_sha256=image_set_sha256,
        model_id=model_id,
        prompt_version=prompt_version,
        labeled_at=datetime.now(UTC).isoformat(),
        schema_version=schema_version or SCHEMA_VERSION,
        rules_version=rules_version or RULES_VERSION,
    )


def _download_content_as_jpeg(content: bytes) -> bytes:
    """Keep JPEG bytes unchanged; normalize verified static PNG inputs for the model contract."""
    if content.startswith(b"\xff\xd8"):
        return content
    if not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise _ImageProcessingError("download_not_jpeg")
    import io
    import warnings
    from PIL import Image, ImageOps

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content), formats=("PNG",)) as source:
                if source.width * source.height > 25_000_000:
                    raise _ImageProcessingError("download_too_many_pixels")
                if getattr(source, "n_frames", 1) != 1:
                    raise _ImageProcessingError("download_not_jpeg")
                source.load()
                image = ImageOps.exif_transpose(source)
                image.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
                if "A" in image.getbands() or "transparency" in image.info:
                    rgba = image.convert("RGBA")
                    rgb = Image.new("RGB", rgba.size, "white")
                    rgb.paste(rgba, mask=rgba.getchannel("A"))
                else:
                    rgb = image.convert("RGB")
                output = io.BytesIO()
                rgb.save(output, format="JPEG", quality=95, subsampling=0)
                result = output.getvalue()
                if len(result) > 5 * 1024 * 1024:
                    raise _ImageProcessingError("download_too_large")
                return result
    except _ImageProcessingError:
        raise
    except Exception:
        raise _ImageProcessingError("download_not_jpeg") from None


def _download_image_checked(url: str) -> bytes:
    if not url:
        raise _ImageProcessingError("download_empty_url")
    norm = normalize_image_url(url)
    # 商办 p.ke.com serves exact image paths; the legacy size suffix returns 404.
    host = urllib.parse.urlsplit(norm).hostname
    req_url = norm if host == "p.ke.com" else norm.rstrip("/") + ".800x.jpg"
    try:
        req = urllib.request.Request(req_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            content = resp.read(5 * 1024 * 1024 + 1)
            if len(content) > 5 * 1024 * 1024:
                raise _ImageProcessingError("download_too_large")
            return _download_content_as_jpeg(content)
    except _ImageProcessingError:
        raise
    except urllib.error.HTTPError as e:
        if e.code in (403, 404, 410, 415):
            raise _ImageProcessingError(f"download_http_{e.code}") from None
        if 400 <= e.code < 500:
            raise _ImageProcessingError("download_http_4xx") from None
        raise _ImageProcessingError("download_http_5xx") from None
    except Exception:
        raise _ImageProcessingError("download_network_error") from None


def default_download_image(url: str) -> bytes | None:
    try:
        return _download_image_checked(url)
    except _ImageProcessingError:
        return None


_MODEL_SEMAPHORE = threading.Semaphore(3)
_MODEL_RATE_LOCK = threading.Lock()
_MODEL_LAST_REQUEST = 0.0


def default_call_model(img_bytes: bytes, *, stop_event=None, min_request_interval=0., telemetry=None) -> tuple[str, str, list[str], dict] | None:
    messages = [
        {"role": "system", "content": PROMPT_TEXT},
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/jpeg;base64,{base64.b64encode(img_bytes).decode('utf-8')}"
                    },
                }
            ],
        },
    ]
    result = call_vision_chat_completion(
        messages,
        max_tokens=1024,
        semaphore=_MODEL_SEMAPHORE,
        rate_lock=_MODEL_RATE_LOCK,
        get_last_request=lambda: _MODEL_LAST_REQUEST,
        set_last_request=lambda ts: globals().__setitem__("_MODEL_LAST_REQUEST", ts),
        nim_model_id=_active_model_id() if MODEL_ID != MOMA_MODEL_ID else NIM_MODEL_ID,
        nim_user_agent="BeikeMicroservice-ArchiveVision/1.0",
        stop_event=stop_event,
        min_request_interval=min_request_interval,
        telemetry=telemetry,
    )
    if result is None:
        return None
    parsed, _recorded_model = result
    if set(parsed.keys()) != {"image_kind", "readability", "labels"}:
        return None
    kind = parsed.get("image_kind")
    # Live Moma responses use the English schema synonym for non-plan images.
    if kind == "other":
        kind = "其他"
        parsed = {**parsed, "image_kind": kind}
    readability = parsed.get("readability")
    labels = parsed.get("labels")
    if kind not in ("户型图", "实拍", "其他", "unknown"):
        return None
    if readability not in ("readable", "partial", "unreadable", "no_text"):
        return None
    if not isinstance(labels, list) or not all(isinstance(l, str) for l in labels):
        return None
    return str(kind), str(readability), list(labels), parsed


def _preflight_source_db(db_path: str | None) -> None:
    if not db_path:
        return
    p = Path(db_path)
    if not p.exists():
        raise FileNotFoundError(f"Archive database not found: {db_path}")
    try:
        resolved = p.resolve().as_posix()
        uri = f"file:{resolved}?mode=ro&query_only=true"
        with sqlite3.connect(uri, uri=True) as conn:
            cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='listing_current'")
            if not cursor.fetchone():
                raise sqlite3.DatabaseError(f"Table listing_current missing in source DB: {db_path}")
    except Exception as e:
        if isinstance(e, (FileNotFoundError, sqlite3.DatabaseError)):
            raise
        raise sqlite3.DatabaseError(f"Failed to read source DB {db_path}: {e}") from e


class ArchiveVisionLock:
    """Nonblocking OS lock; never remove the inode while another process waits."""

    def __init__(self, lock_path: Path):
        self.lock_path = lock_path
        self.fd = None

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            if os.name == 'nt':
                import msvcrt
                if os.fstat(self.fd).st_size == 0:
                    os.write(self.fd, b'0')
                os.lseek(self.fd, 0, os.SEEK_SET)
                msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.release()
            return False

    def release(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def _source_rows(path, after='', upper=None, size=500, listing_id=None):
    """Close the read connection before any network call or vision write."""
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        columns = {r['name'] for r in conn.execute('PRAGMA table_info(listing_current)')}
        active = 'is_active' if 'is_active' in columns else '1 AS is_active'
        if listing_id is not None:
            sql = f'SELECT listing_id,payload_json,{active} FROM listing_current WHERE listing_id=?'
            return [dict(r) for r in conn.execute(sql, (listing_id,))]
        if upper is None:
            return conn.execute('SELECT MAX(listing_id) FROM listing_current').fetchone()[0] or ''
        sql = f'SELECT listing_id,payload_json,{active} FROM listing_current WHERE listing_id>? AND listing_id<=? ORDER BY listing_id LIMIT ?'
        return [dict(r) for r in conn.execute(sql, (after, upper, size))]
    finally:
        conn.close()


def _payload(row):
    try:
        value = json.loads(row['payload_json'])
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def _active_model_id() -> str:
    return active_model_id_for(MODEL_ID)


def _allows_legacy_nim_cache() -> bool:
    return MODEL_ID == MOMA_MODEL_ID and resolve_vision_provider() == PROVIDER_MOMA


def _current_observation(obs):
    if not obs:
        return False
    if obs.get('prompt_version') != PROMPT_VERSION or obs.get('schema_version') not in (None, SCHEMA_VERSION):
        return False
    obs_model = obs.get('model_id')
    if obs_model == _active_model_id():
        return True
    if _allows_legacy_nim_cache() and obs_model == NIM_MODEL_ID and obs.get('status') in ('ok', 'miss'):
        return True
    return False


def _source_active_ids(path, listing_ids):
    if not listing_ids:
        return set()
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        columns = {r['name'] for r in conn.execute('PRAGMA table_info(listing_current)')}
        active_clause = ' AND is_active != 0' if 'is_active' in columns else ''
        placeholders = ','.join('?' for _ in listing_ids)
        sql = f'SELECT listing_id FROM listing_current WHERE listing_id IN ({placeholders}){active_clause}'
        return {r['listing_id'] for r in conn.execute(sql, tuple(listing_ids))}
    finally:
        conn.close()


def _publish_listing(store, biz, listing_id, payload, force_stale=False, *, conn=None, skip_unobserved_new=False):
    refs = extract_image_refs(payload, biz)
    observations, pairs = [], []
    unsettled = force_stale
    for ref in refs:
        obs = store.get_observation(ref.image_url, conn=conn)
        observations.append(obs)
        if not _current_observation(obs) or obs.get('status') not in ('ok', 'miss', 'error'):
            unsettled = True
        if not obs or obs.get('status') == 'error':
            derived = Derived('unknown', 'no_text', [], 'error')
        else:
            labels = json.loads(obs.get('labels_json') or '[]')
            derived = derive_labels(obs.get('image_kind') or 'unknown', obs.get('readability') or 'no_text', labels)
        pairs.append((ref, derived))
    if skip_unobserved_new and refs and all(o is None for o in observations):
        if conn is not None:
            exists = conn.execute('SELECT 1 FROM listing_vision WHERE biz=? AND listing_id=?', (biz, listing_id)).fetchone()
        else:
            exists = store.get_listing_vision(biz, listing_id)
        if not exists:
            return
    store.update_image_links(biz, listing_id, [(r.image_url, r.source) for r in refs], conn=conn)
    result = asdict(rollup_listing(pairs, crm=extract_crm_hints(payload, biz), observations=observations))
    result.pop('biz', None)
    result.pop('listing_id', None)
    result['image_set_sha256'] = image_set_fingerprint([r.image_url for r in refs])
    if unsettled:
        result['vision_status'] = 'stale'
    store.upsert_listing_vision(biz, listing_id, result, conn=conn)


def _inactive(store, biz, listing_id):
    with store._connect() as conn:
        conn.execute("UPDATE listing_vision SET vision_status='inactive' WHERE biz=? AND listing_id=?", (biz, listing_id))


def _reconcile_vision_page(
    store: ArchiveVisionStore,
    biz: str,
    path: str,
    *,
    table: str,
    status_col: str,
    meta_prefix: str,
    sync_links_fn: Callable[[ArchiveVisionStore, str, str, dict], None],
    inactive_fn: Callable[[ArchiveVisionStore, str, str], None],
    size: int = 64,
) -> None:
    """Check old vision IDs explicitly; a missing scan-page ID proves nothing."""
    after = store.get_meta(meta_prefix + biz) or ''
    with store._connect() as conn:
        rows = [
            (r[0], r[1])
            for r in conn.execute(
                f"SELECT listing_id, {status_col} FROM {table} WHERE biz=? AND listing_id>? ORDER BY listing_id LIMIT ?",
                (biz, after, size),
            )
        ]
    for listing_id, status_val in rows:
        if status_val == 'inactive':
            continue
        current = _source_rows(path, listing_id=listing_id)
        if not current or not current[0]['is_active']:
            inactive_fn(store, biz, listing_id)
        else:
            sync_links_fn(store, biz, listing_id, _payload(current[0]))
    store.set_meta(meta_prefix + biz, rows[-1][0] if len(rows) == size else '')


def _reconcile_page(store, biz, path, size=64):
    """Check old vision IDs explicitly; a missing scan-page ID proves nothing."""
    _reconcile_vision_page(
        store,
        biz,
        path,
        table='listing_vision',
        status_col='vision_status',
        meta_prefix='reconcile:',
        sync_links_fn=lambda st, b, lid, payload: st.update_image_links(
            b, lid, [(r.image_url, r.source) for r in extract_image_refs(payload, b)]
        ),
        inactive_fn=_inactive,
        size=size,
    )


def _process_image(store, ref, metrics, downloader, model_caller, offline=False):
    obs = store.get_observation(ref.image_url)
    if _current_observation(obs) and obs.get('status') in ('ok', 'miss'):
        metrics['cache_hit'] += 1
        metrics['url_cache_hit'] = metrics.get('url_cache_hit', 0) + 1
        return True
    if offline:
        return True
    if _current_observation(obs) and obs.get('status') == 'error':
        cooldown_seconds = (
            PERMANENT_ERROR_COOLDOWN_SECONDS
            if obs.get('error') in PERMANENT_ERROR_CODES
            else TRANSIENT_ERROR_COOLDOWN_SECONDS
        )
        try:
            age = (datetime.now(UTC) - datetime.fromisoformat(obs['labeled_at'])).total_seconds()
            if age < cooldown_seconds:
                metrics['cooldown'] += 1
                return True
        except (ValueError, TypeError, KeyError):
            pass
    if metrics['budget'] is not None and metrics['attempted'] >= metrics['budget']:
        metrics['pending'] += 1
        return False
    metrics['attempted'] += 1
    active_model = _active_model_id()
    values = dict(model_id=active_model, prompt_version=PROMPT_VERSION, schema_version=SCHEMA_VERSION,
                  rules_version=RULES_VERSION, labeled_at=datetime.now(UTC).isoformat(), error=None)
    try:
        if downloader is default_download_image:
            blob = _download_image_checked(ref.image_url)
        else:
            blob = downloader(ref.image_url)
            if not blob:
                raise _ImageProcessingError('download_failed')
            if not blob.startswith(b'\xff\xd8'):
                raise _ImageProcessingError('download_not_jpeg')
        values['image_sha256'] = hashlib.sha256(blob).hexdigest()
        allowed_models = (active_model, NIM_MODEL_ID) if _allows_legacy_nim_cache() else (active_model,)
        placeholders = ','.join('?' for _ in allowed_models)
        with store._connect() as conn:
            cached = conn.execute(
                f"SELECT * FROM image_observation WHERE image_sha256=? AND model_id IN ({placeholders}) "
                "AND prompt_version=? AND (schema_version=? OR schema_version IS NULL) AND status IN ('ok','miss') LIMIT 1",
                (values['image_sha256'], *allowed_models, PROMPT_VERSION, SCHEMA_VERSION),
            ).fetchone()
        if cached:
            kind, readability, labels = cached['image_kind'], cached['readability'], json.loads(cached['labels_json'] or '[]')
            if cached['model_id']:
                values['model_id'] = cached['model_id']
            metrics['cache_hit'] += 1
            metrics['sha_cache_hit'] = metrics.get('sha_cache_hit', 0) + 1
        else:
            clear_last_response_model()
            response = model_caller(blob)
            recorded_model = consume_last_response_model()
            if response is None:
                raise _ImageProcessingError('model_call_failed')
            if recorded_model and MODEL_ID == MOMA_MODEL_ID:
                values['model_id'] = recorded_model
            kind, readability, labels, _ = response
        derived = derive_labels(kind, readability, labels)
        values.update(image_kind=kind, readability=readability, labels_json=json.dumps(labels, ensure_ascii=False),
                      derived_json=json.dumps(asdict(derived), ensure_ascii=False), status=derived.status)
        metrics['success' if derived.status == 'ok' else 'miss'] += 1
    except _ImageProcessingError as err:
        values.update(status='error', error=err.code, image_kind=None, readability=None,
                      labels_json=None, derived_json=None)
        metrics['error'] += 1
        metrics['has_failure'] = True
    except Exception:
        # Exceptions may contain keys, full response bodies or URLs. Persist only a fixed code.
        values.update(status='error', error='image_processing_failed', image_kind=None, readability=None,
                      labels_json=None, derived_json=None)
        metrics['error'] += 1
        metrics['has_failure'] = True
    store.upsert_observation(ref.image_url, **values)
    return True


def _new_metrics(budget=None):
    return dict(success=0, miss=0, error=0, cache_hit=0, url_cache_hit=0, sha_cache_hit=0, pending=0, cooldown=0,
                attempted=0, scanned=0, has_failure=False, budget=budget, pass_complete=False)


def _source_pairs(
    rental_db: str | None,
    sale_db: str | None,
    commercial_rental_db: str | None = None,
    commercial_sale_db: str | None = None,
) -> list[tuple[str, str]]:
    return [
        (biz, path)
        for biz, path in (
            ('rent', rental_db),
            ('sale', sale_db),
            ('commercial_rental', commercial_rental_db),
            ('commercial_sale', commercial_sale_db),
        )
        if path
    ]


def _source_file_sig(path: str) -> list[int]:
    """Return a cheap file/WAL change signature for ``path`` without taking SQLite locks."""
    db_path = Path(path)
    wal_path = Path(str(path) + '-wal')
    try:
        st = db_path.stat()
        db_mtime, db_size = st.st_mtime_ns, st.st_size
    except OSError:
        return []
    change_counter = 0
    try:
        with db_path.open('rb') as fh:
            header = fh.read(28)
            if len(header) >= 28 and header[:16] == b'SQLite format 3\x00':
                change_counter = int.from_bytes(header[24:28], 'big')
    except OSError:
        pass
    wal_mtime, wal_size, wal_seq, wal_salts = 0, 0, 0, 0
    try:
        if wal_path.is_file():
            wst = wal_path.stat()
            wal_mtime, wal_size = wst.st_mtime_ns, wst.st_size
            if wal_size >= 24:
                with wal_path.open('rb') as fh:
                    whead = fh.read(24)
                    if len(whead) >= 24:
                        wal_seq = int.from_bytes(whead[12:16], 'big')
                        wal_salts = int.from_bytes(whead[16:24], 'big')
    except OSError:
        pass
    return [db_mtime, db_size, change_counter, wal_mtime, wal_size, wal_seq, wal_salts]


def _source_schema_info_conn(conn: sqlite3.Connection) -> dict[str, bool]:
    columns = {r['name'] for r in conn.execute('PRAGMA table_info(listing_current)')}
    has_snapshot = (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='listing_snapshot'").fetchone()
        is not None
    )
    return {
        'has_active': 'is_active' in columns,
        'has_detail_at': 'detail_captured_at' in columns,
        'has_last_seen': 'last_seen_at' in columns,
        'has_snapshot': has_snapshot,
    }


def _source_schema_info(path: str) -> dict[str, bool]:
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        return _source_schema_info_conn(conn)
    finally:
        conn.close()


def _capture_source_watermarks(path: str) -> dict[str, Any]:
    """Capture source watermarks without reading ``payload_json``.

    ``db_sig`` is sampled before opening SQLite so concurrent commits can never
    advance ``db_sig`` past the queried snapshot.
    """
    db_sig = _source_file_sig(path)
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        schema = _source_schema_info_conn(conn)
        snapshot_id = (
            int(conn.execute('SELECT COALESCE(MAX(id), 0) FROM listing_snapshot').fetchone()[0] or 0)
            if schema['has_snapshot']
            else None
        )
        detail_at, detail_id, detail_count = '', '', 0
        if schema['has_detail_at']:
            row = conn.execute(
                "SELECT COALESCE(MAX(detail_captured_at), '') AS max_dt, "
                "COALESCE(SUM(CASE WHEN detail_captured_at IS NOT NULL THEN 1 ELSE 0 END), 0) AS cnt "
                "FROM listing_current"
            ).fetchone()
            detail_at = str(row['max_dt'] or '')
            detail_count = int(row['cnt'] or 0)
            if detail_at:
                id_row = conn.execute(
                    "SELECT COALESCE(MAX(listing_id), '') FROM listing_current WHERE detail_captured_at = ?",
                    (detail_at,),
                ).fetchone()
                detail_id = str(id_row[0] or '') if id_row else ''
        seen_at, seen_id = '', ''
        if not schema['has_snapshot'] and schema['has_last_seen']:
            s_row = conn.execute(
                "SELECT COALESCE(MAX(last_seen_at), '') FROM listing_current"
            ).fetchone()
            seen_at = str(s_row[0] or '') if s_row else ''
            if seen_at:
                sid_row = conn.execute(
                    "SELECT COALESCE(MAX(listing_id), '') FROM listing_current WHERE last_seen_at = ?",
                    (seen_at,),
                ).fetchone()
                seen_id = str(sid_row[0] or '') if sid_row else ''
        return {
            'db_sig': db_sig,
            'snapshot_id': snapshot_id,
            'detail_at': detail_at,
            'detail_id': detail_id,
            'detail_count': detail_count,
            'seen_at': seen_at,
            'seen_id': seen_id,
        }
    finally:
        conn.close()


def _open_vision_with_source_ro(
    vision_db: str, source_path: str, vision_table: str
) -> sqlite3.Connection | None:
    if not Path(vision_db).is_file():
        return None
    conn = sqlite3.connect(Path(vision_db).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (vision_table,)
        ).fetchone()
        if not exists:
            conn.close()
            return None
        conn.execute('ATTACH DATABASE ? AS source_db', (Path(source_path).resolve().as_uri() + '?mode=ro',))
        return conn
    except Exception:
        conn.close()
        raise


def _reconcile_inactive_from_source(
    store: ArchiveVisionStore,
    vision_table: str,
    status_col: str,
    biz: str,
    source_path: str,
    has_active: bool,
    inactive_fn: Callable[[ArchiveVisionStore, str, str], None],
    limit: int = 64,
) -> int:
    conn = _open_vision_with_source_ro(store.db_path, source_path, vision_table)
    if conn is None:
        return 0
    try:
        inactive_pred = 's.listing_id IS NULL OR s.is_active = 0' if has_active else 's.listing_id IS NULL'
        sql = (
            f"SELECT v.listing_id FROM {vision_table} v "
            f"LEFT JOIN source_db.listing_current s ON s.listing_id = v.listing_id "
            f"WHERE v.biz = ? AND v.{status_col} != 'inactive' AND ({inactive_pred}) "
            f"ORDER BY v.listing_id LIMIT ?"
        )
        ids = [r[0] for r in conn.execute(sql, (biz, limit))]
    finally:
        conn.close()
    for lid in ids:
        inactive_fn(store, biz, lid)
    return len(ids)


def _has_unseen_or_inactive_active(
    vision_db: str,
    vision_table: str,
    status_col: str,
    biz: str,
    source_path: str,
    has_active: bool,
) -> bool:
    conn = _open_vision_with_source_ro(vision_db, source_path, vision_table)
    active_clause = 's.is_active != 0' if has_active else '1=1'
    if conn is None:
        src = sqlite3.connect(Path(source_path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
        try:
            src.execute('PRAGMA query_only=ON')
            where = 'WHERE is_active != 0' if has_active else ''
            return src.execute(f'SELECT 1 FROM listing_current {where} LIMIT 1').fetchone() is not None
        finally:
            src.close()
    try:
        sql = (
            f"SELECT 1 FROM source_db.listing_current s "
            f"LEFT JOIN {vision_table} v ON v.biz = ? AND v.listing_id = s.listing_id "
            f"WHERE {active_clause} AND (v.listing_id IS NULL OR v.{status_col} = 'inactive') "
            f"LIMIT 1"
        )
        return conn.execute(sql, (biz,)).fetchone() is not None
    finally:
        conn.close()


def _fetch_rows_by_ids(path: str, listing_ids: list[str]) -> list[dict[str, Any]]:
    if not listing_ids:
        return []
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        columns = {r['name'] for r in conn.execute('PRAGMA table_info(listing_current)')}
        active = 'is_active' if 'is_active' in columns else '1 AS is_active'
        by_id: dict[str, dict[str, Any]] = {}
        for idx in range(0, len(listing_ids), 500):
            chunk = listing_ids[idx:idx + 500]
            placeholders = ','.join('?' for _ in chunk)
            sql = f'SELECT listing_id, payload_json, {active} FROM listing_current WHERE listing_id IN ({placeholders})'
            for r in conn.execute(sql, tuple(chunk)):
                by_id[r['listing_id']] = dict(r)
        return [by_id[lid] for lid in listing_ids if lid in by_id]
    finally:
        conn.close()


def _fetch_unseen_or_inactive_rows(
    vision_db: str,
    vision_table: str,
    status_col: str,
    biz: str,
    source_path: str,
    after: str,
    size: int,
    resume_id: str | None,
    has_active: bool,
) -> tuple[list[dict[str, Any]], bool]:
    conn = _open_vision_with_source_ro(vision_db, source_path, vision_table)
    active_clause = 's.is_active != 0' if has_active else '1=1'
    if conn is None:
        rows = _source_rows(source_path, after, _source_rows(source_path), size)
        return rows, len(rows) < size
    try:
        if resume_id:
            sql = (
                f"SELECT s.listing_id FROM source_db.listing_current s "
                f"LEFT JOIN {vision_table} v ON v.biz = ? AND v.listing_id = s.listing_id "
                f"WHERE {active_clause} AND (v.listing_id IS NULL OR v.{status_col} = 'inactive' OR s.listing_id = ?) "
                f"AND s.listing_id > ? ORDER BY s.listing_id LIMIT ?"
            )
            ids = [r[0] for r in conn.execute(sql, (biz, resume_id, after, size))]
        else:
            sql = (
                f"SELECT s.listing_id FROM source_db.listing_current s "
                f"LEFT JOIN {vision_table} v ON v.biz = ? AND v.listing_id = s.listing_id "
                f"WHERE {active_clause} AND (v.listing_id IS NULL OR v.{status_col} = 'inactive') "
                f"AND s.listing_id > ? ORDER BY s.listing_id LIMIT ?"
            )
            ids = [r[0] for r in conn.execute(sql, (biz, after, size))]
    finally:
        conn.close()
    is_short = len(ids) < size
    return _fetch_rows_by_ids(source_path, ids), is_short


def _has_delta_ts(path: str, col: str, after_at: str, after_id: str) -> bool:
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    try:
        conn.execute('PRAGMA query_only=ON')
        sql = (
            f"SELECT 1 FROM listing_current WHERE {col} IS NOT NULL AND {col} != '' "
            f"AND ({col} > ? OR ({col} = ? AND listing_id > ?)) LIMIT 1"
        )
        return conn.execute(sql, (after_at, after_at, after_id)).fetchone() is not None
    finally:
        conn.close()


def _fetch_delta_ts_rows(
    path: str, col: str, after_at: str, after_id: str, size: int
) -> tuple[list[dict[str, Any]], bool]:
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        columns = {r['name'] for r in conn.execute('PRAGMA table_info(listing_current)')}
        active = 'is_active' if 'is_active' in columns else '1 AS is_active'
        sql = (
            f"SELECT listing_id, payload_json, {active}, {col} "
            f"FROM listing_current WHERE {col} IS NOT NULL AND {col} != '' "
            f"AND ({col} > ? OR ({col} = ? AND listing_id > ?)) "
            f"ORDER BY {col} ASC, listing_id ASC LIMIT ?"
        )
        rows = [dict(r) for r in conn.execute(sql, (after_at, after_at, after_id, size))]
        return rows, len(rows) < size
    finally:
        conn.close()


def _fetch_delta_snapshot_rows(
    path: str, after_snap_id: int, size: int
) -> tuple[list[dict[str, Any]], bool]:
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA query_only=ON')
        snap_rows = conn.execute(
            'SELECT id, listing_id FROM listing_snapshot WHERE id > ? ORDER BY id ASC LIMIT ?',
            (after_snap_id, size),
        ).fetchall()
        is_short = len(snap_rows) < size
        if not snap_rows:
            return [], is_short
        latest_by_id: dict[str, int] = {}
        for sr in snap_rows:
            latest_by_id[sr['listing_id']] = int(sr['id'])
        ordered = sorted(latest_by_id.items(), key=lambda kv: kv[1])
        columns = {r['name'] for r in conn.execute('PRAGMA table_info(listing_current)')}
        active = 'is_active' if 'is_active' in columns else '1 AS is_active'
        lids = [lid for lid, _ in ordered]
        by_id: dict[str, dict[str, Any]] = {}
        for idx in range(0, len(lids), 500):
            chunk = lids[idx:idx + 500]
            placeholders = ','.join('?' for _ in chunk)
            sql = f'SELECT listing_id, payload_json, {active} FROM listing_current WHERE listing_id IN ({placeholders})'
            for r in conn.execute(sql, tuple(chunk)):
                by_id[r['listing_id']] = dict(r)
        out: list[dict[str, Any]] = []
        for lid, snap_id in ordered:
            row = dict(by_id[lid]) if lid in by_id else {'listing_id': lid, 'is_active': 0, 'payload_json': '{}'}
            row['_snapshot_id'] = snap_id
            out.append(row)
        return out, is_short
    finally:
        conn.close()


def _snapshot_id_before(path: str, cutoff_iso: str) -> int:
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    try:
        conn.execute('PRAGMA query_only=ON')
        row = conn.execute(
            'SELECT COALESCE(MAX(id), 0) FROM listing_snapshot WHERE captured_at < ?',
            (cutoff_iso,),
        ).fetchone()
        return int(row[0] or 0) if row else 0
    finally:
        conn.close()


def _init_source_state(path: str) -> dict[str, Any]:
    wm = _capture_source_watermarks(path)
    upper = _source_rows(path)
    return {
        'after': '',
        'upper': upper,
        'done': False,
        'mode': 'scan',
        'wm': wm,
        'scanned_sig': wm['db_sig'],
    }


def _upgrade_legacy_done_source(
    store: ArchiveVisionStore, biz: str, path: str, item: dict[str, Any], *, vision_table: str
) -> None:
    """Anchor an existing legacy ``done=True`` source so missed inserts/details are picked up."""
    max_labeled = None
    if Path(store.db_path).is_file():
        with store._connect() as conn:
            row = conn.execute(
                f'SELECT MAX(labeled_at) FROM {vision_table} WHERE biz = ?', (biz,)
            ).fetchone()
            max_labeled = row[0] if row else None
    cutoff: str | None = None
    if isinstance(max_labeled, str) and max_labeled:
        try:
            dt = datetime.fromisoformat(max_labeled.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            cutoff = (dt.astimezone(UTC) - timedelta(hours=2)).isoformat()
        except ValueError:
            cutoff = None
    if cutoff is None:
        item.clear()
        item.update(_init_source_state(path))
        return
    wm_now = _capture_source_watermarks(path)
    schema = _source_schema_info(path)
    item['wm'] = {
        'db_sig': [],
        'snapshot_id': _snapshot_id_before(path, cutoff) if schema['has_snapshot'] else None,
        'detail_at': cutoff if schema['has_detail_at'] else '',
        'detail_id': '',
        'detail_count': wm_now['detail_count'],
        'seen_at': cutoff if (not schema['has_snapshot'] and schema['has_last_seen']) else '',
        'seen_id': '',
    }
    item['scanned_sig'] = []
    item['mode'] = 'scan'
    item['done'] = False


def _advance_source_phase(
    store: ArchiveVisionStore,
    biz: str,
    path: str,
    item: dict[str, Any],
    *,
    vision_table: str,
    status_col: str,
    inactive_fn: Callable[[ArchiveVisionStore, str, str], None],
    from_done: bool = False,
) -> bool:
    """Advance an exhausted or done source to the next pending delta phase, or mark done."""
    sig = _source_file_sig(path)
    wm = item.get('wm')
    if wm is None:
        if from_done:
            _upgrade_legacy_done_source(store, biz, path, item, vision_table=vision_table)
            wm = item.get('wm')
            if item.get('mode') == 'scan' and not item.get('done') and wm and wm.get('db_sig'):
                return True
        else:
            wm_now = _capture_source_watermarks(path)
            item['wm'] = wm_now
            item['scanned_sig'] = wm_now['db_sig']
            item['done'] = True
            return False

    assert wm is not None
    if sig == wm.get('db_sig'):
        item['done'] = True
        return False

    current_wm = _capture_source_watermarks(path)
    schema = _source_schema_info(path)
    target_sig = current_wm['db_sig']

    _reconcile_inactive_from_source(
        store,
        vision_table,
        status_col,
        biz,
        path,
        schema['has_active'],
        inactive_fn,
        limit=64,
    )

    if schema['has_snapshot']:
        snap_after = wm.get('snapshot_id') or 0
        if (current_wm.get('snapshot_id') or 0) > snap_after:
            item['mode'] = 'delta_snapshot'
            item['delta_snapshot_id'] = snap_after
            item['delta_sig'] = target_sig
            item['done'] = False
            return True

    if schema['has_detail_at']:
        d_at = wm.get('detail_at', '')
        d_id = wm.get('detail_id', '')
        if _has_delta_ts(path, 'detail_captured_at', d_at, d_id):
            item['mode'] = 'delta_detail'
            item['delta_detail_at'] = d_at
            item['delta_detail_id'] = d_id
            wm['detail_count'] = current_wm['detail_count']
            item['delta_sig'] = target_sig
            item['done'] = False
            return True
        if current_wm['detail_count'] > wm.get('detail_count', 0):
            wm['detail_at'] = ''
            wm['detail_id'] = ''
            wm['detail_count'] = current_wm['detail_count']
            item['mode'] = 'delta_detail'
            item['delta_detail_at'] = ''
            item['delta_detail_id'] = ''
            item['delta_sig'] = target_sig
            item['done'] = False
            return True

    if _has_unseen_or_inactive_active(
        store.db_path, vision_table, status_col, biz, path, schema['has_active']
    ):
        item['mode'] = 'delta_unseen'
        item['delta_after'] = ''
        item['delta_sig'] = target_sig
        item['done'] = False
        return True

    if not schema['has_snapshot']:
        if schema['has_last_seen']:
            s_at = wm.get('seen_at', '')
            s_id = wm.get('seen_id', '')
            if _has_delta_ts(path, 'last_seen_at', s_at, s_id):
                item['mode'] = 'delta_seen'
                item['delta_seen_at'] = s_at
                item['delta_seen_id'] = s_id
                item['delta_sig'] = target_sig
                item['done'] = False
                return True
        if item.get('delta_sig') != target_sig and item.get('scanned_sig') != target_sig:
            upper = _source_rows(path)
            item['mode'] = 'scan'
            item['after'] = ''
            item['upper'] = upper
            item['wm'] = current_wm
            item['scanned_sig'] = target_sig
            item.pop('delta_sig', None)
            item['done'] = upper == ''
            return not item['done']

    item['wm'] = current_wm
    item['scanned_sig'] = target_sig
    item.pop('delta_sig', None)
    item['done'] = True
    return False


def _fill_source_page(
    store: ArchiveVisionStore,
    biz: str,
    path: str,
    item: dict[str, Any],
    max_rows: int,
    *,
    vision_table: str,
    status_col: str,
    inactive_fn: Callable[[ArchiveVisionStore, str, str], None],
) -> tuple[deque[dict[str, Any]], bool, int] | None:
    if max_rows <= 0:
        return None
    schema = _source_schema_info(path)
    for _ in range(5):
        if item.get('done'):
            return None
        mode = item.get('mode', 'scan')
        resume_id = item.get('resume_id')
        if mode == 'delta_snapshot':
            rows, is_short = _fetch_delta_snapshot_rows(path, item.get('delta_snapshot_id', 0), max_rows)
        elif mode == 'delta_detail':
            rows, is_short = _fetch_delta_ts_rows(
                path, 'detail_captured_at', item.get('delta_detail_at', ''), item.get('delta_detail_id', ''), max_rows
            )
        elif mode == 'delta_unseen':
            rows, is_short = _fetch_unseen_or_inactive_rows(
                store.db_path,
                vision_table,
                status_col,
                biz,
                path,
                item.get('delta_after', ''),
                max_rows,
                resume_id,
                schema['has_active'],
            )
        elif mode == 'delta_seen':
            rows, is_short = _fetch_delta_ts_rows(
                path, 'last_seen_at', item.get('delta_seen_at', ''), item.get('delta_seen_id', ''), max_rows
            )
        else:
            rows = _source_rows(path, item['after'], item['upper'], max_rows)
            is_short = len(rows) < max_rows

        if resume_id and not any(r['listing_id'] == resume_id for r in rows):
            cur = _source_rows(path, listing_id=resume_id)
            if not cur or not cur[0]['is_active']:
                inactive_fn(store, biz, resume_id)
                item.pop('resume_id', None)
            else:
                rows = [cur[0]] + rows
                is_short = is_short and len(rows) < max_rows

        if rows:
            return deque(rows), is_short, len(rows)

        _advance_source_phase(
            store,
            biz,
            path,
            item,
            vision_table=vision_table,
            status_col=status_col,
            inactive_fn=inactive_fn,
            from_done=False,
        )
    return None


def _advance_source_cursor(item: dict[str, Any], row: dict[str, Any], listing_id: str) -> bool:
    """Update mode-specific cursor after a row finishes. Returns True if current phase reached a known bound."""
    item.pop('resume_id', None)
    mode = item.get('mode', 'scan')
    if mode == 'delta_snapshot':
        snap_id = row.get('_snapshot_id')
        if snap_id is not None:
            item['delta_snapshot_id'] = snap_id
            item.setdefault('wm', {})['snapshot_id'] = snap_id
        return False
    if mode == 'delta_detail':
        d_at = row.get('detail_captured_at') or ''
        if d_at:
            item['delta_detail_at'] = d_at
            item['delta_detail_id'] = listing_id
            wm = item.setdefault('wm', {})
            wm['detail_at'] = d_at
            wm['detail_id'] = listing_id
        return False
    if mode == 'delta_unseen':
        item['delta_after'] = listing_id
        return False
    if mode == 'delta_seen':
        s_at = row.get('last_seen_at') or ''
        if s_at:
            item['delta_seen_at'] = s_at
            item['delta_seen_id'] = listing_id
            wm = item.setdefault('wm', {})
            wm['seen_at'] = s_at
            wm['seen_id'] = listing_id
        return False
    item['after'] = listing_id
    return listing_id >= item['upper']


def _prepare_scan_state(
    store: ArchiveVisionStore,
    state_key: str,
    sources: list[tuple[str, str]],
    scan_size: int,
    *,
    vision_table: str,
    status_col: str,
    inactive_fn: Callable[[ArchiveVisionStore, str, str], None],
    reconcile_fn: Callable[[ArchiveVisionStore, str, str], None],
) -> tuple[dict[str, Any], dict[str, tuple[deque[dict[str, Any]], bool]], dict[str, int]]:
    raw = store.get_meta(state_key)
    state = json.loads(raw) if raw else None
    if not state or all(s['done'] for s in state['sources'].values()):
        state = {'next': 0, 'sources': {b: _init_source_state(p) for b, p in sources}}
    pages: dict[str, tuple[deque[dict[str, Any]], bool]] = {}
    loaded_counts: dict[str, int] = {b: 0 for b, _ in sources}
    for biz, path in sources:
        reconcile_fn(store, biz, path)
        item = state['sources'][biz]
        if item.get('wm') is None and not item.get('done'):
            wm_now = _capture_source_watermarks(path)
            item.setdefault('mode', 'scan')
            item['wm'] = wm_now
            item['scanned_sig'] = wm_now['db_sig']
        if item.get('done'):
            _advance_source_phase(
                store,
                biz,
                path,
                item,
                vision_table=vision_table,
                status_col=status_col,
                inactive_fn=inactive_fn,
                from_done=True,
            )
        if item.get('done'):
            continue
        loaded = _fill_source_page(
            store,
            biz,
            path,
            item,
            scan_size,
            vision_table=vision_table,
            status_col=status_col,
            inactive_fn=inactive_fn,
        )
        if loaded is not None:
            buf, is_short, n_loaded = loaded
            pages[biz] = (buf, is_short)
            loaded_counts[biz] += n_loaded
    return state, pages, loaded_counts


def _finish_or_refill_source_page(
    store: ArchiveVisionStore,
    biz: str,
    path: str,
    item: dict[str, Any],
    pages: dict[str, tuple[deque[dict[str, Any]], bool]],
    loaded_counts: dict[str, int],
    scan_size: int,
    *,
    is_short: bool,
    reached_bound: bool,
    allow_refill: bool,
    vision_table: str,
    status_col: str,
    inactive_fn: Callable[[ArchiveVisionStore, str, str], None],
) -> None:
    pages.pop(biz, None)
    if not (is_short or reached_bound):
        return
    _advance_source_phase(
        store,
        biz,
        path,
        item,
        vision_table=vision_table,
        status_col=status_col,
        inactive_fn=inactive_fn,
        from_done=False,
    )
    if allow_refill and not item.get('done') and loaded_counts[biz] < scan_size:
        loaded = _fill_source_page(
            store,
            biz,
            path,
            item,
            scan_size - loaded_counts[biz],
            vision_table=vision_table,
            status_col=status_col,
            inactive_fn=inactive_fn,
        )
        if loaded is not None:
            buf, sub_short, n_loaded = loaded
            loaded_counts[biz] += n_loaded
            pages[biz] = (buf, sub_short)


def _batch(
    rental_db,
    sale_db,
    vision_db,
    budget,
    scan_size,
    downloader,
    model_caller,
    stop_event=None,
    offline=False,
    *,
    commercial_rental_db: str | None = None,
    commercial_sale_db: str | None = None,
):
    store = ArchiveVisionStore(vision_db)
    metrics = _new_metrics(budget)
    sources = _source_pairs(rental_db, sale_db, commercial_rental_db, commercial_sale_db)
    state_key = 'scan-v2:' + hashlib.sha256(json.dumps(sources).encode()).hexdigest()[:16]
    state, pages, loaded_counts = _prepare_scan_state(
        store,
        state_key,
        sources,
        scan_size,
        vision_table='listing_vision',
        status_col='vision_status',
        inactive_fn=_inactive,
        reconcile_fn=_reconcile_page,
    )
    while metrics['scanned'] < scan_size:
        if stop_event and stop_event.is_set():
            break
        available = [i for i, (b, _) in enumerate(sources) if b in pages]
        if not available:
            break
        index = next((i for i in available if i >= state['next']), available[0])
        biz, path = sources[index]
        state['next'] = (index + 1) % len(sources)
        item = state['sources'][biz]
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
                vision_table='listing_vision',
                status_col='vision_status',
                inactive_fn=_inactive,
            )
            continue
        row = page_buf.popleft()
        listing_id = row['listing_id']
        if not row['is_active']:
            _inactive(store, biz, listing_id)
            reached_bound = _advance_source_cursor(item, row, listing_id)
            metrics['scanned'] += 1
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
                    allow_refill=metrics['scanned'] < scan_size,
                    vision_table='listing_vision',
                    status_col='vision_status',
                    inactive_fn=_inactive,
                )
            store.set_meta(state_key, json.dumps(state))
            continue
        payload = _payload(row)
        refs = extract_image_refs(payload, biz)
        store.update_image_links(biz, listing_id, [(r.image_url, r.source) for r in refs])
        complete = True
        for ref in refs:
            if stop_event and stop_event.is_set():
                complete = False
                break
            if not _process_image(store, ref, metrics, downloader, model_caller, offline):
                complete = False
        # Never publish the pre-request source snapshot after a long inference.
        fresh = _source_rows(path, listing_id=listing_id)
        if not fresh or not fresh[0]['is_active']:
            _inactive(store, biz, listing_id)
        else:
            fresh_payload = _payload(fresh[0])
            fresh_refs = extract_image_refs(fresh_payload, biz)
            changed = {r.image_url for r in refs} != {r.image_url for r in fresh_refs}
            _publish_listing(store, biz, listing_id, fresh_payload, force_stale=changed or not complete)
            if changed:
                complete = False
        metrics['scanned'] += 1
        budget_hit = budget is not None and metrics['attempted'] >= budget and not offline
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
                    allow_refill=(not budget_hit and metrics['scanned'] < scan_size),
                    vision_table='listing_vision',
                    status_col='vision_status',
                    inactive_fn=_inactive,
                )
        else:
            item['resume_id'] = listing_id
        store.set_meta(state_key, json.dumps(state))
        if not complete or budget_hit:
            if metrics['pending'] == 0 and not all(s['done'] for s in state['sources'].values()):
                metrics['pending'] = 1
            break
    metrics['pass_complete'] = all(s['done'] for s in state['sources'].values())
    store.set_meta(state_key, json.dumps(state))
    metrics.pop('budget')
    return metrics


def _validate(
    rental_db,
    sale_db,
    vision_db,
    model_caller,
    offline=False,
    *,
    commercial_rental_db: str | None = None,
    commercial_sale_db: str | None = None,
):
    sources = _source_pairs(rental_db, sale_db, commercial_rental_db, commercial_sale_db)
    if not sources:
        raise ValueError('At least one archive database is required')
    for _, path in sources:
        _preflight_source_db(path)
    if any(Path(path).resolve() == Path(vision_db).resolve() for _, path in sources):
        raise ValueError('Vision database must differ from archive databases')
    if not offline and (model_caller is None or model_caller is default_call_model):
        validate_provider_credentials()


class ArchiveVisionRunner:
    """Serial, bounded scanner. Lock spans the complete watch lifetime."""

    def __init__(self, rental_db, sale_db, vision_db, batch_size=20, poll_interval=60.,
                 downloader=None, model_caller=None, scan_size=500, min_free_gib=2., limit=None,
                 min_request_interval=4., window_start: str | None = None,
                 window_end: str | None = None, now: Callable[[], datetime] | None = None,
                 *, commercial_rental_db: str | None = None, commercial_sale_db: str | None = None):
        if batch_size < 1 or scan_size < 1 or scan_size > 1000 or poll_interval <= 0 or min_free_gib < 0 or min_request_interval < 0 or (limit is not None and limit < 0):
            raise ValueError('Invalid worker limits')
        self.rental_db, self.sale_db, self.vision_db = rental_db, sale_db, vision_db
        self.commercial_rental_db = commercial_rental_db
        self.commercial_sale_db = commercial_sale_db
        self.batch_size, self.poll_interval, self.scan_size = batch_size, poll_interval, scan_size
        self.min_free_gib, self.limit = min_free_gib, limit
        self.min_request_interval = float(min_request_interval)
        self.window_start, self.window_end = resolve_vision_window(window_start, window_end)
        self._now = now or (lambda: datetime.now(UTC))
        self.downloader, self.model_caller = downloader, model_caller
        self._stop_event = threading.Event()
        self._thread = None
        self._lock = None
        self.last_metrics = None
        self._telemetry = None

    def _runtime_meta(self) -> dict[str, Any]:
        try:
            provider = resolve_vision_provider()
        except ValueError:
            provider = 'unknown'
        return {
            'provider': provider,
            'model_id': _active_model_id(),
            'rules_version': RULES_VERSION,
            'prompt_version': PROMPT_VERSION,
            'min_request_interval': self.min_request_interval,
            'window_start': self.window_start,
            'window_end': self.window_end,
            'within_window': within_work_window(self.window_start, self.window_end, now=self._now()),
        }

    def _acquire(self):
        _validate(
            self.rental_db,
            self.sale_db,
            self.vision_db,
            self.model_caller,
            commercial_rental_db=self.commercial_rental_db,
            commercial_sale_db=self.commercial_sale_db,
        )
        lock = ArchiveVisionLock(Path(str(self.vision_db) + '.lock'))
        if not lock.acquire():
            raise RuntimeError('Another archive vision process is already running')
        self._lock = lock
        runtime = self._runtime_meta()
        initial_state = 'idle' if runtime['within_window'] else 'outside_window'
        self._telemetry = WorkerTelemetry(
            self.vision_db,
            self.min_free_gib,
            runtime=runtime,
            initial_state=initial_state,
        )
        self._telemetry.__enter__()

    def _storage_ok(self):
        parent = Path(self.vision_db).resolve().parent
        while not parent.exists():
            parent = parent.parent
        free = shutil.disk_usage(parent).free / 1024**3
        if self._telemetry:
            self._telemetry.state('running', disk_free_gib=round(free, 3))
        return free >= self.min_free_gib

    def _run(self, budget):
        started = time.monotonic()
        runtime = self._runtime_meta()
        if not runtime['within_window']:
            metrics = _new_metrics()
            metrics.pop('budget')
            metrics['status'] = 'outside_window'
            metrics.update(runtime)
            if self._telemetry:
                self._telemetry.state(
                    'outside_window',
                    window_start=self.window_start,
                    window_end=self.window_end,
                    within_window=False,
                )
            self.last_metrics = metrics
            logger.info('archive_vision %s', json.dumps(metrics))
            return metrics
        if self._telemetry:
            self._telemetry.state('running', **runtime)
        if not self._storage_ok():
            metrics = _new_metrics()
            metrics.pop('budget')
            metrics['status'] = 'paused_storage'
            metrics.update(runtime)
        else:
            model_stats = new_model_stats()
            base_caller = self.model_caller or (lambda blob: default_call_model(blob, stop_event=self._stop_event, min_request_interval=self.min_request_interval, telemetry=model_stats))
            def caller(blob):
                call_started = time.monotonic()
                model_stats['model_calls'] += 1
                try:
                    return base_caller(blob)
                finally:
                    model_stats['model_seconds'] += time.monotonic() - call_started
            metrics = _batch(self.rental_db, self.sale_db, self.vision_db, budget, self.scan_size,
                             self.downloader or default_download_image, caller,
                             self._stop_event,
                             commercial_rental_db=self.commercial_rental_db,
                             commercial_sale_db=self.commercial_sale_db)
            elapsed = max(0.0, round(time.monotonic() - started, 3))
            metrics['status'] = 'ok'
            metrics.update(model_stats)
            metrics.update(runtime)
            metrics['batch_elapsed_seconds'] = elapsed
            metrics['calls_per_minute'] = (
                round(model_stats['model_calls'] / elapsed * 60.0, 2)
                if elapsed > 0 and model_stats['model_calls'] > 0
                else (0.0 if elapsed > 0 else None)
            )
            metrics['average_model_seconds'] = model_stats['model_seconds'] / model_stats['model_calls'] if model_stats['model_calls'] else None
        self.last_metrics = metrics
        if self._telemetry:
            self._telemetry.batch(metrics)
        logger.info('archive_vision %s', json.dumps(metrics))
        return metrics

    def run_once(self):
        self._acquire()
        try:
            return self._run(min(self.batch_size, self.limit) if self.limit is not None else self.batch_size)
        finally:
            if self._telemetry:
                self._telemetry.close(error=sys.exc_info()[0] is not None)
                self._telemetry = None
            self._lock.release()
            self._lock = None

    def run(self, watch=False):
        if self._lock is None:
            self._acquire()
        total = _new_metrics()
        total.pop('budget')
        remaining = self.limit
        try:
            while not self._stop_event.is_set():
                budget = self.batch_size if remaining is None else min(self.batch_size, remaining)
                result = self._run(budget)
                for key in ('success', 'miss', 'error', 'cache_hit', 'pending', 'cooldown', 'attempted', 'scanned'):
                    total[key] += result[key]
                total['has_failure'] |= result['has_failure']
                total.update(
                    status=result['status'],
                    pass_complete=result['pass_complete'],
                    window_start=result.get('window_start'),
                    window_end=result.get('window_end'),
                    within_window=result.get('within_window'),
                )
                if remaining is not None:
                    remaining -= result['attempted']
                if result['status'] in ('paused_storage', 'outside_window'):
                    if not watch:
                        break
                    self._stop_event.wait(max(60., self.poll_interval))
                    continue
                if remaining == 0 or (result['pass_complete'] and not watch):
                    break
                if watch:
                    wait_seconds = min(5.0, self.poll_interval) if (not result['pass_complete'] and result.get('pending', 0) > 0) else self.poll_interval
                    self._stop_event.wait(wait_seconds)
                elif result['scanned'] == 0 and not result['pass_complete']:
                    raise RuntimeError('Scanner made no progress')
            return total
        finally:
            if self._telemetry:
                self._telemetry.close(error=sys.exc_info()[0] is not None)
                self._telemetry = None
            self._lock.release()
            self._lock = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        # Validate and acquire in the calling thread: startup errors are synchronous.
        self._acquire()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self.run, kwargs={'watch': True}, daemon=False)
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=40.)


def run_pipeline(
    rental_db,
    sale_db,
    vision_db,
    limit=None,
    downloader=None,
    model_caller=None,
    *,
    commercial_rental_db: str | None = None,
    commercial_sale_db: str | None = None,
):
    runner = ArchiveVisionRunner(
        rental_db,
        sale_db,
        vision_db,
        limit=limit,
        downloader=downloader,
        model_caller=model_caller,
        commercial_rental_db=commercial_rental_db,
        commercial_sale_db=commercial_sale_db,
    )
    return runner.run()


def rebuild_derived(
    rental_db,
    sale_db,
    vision_db,
    *,
    commercial_rental_db: str | None = None,
    commercial_sale_db: str | None = None,
):
    _validate(
        rental_db,
        sale_db,
        vision_db,
        None,
        offline=True,
        commercial_rental_db=commercial_rental_db,
        commercial_sale_db=commercial_sale_db,
    )
    lock = ArchiveVisionLock(Path(str(vision_db) + '.lock'))
    if not lock.acquire():
        raise RuntimeError('Another archive vision process is already running')
    try:
        store = ArchiveVisionStore(vision_db)
        after = ''
        while True:
            with store._connect() as conn:
                rows = list(conn.execute("SELECT * FROM image_observation WHERE image_url>? ORDER BY image_url LIMIT 500", (after,)))
            if not rows:
                break
            with store._connect() as conn:
                for row in rows:
                    after = row['image_url']
                    if row['status'] not in ('ok', 'miss') or row['schema_version'] not in (None, SCHEMA_VERSION):
                        continue
                    derived = derive_labels(row['image_kind'] or 'unknown', row['readability'] or 'no_text', json.loads(row['labels_json'] or '[]'))
                    conn.execute('UPDATE image_observation SET status=?,derived_json=?,schema_version=?,rules_version=? WHERE image_url=?',
                                 (derived.status, json.dumps(asdict(derived), ensure_ascii=False), SCHEMA_VERSION, RULES_VERSION, after))
        # Offline iteration uses a separate checkpoint so live progress is preserved.
        # Each source page is fully closed before any vision writes.
        for biz, path in _source_pairs(rental_db, sale_db, commercial_rental_db, commercial_sale_db):
            after, upper = '', _source_rows(path)
            while True:
                rows = _source_rows(path, after, upper)
                if not rows:
                    break
                with store._connect() as conn:
                    for row in rows:
                        after = row['listing_id']
                        if row['is_active']:
                            _publish_listing(store, biz, after, _payload(row), conn=conn, skip_unobserved_new=True)
                        else:
                            conn.execute("UPDATE listing_vision SET vision_status='inactive' WHERE biz=? AND listing_id=?", (biz, after))
            # Deleted IDs are checked explicitly, also in bounded pages.
            cursor = ''
            while True:
                with store._connect() as conn:
                    ids = [r[0] for r in conn.execute('SELECT listing_id FROM listing_vision WHERE biz=? AND listing_id>? ORDER BY listing_id LIMIT 500', (biz, cursor))]
                if not ids:
                    break
                active_ids = _source_active_ids(path, ids)
                inactive_ids = [lid for lid in ids if lid not in active_ids]
                if inactive_ids:
                    with store._connect() as conn:
                        conn.executemany(
                            "UPDATE listing_vision SET vision_status='inactive' WHERE biz=? AND listing_id=?",
                            [(biz, lid) for lid in inactive_ids],
                        )
                cursor = ids[-1]
    finally:
        lock.release()


def extract_crm_hints(payload: dict, biz: str) -> CrmHints:
    list_data = payload.get("list") if isinstance(payload.get("list"), dict) else payload
    detail_data = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}
    head_data = detail_data.get("head") if isinstance(detail_data.get("head"), dict) else {}

    layout = list_data.get("layout") or payload.get("layout")
    floor_desc = (
        list_data.get("floor_desc")
        or list_data.get("floorDesc")
        or detail_data.get("floor_desc")
        or payload.get("floor_desc")
    )
    stat_function = list_data.get("stat_function") or list_data.get("statFunction") or payload.get("stat_function")
    house_usage = (
        list_data.get("house_usage")
        or list_data.get("houseUsage")
        or detail_data.get("house_usage")
        or detail_data.get("houseUsage")
        or head_data.get("house_usage")
        or head_data.get("houseUsage")
    )
    if not house_usage and biz in ("commercial_rental", "commercial_sale"):
        house_usage = (
            list_data.get("business_type_label")
            or payload.get("business_type_label")
            or {"shop": "商铺", "office": "写字楼"}.get(str(payload.get("property_type") or "").lower())
        )
    floor_type = (
        list_data.get("floor_type")
        or list_data.get("floorType")
        or detail_data.get("floor_type")
        or head_data.get("floor_type")
        or head_data.get("floorType")
        or (floor_desc if biz in ("commercial_rental", "commercial_sale") else None)
    )
    property_purpose = (
        list_data.get("property_purpose")
        or list_data.get("propertyPurpose")
        or detail_data.get("property_purpose")
        or payload.get("property_purpose")
    )

    return CrmHints(
        layout=str(layout) if layout else None,
        floor_desc=str(floor_desc) if floor_desc else None,
        stat_function=str(stat_function) if stat_function else None,
        house_usage=str(house_usage) if house_usage else None,
        floor_type=str(floor_type) if floor_type else None,
        property_purpose=str(property_purpose) if property_purpose else None,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description='Independent archive vision worker (serial VLM requests)')
    parser.add_argument('--rental-db')
    parser.add_argument('--sale-db')
    parser.add_argument('--commercial-rental-db')
    parser.add_argument('--commercial-sale-db')
    parser.add_argument('--vision-db', required=True)
    parser.add_argument('--limit', type=int, help='Whole invocation image-attempt cap, including failed downloads')
    parser.add_argument('--batch-size', type=int, default=20)
    parser.add_argument('--scan-size', type=int, default=500)
    parser.add_argument('--poll-interval', type=float, default=60.)
    parser.add_argument('--min-free-gib', type=float, default=2.)
    parser.add_argument('--window-start', default=None)
    parser.add_argument('--window-end', default=None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--backfill', action='store_true', help='Finish one bounded scan pass and exit')
    mode.add_argument('--watch', action='store_true', help='Repeat scan passes until stopped')
    mode.add_argument('--rebuild-derived', action='store_true', help='Offline reconstruction, no network or key required')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    try:
        if args.rebuild_derived:
            rebuild_derived(
                args.rental_db,
                args.sale_db,
                args.vision_db,
                commercial_rental_db=args.commercial_rental_db,
                commercial_sale_db=args.commercial_sale_db,
            )
            return
        window_start, window_end = resolve_vision_window(args.window_start, args.window_end)
        runner = ArchiveVisionRunner(args.rental_db, args.sale_db, args.vision_db,
                                     batch_size=args.batch_size, poll_interval=args.poll_interval,
                                     scan_size=args.scan_size, min_free_gib=args.min_free_gib, limit=args.limit,
                                     window_start=window_start, window_end=window_end,
                                     commercial_rental_db=args.commercial_rental_db,
                                     commercial_sale_db=args.commercial_sale_db)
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
        if metrics.get('status') == 'paused_storage':
            raise SystemExit(75)
        if metrics.get('has_failure'):
            raise SystemExit(1)
    except (ValueError, RuntimeError, OSError):
        # Do not print exception text: provider bodies and paths can contain secrets.
        logger.error('archive_vision startup_or_runtime_error')
        raise SystemExit(1)


if __name__ == '__main__':
    main()
