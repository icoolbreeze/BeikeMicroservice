"""Sensitive-field and PII stripper for the commercial (商铺/写字楼) archives.

Every commercial list/detail payload passes through this module before SQLite
persistence or HTTP response rendering. Never stores raw credentials, cookies,
tokens, employee names/UCIDs, owner/broker phone numbers, exact floor/doorplate
numbers, or owner reserve prices.

Separates structural whitelist/blacklist stripping and free-text PII redaction
from verified identifiers and media URLs so numeric IDs or image URL paths that
resemble phone patterns (e.g. ``13800138000``) are never corrupted.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from app.infrastructure.rental_archive_sanitize import (
    SENSITIVE_FIELD_NAMES as RENTAL_SENSITIVE_FIELD_NAMES,
    SENSITIVE_KEYS as RENTAL_SENSITIVE_KEYS,
    as_archive_dict,
)
from app.infrastructure.sale_archive_sanitize import (
    SALE_SENSITIVE_KEYS,
    SENSITIVE_ROW_KEYS as SALE_SENSITIVE_ROW_KEYS,
    SENSITIVE_ROW_LABELS as SALE_SENSITIVE_ROW_LABELS,
)

__all__ = [
    "COMMERCIAL_SENSITIVE_KEYS",
    "as_archive_dict",
    "is_commercial_sensitive_key",
    "sanitize_commercial_archive_payload",
]

# Lowercased keys dropped recursively across commercial list/detail payloads.
# Coarse floor fields (floor_type, floor_desc, total_floor, total_floors) are
# deliberately NOT included here so they survive sanitization.
COMMERCIAL_SENSITIVE_KEYS = frozenset({
    *RENTAL_SENSITIVE_KEYS,
    *SALE_SENSITIVE_KEYS,
    # Exact floor / doorplate / unit / house objects & fields
    "floor", "floor_id", "floorid", "floor_name", "floorname",
    "physical_floor", "physicalfloor", "exact_floor", "exactfloor",
    "signal_floor_name", "signalfloorname",
    "house", "house_id", "houseid", "house_name", "housename",
    "wrapper_house_id", "wrapperhouseid",
    "unit", "unit_id", "unitid", "unit_name", "unitname",
    "doorno", "door_no", "roomno", "room_no", "roomnum", "room_num",
    "detailaddress", "detail_address", "fulladdress", "full_address",
    "doorplate", "door_plate",
    # Owner / broker / contact phone / identity
    "ownerphone", "owner_phone", "ownermobile", "owner_mobile",
    "ownername", "owner_name", "contactphone", "contact_phone",
    "brokerphone", "broker_phone", "mobile", "telephone",
    "owner_info", "ownerinfo",
    # Employee / uploader PII containers & fields
    "holder_info", "holderinfo", "creator_info", "creatorinfo",
    "upload_info", "uploadinfo", "user_info", "userinfo",
    "agent_info", "agentinfo", "maintainer_info", "maintainerinfo",
    "saas_valet_info",
    "ucid", "inner_ucid", "innerucid", "de_uc_id", "deucid",
    "login_ucid", "loginucid", "org_code", "orgcode",
    "creator_comp_code", "holder_org_code",
    "user_name", "username", "uploader_name", "uploadername",
    "maintainer_ucid", "maintainerucid", "maintainer_name", "maintainername",
    "holder_ucid", "holderucid", "holder_name", "holdername",
    "creator_ucid", "creatorucid", "creator_name", "creatorname",
    "broker_ucid", "brokerucid", "broker_name", "brokername",
    "agent_ucid", "agentucid", "agent_name", "agentname",
    "staff_ucid", "staffucid", "employee_principal",
    # Auth / session / token material
    "cookie", "cookies", "tgc", "tgc_secure", "st", "service_ticket",
    "token", "auth_token", "authtoken", "access_token", "accesstoken",
    "refresh_token", "refreshtoken", "crep_listing_token", "crep-listing-token",
    "saas_token", "puzu_lease_token", "security_ticket", "csrfsecret",
})

COMMERCIAL_SENSITIVE_ROW_LABELS = tuple(
    dict.fromkeys(
        (
            *RENTAL_SENSITIVE_FIELD_NAMES,
            *SALE_SENSITIVE_ROW_LABELS,
            "门牌", "门牌号", "具体楼层", "物理楼层", "详细地址", "房号", "单元号",
            "电话", "手机", "联系方式", "业主姓名", "业主电话", "房东电话",
            "维护人", "录入人", "实勘人", "上传人", "经纪人姓名", "员工姓名", "ucid",
            "physical_floor", "floor_name", "signal_floor", "house_name", "unit_name",
            "holder_info", "creator_info", "upload_info", "user_info", "user_name",
            "uploader_name", "cookie", "token", "tgc", "证件", "身份证",
            "业主底价", "业主预期", "原购价格",
        )
    )
)

_ROW_NAME_KEYS = ("name", "key", "label", "fieldName", "field_name")

_PRESERVED_ID_KEYS = frozenset({
    "listing_id", "listingid", "raw_listing_id", "rawlistingid",
    "housedel_code", "housedelcode", "del_code", "delcode",
    "city_code", "city_id", "district_id", "bizcircle_id", "resblock_id",
    "del_type", "content_hash", "source_system", "source_alias",
    "trade_type", "property_type",
})

_MEDIA_URL_KEYS = frozenset({
    "url", "src", "image", "image_url", "imageurl",
    "title_image_url", "titleimageurl",
    "floor_plan_image_url", "floorplanimageurl",
    "floor_plan_images", "floorplanimages",
    "pic_url", "picurl", "img_url", "imgurl",
})

_PHONE_RE = re.compile(r"(?<!\d)(?:1[3-9]\d{9}|0\d{2,3}-?\d{7,8})(?!\d)")
_TOKEN_PREFIX_RE = re.compile(r"(?:Bearer\s+\S+|ST-[A-Za-z0-9._-]+|TGT-[A-Za-z0-9._-]+)", re.IGNORECASE)


def is_commercial_sensitive_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    lowered = key.strip().lower()
    return lowered in COMMERCIAL_SENSITIVE_KEYS


def sanitize_commercial_archive_payload(value: Any) -> Any:
    """Strip sensitive commercial fields/rows and redact free-text PII.

    Identifiers and validated media URLs are preserved without phone regex
    substitution so numeric IDs or CDN paths matching phone digit lengths are
    never mangled.
    """
    return _commercial_pass(value)


def _is_validated_media_url(value: str) -> bool:
    stripped = value.strip()
    if not stripped or any(ch.isspace() for ch in stripped):
        return False
    if _TOKEN_PREFIX_RE.search(stripped):
        return False
    if stripped.startswith("//"):
        parsed = urlsplit("https:" + stripped)
        return bool(parsed.netloc)
    if stripped.startswith(("http://", "https://")):
        parsed = urlsplit(stripped)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    return False


def _redact_free_text(value: str) -> str:
    redacted = _PHONE_RE.sub("", value)
    redacted = _TOKEN_PREFIX_RE.sub("", redacted)
    return redacted.strip() if redacted != value else value


def _commercial_pass(
    value: Any,
    *,
    preserve_id: bool = False,
    preserve_media_url: bool = False,
) -> Any:
    if isinstance(value, Mapping):
        cleaned_map: dict[Any, Any] = {}
        for key, item in value.items():
            if is_commercial_sensitive_key(key):
                continue
            lowered = key.strip().lower() if isinstance(key, str) else ""
            cleaned_map[key] = _commercial_pass(
                item,
                preserve_id=lowered in _PRESERVED_ID_KEYS,
                preserve_media_url=lowered in _MEDIA_URL_KEYS,
            )
        return cleaned_map
    if isinstance(value, (list, tuple)):
        cleaned_list = []
        for item in value:
            if _is_commercial_sensitive_row(item) or _is_commercial_sensitive_pair(item):
                continue
            cleaned_list.append(
                _commercial_pass(
                    item,
                    preserve_id=preserve_id,
                    preserve_media_url=preserve_media_url,
                )
            )
        return tuple(cleaned_list) if isinstance(value, tuple) else cleaned_list
    if isinstance(value, str):
        if preserve_id:
            return value if not _TOKEN_PREFIX_RE.search(value) else _TOKEN_PREFIX_RE.sub("", value).strip()
        if preserve_media_url and _is_validated_media_url(value):
            return value.strip()
        return _redact_free_text(value)
    return value


def _is_commercial_sensitive_row(item: Any) -> bool:
    if not isinstance(item, Mapping):
        return False
    for field_name in _ROW_NAME_KEYS:
        label = item.get(field_name)
        if not isinstance(label, str):
            continue
        lowered = label.strip().lower()
        if lowered in COMMERCIAL_SENSITIVE_KEYS or lowered in SALE_SENSITIVE_ROW_KEYS:
            return True
        for sensitive in COMMERCIAL_SENSITIVE_ROW_LABELS:
            if sensitive in lowered:
                return True
    return False


def _is_commercial_sensitive_pair(item: Any) -> bool:
    if not isinstance(item, (list, tuple)) or len(item) != 2:
        return False
    key = item[0]
    if not isinstance(key, str):
        return False
    lowered = key.strip().lower()
    if lowered in COMMERCIAL_SENSITIVE_KEYS or lowered in SALE_SENSITIVE_ROW_KEYS:
        return True
    return any(sensitive in lowered for sensitive in COMMERCIAL_SENSITIVE_ROW_LABELS)
