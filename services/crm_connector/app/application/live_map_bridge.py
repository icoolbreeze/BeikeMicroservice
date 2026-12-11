"""Live CRM map bridge with read-through & lazy detail archiving (24/7 by default).

Strictly decoupled from ``services/client_map_finder`` Python modules: communicates
only via ConnectorService, archive stores, and local stdlib sqlite3 metadata files.
"""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from functools import lru_cache
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
import threading
import time as time_module
from typing import Any, Callable, Mapping, Sequence, TypeVar
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from app.application.rental_archive import (
    DEL_TYPE_PLAIN,
    DEL_TYPE_TRUSTEESHIP,
    _content_hash as _rental_content_hash,
)
from app.application.sale_archive import (
    _content_hash as _sale_content_hash,
    empty_sale_owner_recommend,
)
from app.application.service import ConnectorService
from app.domain.errors import (
    UpstreamChangedError,
    UpstreamInvalidInputError,
    UpstreamRateLimitedError,
)
from app.domain.models import (
    MapBounds,
    RentalListing,
    RentalListingFilters,
    RentalMapBubble,
    RentalMapBubbleFilters,
    RentalMapSuggestionFilters,
    SaleListing,
    SaleListingFilters,
    SaleMapBubble,
    SaleMapBubbleFilters,
)
from app.infrastructure.rental_archive_plan import DISTRICTS
from app.infrastructure.rental_archive_sanitize import (
    as_archive_dict,
    sanitize_archive_payload,
)
from app.infrastructure.rental_archive_store import (
    ArchiveListingRow,
    DETAIL_STATUS_COMPLETE,
    RentalArchiveStore,
    StoredListing,
)
from app.infrastructure.sale_archive_sanitize import sanitize_sale_archive_payload
from app.infrastructure.sale_archive_store import (
    ArchiveListingRow as SaleArchiveListingRow,
    SaleArchiveStore,
    StoredListing as SaleStoredListing,
)
from app.infrastructure.settings import Settings
from app.application.publication_manifest import PublicationManifest, load_publication_manifest

logger = logging.getLogger("crm_connector.live_map_bridge")

SHANGHAI = ZoneInfo("Asia/Shanghai")
# Canonical unambiguous Base32 alphabet for newly generated codes (excludes 0, 1, I, O).
BASE32_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
# Union validation contract accepting both canonical codes and legacy Crockford codes (0/1).
PUBLIC_CODE_RE = re.compile(
    r"^CD-[RS]-(?:[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{8}|[0123456789ABCDEFGHJKMNPQRSTVWXYZ]{8})$"
)
ALLOWED_IMAGE_HOSTS = frozenset({"img.ljcdn.com"})
DEFAULT_CDN_HOST = "https://img.ljcdn.com"
CITY_ID_CHENGDU = "510100"
CHENGDU_CITY_BOUNDS = MapBounds(
    min_latitude=30.05,
    max_latitude=31.45,
    min_longitude=102.95,
    max_longitude=104.95,
)
LIVE_ROW_CACHE_TTL_SECONDS = 900.0
MAX_COMMUNITY_IDS = 100
_UPSTREAM_BUBBLE_LIMITS = {"rental": 100, "sale": 50}
MAX_VISION_SEARCH_PAGES = 3
MAX_LISTING_PAGES = 50
RENTAL_UPSTREAM_PAGE_SIZE = 20
SALE_UPSTREAM_PAGE_SIZE = 30
ListingRow = TypeVar("ListingRow", RentalListing, SaleListing)

_PARKING_CODES = frozenset({"107500000001", "107500000027", "107500000028"})
_FORBIDDEN_OUTPUT_KEYS = frozenset({
    "listing_id", "listingid", "house_code", "housecode",
    "housedel_id", "housedelid", "housedel_code", "housedelcode",
    "del_code", "delcode", "house_id", "houseid", "cell_code", "cellcode",
    "acn_house_id", "follows", "follow", "follow_records", "follow_total",
    "follow_last_7d", "followupcontent", "remark", "remarks",
    "owner_lowest_price", "ownerlowestprice", "owner_reserve_price",
    "ownerreserveprice", "purchase_price", "purchaseprice",
    "signal_floor", "signalfloor", "exact_address", "house_address",
    "houseaddress", "address", "door_no", "room_no", "hqi", "hqi_score",
    "inventory_score", "quality_score", "house_grade", "del_grade",
    "broker_grade", "holder_level", "visible_scope", "out_show_desc",
    "net_work_status", "external_url_ke", "external_url_lianjia",
    "external_url_beike", "lianjia_url", "beike_url", "maintain_org",
    "holder_name", "holder_org", "maintainer_name", "maintainer_tag",
    "manager", "manager_phone", "phone", "mobile", "ucid", "agent_ucid",
    "holder_ucid", "cookie", "cookies", "token", "seckey", "ak",
    "agent_comment", "last_seen_run_id", "price_band",
})
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_CDN_TIMESTAMP_SEG_RE = re.compile(r"/\d{10,13}(?=_[A-Za-z0-9-]+)")
_CDN_HASH_SEG_RE = re.compile(r"/(?:[A-Za-z]+_)?[0-9a-fA-F-]{24,}(?=\.[A-Za-z0-9]+)")
_FORBIDDEN_TEXT_TERMS = (
    "点点通", "聚焦盘", "外网呈现", "外网已呈现", "外网未呈现",
    "跟进记录", "业主底价", "内部房源", "BDUSS", "ak=",
)
_INTERNAL_ID_TEXT_RE = re.compile(r"(?:CDZR|CDSJ)\d{6,}", re.IGNORECASE)
_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_SIZE_SUFFIX_RE = re.compile(r"(?:\.\d+x\.(?:jpg|jpeg|png|webp)|![^/?#]+)$", re.IGNORECASE)
_PLACEHOLDER_FP_RE = re.compile(r"(?:default|placeholder|nopic|no_pic)", re.IGNORECASE)
_NON_LISTING_DEL_STATES = ("成交", "已租", "下架", "失效", "暂缓", "撤销", "无效", "退租")

_VISION_BOOL_COLS = (
    "has_balcony", "has_garden", "has_terrace", "has_study",
    "has_walk_in_closet", "has_open_kitchen", "is_duplex",
    "has_smart_toilet", "has_wet_dry_separation", "has_bright_bathroom",
    "has_bright_kitchen", "has_washing_machine", "has_fridge",
    "has_floor_to_ceiling_window",
)

_RENTAL_ORIENT_MAP = {
    "东": "100500000001",
    "南": "100500000003",
    "西": "100500000005",
    "北": "100500000007",
    "南北": "100500000008",
}
_RENTAL_FLOOR_MAP = {
    "低楼层": "low_floor",
    "中楼层": "middle_floor",
    "高楼层": "high_floor",
    "一楼": "first_floor",
    "顶楼": "top_floor",
    "地下室": "under_ground",
}
_RENTAL_FITMENT_MAP = {
    "简装": "001",
    "毛坯": "002",
    "精装": "003",
}
_SALE_FLOOR_MAP = {
    "低楼层": "lc1",
    "中楼层": "lc2",
    "高楼层": "lc3",
}

_DISTRICT_NAME_BY_ID: dict[str, str] = {d.district_id: d.name for d in DISTRICTS}
_DISTRICT_ID_BY_NORM_NAME: dict[str, str] = {}
for _d in DISTRICTS:
    _norm = _d.name.strip()
    for _sfx in ("区", "市", "县"):
        if len(_norm) > 2 and _norm.endswith(_sfx):
            _norm = _norm[:-1]
            break
    _DISTRICT_ID_BY_NORM_NAME[_norm] = _d.district_id
    _DISTRICT_ID_BY_NORM_NAME[_d.name.strip()] = _d.district_id


# -- errors -----------------------------------------------------------------


class LiveMapBridgeError(Exception):
    """Structured error surfaced by LiveMapBridge and mapped to HTTP codes."""

    def __init__(self, message: str, *, status_code: int, code: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class LiveMapWindowClosedError(LiveMapBridgeError):
    def __init__(self, message: str = "当前不在 CRM 实时查询开放时段") -> None:
        super().__init__(message, status_code=503, code="OUTSIDE_CRM_WINDOW")


class LiveMapRateLimitedError(LiveMapBridgeError):
    def __init__(self, message: str = "实时查询过于频繁，请稍后重试") -> None:
        super().__init__(message, status_code=429, code="CRM_UPSTREAM_RATE_LIMITED")


class LiveMapInvalidInputError(LiveMapBridgeError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=400, code="INVALID_LIVE_MAP_INPUT")


class LiveMapDisabledError(LiveMapBridgeError):
    def __init__(self, message: str = "实时地图通道未启用") -> None:
        super().__init__(message, status_code=503, code="LIVE_MAP_DISABLED")


# -- window / spatial / concurrency helpers ---------------------------------


def _parse_clock(raw: str, fallback: time) -> time:
    try:
        hour_s, min_s = str(raw).strip().split(":", 1)
        return time(hour=int(hour_s), minute=int(min_s))
    except (TypeError, ValueError):
        return fallback


def is_within_live_window(
    moment: datetime,
    start_str: str = "",
    end_str: str = "",
) -> bool:
    """Return True when unrestricted (empty/equal bounds) or in [start, end) Asia/Shanghai."""
    s_raw = str(start_str or "").strip()
    e_raw = str(end_str or "").strip()
    if not s_raw or not e_raw:
        return True
    aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    local = aware.astimezone(SHANGHAI).time()
    start = _parse_clock(s_raw, time(0, 0))
    end = _parse_clock(e_raw, time(0, 0))
    if start == end:
        return True
    if start < end:
        return start <= local < end
    return local >= start or local < end


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(1.0 - a, 0.0)))


def point_in_polygon(lat: float, lng: float, ring: Sequence[tuple[float, float]]) -> bool:
    if len(ring) < 3:
        return False
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        yi, xi = ring[i]
        yj, xj = ring[j]
        if ((yi > lat) != (yj > lat)) and (
            lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-15) + xi
        ):
            inside = not inside
        j = i
    return inside


def _zoom_to_level(zoom: int) -> str:
    if zoom <= 13:
        return "district"
    if zoom <= 15:
        return "bizcircle"
    return "community"


def _quantize_bounds(bounds: MapBounds, step: float) -> MapBounds:
    if step <= 0:
        return bounds
    return MapBounds(
        min_latitude=round(math.floor(bounds.min_latitude / step) * step, 6),
        max_latitude=round(math.ceil(bounds.max_latitude / step) * step, 6),
        min_longitude=round(math.floor(bounds.min_longitude / step) * step, 6),
        max_longitude=round(math.ceil(bounds.max_longitude / step) * step, 6),
    )


def _in_bounds(lat: float | None, lng: float | None, bounds: MapBounds) -> bool:
    if lat is None or lng is None:
        return False
    return (
        bounds.min_latitude <= lat <= bounds.max_latitude
        and bounds.min_longitude <= lng <= bounds.max_longitude
    )


def _bubble_subviews(bounds: MapBounds) -> tuple[MapBounds, MapBounds]:
    lat_span = bounds.max_latitude - bounds.min_latitude
    lng_span = bounds.max_longitude - bounds.min_longitude
    mid_lat = (bounds.min_latitude + bounds.max_latitude) / 2
    if lat_span > lng_span * math.cos(math.radians(mid_lat)):
        return replace(bounds, max_latitude=mid_lat), replace(bounds, min_latitude=mid_lat)
    mid_lng = (bounds.min_longitude + bounds.max_longitude) / 2
    return replace(bounds, max_longitude=mid_lng), replace(bounds, min_longitude=mid_lng)


@lru_cache(maxsize=512)
def _map_border_rings(text: str) -> tuple[tuple[MapBounds, list[tuple[float, float]]], ...]:
    rings = []
    for part in text.split("|"):
        ring = []
        for point in part.split(";"):
            lng, sep, lat = point.partition(",")
            if not sep:
                continue
            lat_num, lng_num = _as_float(lat), _as_float(lng)
            if lat_num is not None and lng_num is not None and math.isfinite(lat_num) and math.isfinite(lng_num):
                ring.append((lat_num, lng_num))
        if len(ring) >= 3:
            lats, lngs = zip(*ring)
            rings.append((MapBounds(min(lngs), max(lngs), min(lats), max(lats)), ring))
    return tuple(rings)


@dataclass(frozen=True)
class _MapRegion:
    name: str
    district_id: str | None
    lat: float | None
    lng: float | None
    border: str

    def contains(self, lat: float, lng: float) -> bool:
        return any(
            _in_bounds(lat, lng, bounds) and point_in_polygon(lat, lng, ring)
            for bounds, ring in _map_border_rings(self.border)
        )


@dataclass
class _InflightCall:
    event: threading.Event
    result: Any = None
    exc: BaseException | None = None


class _SingleflightGroup:
    """Coalesces concurrent calls sharing the same key to a single execution."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[Any, _InflightCall] = {}

    def do(self, key: Any, fn: Callable[[], Any]) -> Any:
        with self._lock:
            existing = self._inflight.get(key)
            if existing is None:
                call = _InflightCall(event=threading.Event())
                self._inflight[key] = call
                leader = True
            else:
                call = existing
                leader = False

        if not leader:
            call.event.wait()
            if call.exc is not None:
                raise call.exc
            return call.result

        try:
            call.result = fn()
            return call.result
        except BaseException as exc:
            call.exc = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            call.event.set()


class _SlidingWindowRateLimiter:
    """Global non-blocking sliding-window RPM limiter."""

    def __init__(
        self,
        max_requests: int,
        *,
        window_seconds: float = 60.0,
        mono: Callable[[], float] = time_module.monotonic,
    ) -> None:
        self._max = max(0, int(max_requests))
        self._window = float(window_seconds)
        self._mono = mono
        self._lock = threading.Lock()
        self._timestamps: deque[float] = deque()

    def _prune(self, now_m: float) -> None:
        cutoff = now_m - self._window
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()

    def consume(self) -> None:
        if self._max <= 0:
            return
        with self._lock:
            now_m = self._mono()
            self._prune(now_m)
            if len(self._timestamps) >= self._max:
                raise LiveMapRateLimitedError()
            self._timestamps.append(now_m)

    def used_count(self) -> int:
        with self._lock:
            self._prune(self._mono())
            return len(self._timestamps)


class _TTLCache:
    """Bounded thread-safe memory TTL cache using injectable monotonic clock."""

    def __init__(
        self,
        *,
        mono: Callable[[], float] = time_module.monotonic,
        max_entries: int = 4096,
    ) -> None:
        self._mono = mono
        self._max_entries = max(64, int(max_entries))
        self._lock = threading.Lock()
        self._data: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any) -> Any | None:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if self._mono() >= expires_at:
                self._data.pop(key, None)
                return None
            return value

    def set(self, key: Any, value: Any, ttl_seconds: float) -> None:
        if ttl_seconds <= 0:
            return
        now_m = self._mono()
        with self._lock:
            if len(self._data) >= self._max_entries and key not in self._data:
                expired = [k for k, (exp, _) in self._data.items() if now_m >= exp]
                for k in expired:
                    self._data.pop(k, None)
                if len(self._data) >= self._max_entries:
                    oldest_key = next(iter(self._data))
                    self._data.pop(oldest_key, None)
            self._data[key] = (now_m + ttl_seconds, value)

    def __len__(self) -> int:
        now_m = self._mono()
        with self._lock:
            return sum(1 for exp, _ in self._data.values() if now_m < exp)


# -- standalone sanitization & data formatting ------------------------------


def _generate_public_code(biz_type: str, raw_listing_id: str, *, attempt: int = 0) -> str:
    prefix = "CD-R-" if biz_type == "rental" else "CD-S-"
    digest = hashlib.sha256(
        f"{biz_type}:{raw_listing_id}:{attempt}".encode("utf-8")
    ).digest()
    val = int.from_bytes(digest[:5], "big")
    chars = []
    for _ in range(8):
        chars.append(BASE32_ALPHABET[val & 0x1F])
        val >>= 5
    return prefix + "".join(reversed(chars))


def normalize_cdn_base_url(raw_url: str | None) -> str | None:
    if not raw_url or not isinstance(raw_url, str):
        return None
    url = raw_url.strip()
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    else:
        match = _SCHEME_PREFIX_RE.match(url)
        if match:
            scheme = match.group(1).lower()
            if scheme not in ("http", "https") or not url.lower().startswith(f"{scheme}://"):
                return None
        elif url.startswith("/"):
            url = DEFAULT_CDN_HOST + url
        else:
            first_seg = url.split("/", 1)[0]
            if "." in first_seg and not first_seg.lower().endswith(
                (".jpg", ".jpeg", ".png", ".webp", ".gif")
            ):
                return None
            url = DEFAULT_CDN_HOST + "/" + url
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if parsed.username or parsed.password or parsed.port is not None:
        return None
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_IMAGE_HOSTS:
        return None
    path = parsed.path or ""
    if not path or path == "/":
        return None
    clean_path = _SIZE_SUFFIX_RE.sub("", path)
    return f"https://{host}{clean_path}"


def format_cdn_url(raw_url: str | None, *, variant: str, del_type: int | None = None) -> str | None:
    base = normalize_cdn_base_url(raw_url)
    if base is None:
        return None
    if del_type == 5:
        return base
    suffix = ".450x.jpg" if variant == "thumb" else ".750x.jpg"
    return f"{base}{suffix}"


def _is_placeholder_floor_plan_url(url: str | None) -> bool:
    return bool(url and _PLACEHOLDER_FP_RE.search(url))


def sanitize_public_text(val: Any) -> str | None:
    if val is None:
        return None
    txt = str(val).strip()
    if not txt:
        return None
    for term in _FORBIDDEN_TEXT_TERMS:
        txt = txt.replace(term, "")
    txt = _PHONE_RE.sub("", txt).strip()
    return txt or None


def _sanitize_room_label(val: Any) -> str:
    txt = sanitize_public_text(val)
    return txt or "室内照片"


def normalize_floor_band(raw: Any) -> str | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if "地下" in s:
        return "地下室"
    if "低" in s or "底" in s or s.startswith("1/"):
        return "低楼层"
    if "中" in s:
        return "中楼层"
    if "高" in s or "顶" in s:
        return "高楼层"
    return sanitize_public_text(s)


def _mobile_scan_target(node: str, path: str) -> str:
    """Mask upload epoch timestamps & MD5/UUID hashes in allowlisted CDN URL paths only."""
    if "url" not in path.lower() or "http" not in node.lower():
        return node
    try:
        parsed = urlsplit(node)
    except ValueError:
        return node
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").lower() not in ALLOWED_IMAGE_HOSTS
        or parsed.username
        or parsed.password
        or parsed.port is not None
    ):
        return node
    safe_path = _CDN_TIMESTAMP_SEG_RE.sub("/TIMESTAMP", parsed.path)
    safe_path = _CDN_HASH_SEG_RE.sub("/HASH", safe_path)
    rebuilt = f"{parsed.scheme}://{parsed.netloc}{safe_path}"
    if parsed.query:
        rebuilt += f"?{parsed.query}"
    if parsed.fragment:
        rebuilt += f"#{parsed.fragment}"
    return rebuilt


def scan_sensitive_leaks(obj: Any, *, raw_ids: set[str] | None = None) -> None:
    """Blocking leakage gate: raises RuntimeError if any sensitive key or value exists."""
    forbidden_raw = raw_ids or set()

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                key_l = str(k).strip().lower()
                if key_l in _FORBIDDEN_OUTPUT_KEYS:
                    raise RuntimeError(f"Live map leak blocked: forbidden key {k!r} at {path}")
                _walk(v, f"{path}.{k}")
        elif isinstance(node, (list, tuple)):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")
        elif isinstance(node, str):
            if _PHONE_RE.search(_mobile_scan_target(node, path)):
                raise RuntimeError(f"Live map leak blocked: mobile pattern at {path}")
            if _INTERNAL_ID_TEXT_RE.search(node):
                raise RuntimeError(f"Live map leak blocked: internal code token at {path}")
            for term in _FORBIDDEN_TEXT_TERMS:
                if term in node:
                    raise RuntimeError(f"Live map leak blocked: term {term!r} at {path}")
            if "http" in node.lower() and "url" in path.lower():
                parsed = urlsplit(node)
                if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() not in ALLOWED_IMAGE_HOSTS:
                    raise RuntimeError(f"Live map leak blocked: unallowlisted image URL at {path}")
            for rid in forbidden_raw:
                if rid and len(rid) >= 6 and rid in node and not path.endswith(".public_code"):
                    raise RuntimeError(f"Live map leak blocked: raw listing_id exposed at {path}")

    _walk(obj, "$")


def _as_int(val: Any) -> int | None:
    if val in (None, ""):
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _as_float(val: Any) -> float | None:
    if val in (None, ""):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _parse_layout_triplet(layout_text: str | None) -> tuple[int | None, int | None, int | None]:
    if not layout_text:
        return None, None, None
    s = str(layout_text).strip()
    m = re.match(r"^(\d+)-(\d+)(?:-(\d+))?(?:-(\d+))?$", s)
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(4) or m.group(3))
    mb = re.search(r"(\d+)\s*室", s)
    mh = re.search(r"(\d+)\s*厅", s)
    mw = re.search(r"(\d+)\s*卫", s)
    return (
        int(mb.group(1)) if mb else None,
        int(mh.group(1)) if mh else None,
        int(mw.group(1)) if mw else None,
    )


def _parse_price_text(raw: str | None) -> float | None:
    if not raw:
        return None
    s = str(raw).strip()
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return None
    num = float(m.group(1))
    if "万" in s:
        return round(num * 10000.0, 2)
    if "千" in s or "k" in s.lower():
        return round(num * 1000.0, 2)
    return num


def _make_community_key(
    resblock_id: str | None,
    name: str | None,
    district_id: str | None,
) -> str:
    rid = str(resblock_id or "").strip()
    if rid:
        return f"id:{rid}"
    cname = re.sub(r"\s+", "", str(name or "").strip())
    return f"name:{str(district_id or '').strip()}:{cname}"


def _norm_district_id(district_id: str | None, district_name: str | None) -> tuple[str | None, str | None]:
    did = str(district_id or "").strip() or None
    if did and did in _DISTRICT_NAME_BY_ID:
        return did, _DISTRICT_NAME_BY_ID[did]
    dname_clean = sanitize_public_text(district_name)
    if not did and dname_clean:
        norm = dname_clean
        for sfx in ("区", "市", "县"):
            if len(norm) > 2 and norm.endswith(sfx):
                norm = norm[:-1]
                break
        did = _DISTRICT_ID_BY_NORM_NAME.get(norm) or _DISTRICT_ID_BY_NORM_NAME.get(dname_clean)
    return did, (_DISTRICT_NAME_BY_ID.get(did) if did else dname_clean)


# -- standalone SQLite adapters ---------------------------------------------


class _InternalCodeMapStore:
    """Thread-safe permanent map between CRM IDs and CD-R/CD-S public codes."""

    def __init__(self, db_path: str) -> None:
        self._path = Path(db_path)
        self._lock = threading.RLock()
        self._initialized = False

    @contextmanager
    def _connect(self) -> Any:
        with self._lock:
            if not self._initialized:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                if not self._initialized:
                    conn.execute("PRAGMA journal_mode=DELETE")
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS code_map (
                            public_code TEXT PRIMARY KEY,
                            biz_type TEXT NOT NULL,
                            internal_listing_id TEXT NOT NULL,
                            created_at TEXT NOT NULL,
                            UNIQUE (biz_type, internal_listing_id)
                        )
                        """
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_code_map_internal"
                        " ON code_map (biz_type, internal_listing_id)"
                    )
                    self._initialized = True
                yield conn
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
            (table_name,),
        ).fetchone()
        return row is not None

    def get_or_create(self, biz_type: str, internal_listing_id: str, *, now: datetime) -> str:
        raw_id = str(internal_listing_id).strip()
        if not raw_id:
            raise ValueError("internal_listing_id must not be empty")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT public_code FROM code_map"
                " WHERE biz_type = ? AND internal_listing_id = ?",
                (biz_type, raw_id),
            ).fetchone()
            if row is not None:
                return str(row["public_code"])
            has_pcm = self._table_exists(conn, "public_code_map")
            if has_pcm:
                pcm_row = conn.execute(
                    "SELECT public_code FROM public_code_map"
                    " WHERE biz_type = ? AND raw_listing_id = ?",
                    (biz_type, raw_id),
                ).fetchone()
                if pcm_row is not None:
                    return str(pcm_row["public_code"])
            stamp = now.astimezone(UTC).isoformat()
            for attempt in range(32):
                candidate = _generate_public_code(biz_type, raw_id, attempt=attempt)
                collision = conn.execute(
                    "SELECT biz_type, internal_listing_id FROM code_map WHERE public_code = ?",
                    (candidate,),
                ).fetchone()
                if collision is not None:
                    if (
                        collision["biz_type"] == biz_type
                        and collision["internal_listing_id"] == raw_id
                    ):
                        return candidate
                    continue
                if has_pcm:
                    pcm_collision = conn.execute(
                        "SELECT biz_type, raw_listing_id FROM public_code_map WHERE public_code = ?",
                        (candidate,),
                    ).fetchone()
                    if pcm_collision is not None:
                        if (
                            pcm_collision["biz_type"] == biz_type
                            and pcm_collision["raw_listing_id"] == raw_id
                        ):
                            return candidate
                        continue
                conn.execute(
                    "INSERT INTO code_map (public_code, biz_type, internal_listing_id, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (candidate, biz_type, raw_id, stamp),
                )
                return candidate
        raise RuntimeError(f"Failed to allocate public code for {biz_type}:{raw_id}")

    def resolve(self, public_code: str) -> tuple[str, str] | None:
        if not self._path.is_file():
            return None
        code = str(public_code or "").strip().upper()
        if not code or not PUBLIC_CODE_RE.match(code):
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT biz_type, internal_listing_id FROM code_map WHERE public_code = ?",
                (code,),
            ).fetchone()
            if row is not None:
                return str(row["biz_type"]), str(row["internal_listing_id"])
            if self._table_exists(conn, "public_code_map"):
                pcm_row = conn.execute(
                    "SELECT biz_type, raw_listing_id FROM public_code_map WHERE public_code = ?",
                    (code,),
                ).fetchone()
                if pcm_row is not None:
                    return str(pcm_row["biz_type"]), str(pcm_row["raw_listing_id"])
            return None


class _GeoMasterLocalStore:
    """Read-only spatial lookup + non-destructive passive community coord writer."""

    def __init__(self, db_path: str) -> None:
        self._path = Path(db_path)
        self._write_lock = threading.Lock()

    def _open_ro(self) -> sqlite3.Connection | None:
        if not self._path.is_file():
            return None
        try:
            conn = sqlite3.connect(
                self._path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            return conn
        except sqlite3.Error:
            return None

    @staticmethod
    def _tables(conn: sqlite3.Connection) -> set[str]:
        return {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

    def district_centers(self) -> dict[str, tuple[float, float]]:
        conn = self._open_ro()
        if conn is None:
            return {}
        try:
            if "geo_districts" not in self._tables(conn):
                return {}
            rows = conn.execute(
                "SELECT district_id, center_lat, center_lng FROM geo_districts"
                " WHERE center_lat IS NOT NULL AND center_lng IS NOT NULL"
            ).fetchall()
            return {str(r["district_id"]): (float(r["center_lat"]), float(r["center_lng"])) for r in rows}
        finally:
            conn.close()

    def bizcircle_centers(self) -> tuple[dict[tuple[str, str], tuple[float, float]], dict[str, tuple[float, float, str | None]]]:
        conn = self._open_ro()
        if conn is None:
            return {}, {}
        try:
            if "geo_bizcircles" not in self._tables(conn):
                return {}, {}
            rows = conn.execute(
                "SELECT district_id, name, center_lat, center_lng FROM geo_bizcircles"
                " WHERE center_lat IS NOT NULL AND center_lng IS NOT NULL"
            ).fetchall()
            by_pair: dict[tuple[str, str], tuple[float, float]] = {}
            by_name: dict[str, tuple[float, float, str | None]] = {}
            for r in rows:
                did = str(r["district_id"] or "")
                name = str(r["name"] or "")
                lat, lng = float(r["center_lat"]), float(r["center_lng"])
                by_pair[(did, name)] = (lat, lng)
                by_name.setdefault(name, (lat, lng, did or None))
            return by_pair, by_name
        finally:
            conn.close()

    def bubble_regions(self) -> tuple[dict[str, _MapRegion], dict[str, _MapRegion]]:
        conn = self._open_ro()
        if conn is None:
            return {}, {}
        try:
            tables = self._tables(conn)
            regions = []
            for table, key in (("geo_districts", "district_id"), ("geo_bizcircles", "bizcircle_id")):
                rows = conn.execute(f"SELECT * FROM {table}").fetchall() if table in tables else ()
                regions.append({
                    str(row[key]): _MapRegion(
                        name=row["name"], district_id=row["district_id"],
                        lat=row["center_lat"], lng=row["center_lng"],
                        border=(row["border_text"] or "") if "border_text" in row.keys() else "",
                    )
                    for row in rows
                })
            return regions[0], regions[1]
        finally:
            conn.close()

    def list_communities(self) -> list[dict[str, Any]]:
        conn = self._open_ro()
        if conn is None:
            return []
        try:
            if "geo_communities" not in self._tables(conn):
                return []
            rows = conn.execute("SELECT * FROM geo_communities").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_community(
        self,
        *,
        resblock_id: str | None = None,
        community_key: str | None = None,
        name: str | None = None,
        district_id: str | None = None,
    ) -> dict[str, Any] | None:
        conn = self._open_ro()
        if conn is None:
            return None
        try:
            if "geo_communities" not in self._tables(conn):
                return None
            if community_key:
                row = conn.execute(
                    "SELECT * FROM geo_communities WHERE community_key = ?", (community_key,)
                ).fetchone()
                if row is not None:
                    return dict(row)
            if resblock_id:
                row = conn.execute(
                    "SELECT * FROM geo_communities WHERE resblock_id = ? LIMIT 1", (str(resblock_id),)
                ).fetchone()
                if row is not None:
                    return dict(row)
            if name and district_id:
                row = conn.execute(
                    "SELECT * FROM geo_communities WHERE name = ? AND district_id = ? LIMIT 1",
                    (name, district_id),
                ).fetchone()
                if row is not None:
                    return dict(row)
            if name:
                row = conn.execute(
                    "SELECT * FROM geo_communities WHERE name = ? LIMIT 1", (name,)
                ).fetchone()
                if row is not None:
                    return dict(row)
            return None
        finally:
            conn.close()

    def find_subway_stations(
        self,
        *,
        line_id: str | None = None,
        station_id: str | None = None,
    ) -> list[dict[str, Any]]:
        conn = self._open_ro()
        if conn is None:
            return []
        try:
            if "geo_subway_stations" not in self._tables(conn):
                return []
            if station_id:
                rows = conn.execute(
                    "SELECT * FROM geo_subway_stations WHERE station_id = ?", (station_id,)
                ).fetchall()
            elif line_id:
                rows = conn.execute(
                    "SELECT * FROM geo_subway_stations WHERE line_id = ?", (line_id,)
                ).fetchall()
            else:
                rows = []
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def find_community_keys_near_subway(
        self,
        *,
        line_id: str | None,
        station_id: str | None,
        max_distance_m: int,
    ) -> set[str]:
        conn = self._open_ro()
        if conn is None:
            return set()
        try:
            tables = self._tables(conn)
            keys: set[str] = set()
            if "community_subway_edges" in tables:
                if station_id:
                    rows = conn.execute(
                        "SELECT community_key FROM community_subway_edges"
                        " WHERE station_id = ? AND distance_m <= ?",
                        (station_id, max_distance_m),
                    ).fetchall()
                elif line_id:
                    rows = conn.execute(
                        "SELECT community_key FROM community_subway_edges"
                        " WHERE line_id = ? AND distance_m <= ?",
                        (line_id, max_distance_m),
                    ).fetchall()
                else:
                    rows = []
                keys.update(str(r["community_key"]) for r in rows)
            if not keys and "geo_subway_stations" in tables and "geo_communities" in tables:
                if station_id:
                    stations = conn.execute(
                        "SELECT lat, lng FROM geo_subway_stations WHERE station_id = ?",
                        (station_id,),
                    ).fetchall()
                elif line_id:
                    stations = conn.execute(
                        "SELECT lat, lng FROM geo_subway_stations WHERE line_id = ?",
                        (line_id,),
                    ).fetchall()
                else:
                    stations = []
                if stations:
                    comms = conn.execute(
                        "SELECT community_key, lat, lng FROM geo_communities"
                        " WHERE lat IS NOT NULL AND lng IS NOT NULL"
                    ).fetchall()
                    for c in comms:
                        clat, clng = float(c["lat"]), float(c["lng"])
                        if any(
                            haversine_meters(clat, clng, float(s["lat"]), float(s["lng"])) <= max_distance_m
                            for s in stations
                        ):
                            keys.add(str(c["community_key"]))
            return keys
        finally:
            conn.close()

    def get_community_subway_edges(self, community_key: str) -> list[dict[str, Any]]:
        if not community_key:
            return []
        conn = self._open_ro()
        if conn is None:
            return []
        try:
            if "community_subway_edges" not in self._tables(conn):
                return []
            rows = conn.execute(
                "SELECT station_id, line_id, line_name, station_name, distance_m, walk_minutes"
                " FROM community_subway_edges WHERE community_key = ?"
                " ORDER BY distance_m ASC LIMIT 5",
                (community_key,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def get_community_profile(self, community_key: str) -> dict[str, Any] | None:
        if not community_key:
            return None
        conn = self._open_ro()
        if conn is None:
            return None
        try:
            if "community_profiles" not in self._tables(conn):
                return None
            row = conn.execute(
                "SELECT * FROM community_profiles WHERE community_key = ?",
                (community_key,),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def persist_passive_community_coords(
        self,
        records: Sequence[tuple[str, str, float, float]],
        *,
        now: datetime,
    ) -> None:
        """Passively backfill new community (lat, lng) without overwriting existing coords."""
        if not records or not self._path.is_file():
            return
        stamp = now.astimezone(UTC).isoformat()
        with self._write_lock:
            conn = sqlite3.connect(str(self._path), timeout=5.0)
            try:
                has_table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='geo_communities'"
                ).fetchone()
                if has_table is None:
                    return
                for rid, name, lat, lng in records:
                    ckey = _make_community_key(rid, name, None)
                    conn.execute(
                        """
                        INSERT INTO geo_communities (
                            community_key, resblock_id, name, lat, lng, source, updated_at
                        ) VALUES (?, ?, ?, ?, ?, 'live_bubble', ?)
                        ON CONFLICT(community_key) DO UPDATE SET
                            resblock_id = COALESCE(geo_communities.resblock_id, excluded.resblock_id),
                            name = COALESCE(NULLIF(geo_communities.name, ''), excluded.name),
                            lat = COALESCE(geo_communities.lat, excluded.lat),
                            lng = COALESCE(geo_communities.lng, excluded.lng),
                            source = COALESCE(geo_communities.source, excluded.source),
                            updated_at = excluded.updated_at
                        """,
                        (ckey, rid, name, lat, lng, stamp),
                    )
                conn.commit()
            except sqlite3.Error as exc:
                logger.debug("passive community coord persist skipped: %s", exc)
            finally:
                conn.close()


# -- AI vision left-join helpers --------------------------------------------


def _load_vision_for_pairs(
    vision_db_path: str,
    pairs: Sequence[tuple[str, str]],
) -> tuple[
    dict[tuple[str, str], dict[str, Any]],
    dict[tuple[str, str], dict[str, Any]],
    dict[str, dict[str, Any]],
]:
    """Batch read-only lookup into archive_vision.sqlite3 for the given `(biz, listing_id)` pairs."""
    if not vision_db_path or not pairs:
        return {}, {}, {}
    p = Path(vision_db_path)
    if not p.is_file():
        return {}, {}, {}
    try:
        conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
    except sqlite3.Error:
        return {}, {}, {}

    vision_map: dict[tuple[str, str], dict[str, Any]] = {}
    photo_vision_map: dict[tuple[str, str], dict[str, Any]] = {}
    obs_map: dict[str, dict[str, Any]] = {}
    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        unique_ids = sorted({lid for _, lid in pairs})
        placeholders = ",".join("?" for _ in unique_ids)
        if "listing_vision" in tables and unique_ids:
            for r in conn.execute(
                f"SELECT * FROM listing_vision WHERE listing_id IN ({placeholders})",
                unique_ids,
            ).fetchall():
                d = dict(r)
                vision_map[(str(d.get("biz") or ""), str(d.get("listing_id") or ""))] = d
        if "listing_photo_vision" in tables and unique_ids:
            for r in conn.execute(
                f"SELECT * FROM listing_photo_vision WHERE listing_id IN ({placeholders})",
                unique_ids,
            ).fetchall():
                d = dict(r)
                photo_vision_map[(str(d.get("biz") or ""), str(d.get("listing_id") or ""))] = d
        if "image_observation" in tables and vision_map:
            urls = sorted({
                norm
                for v in vision_map.values()
                if (norm := normalize_cdn_base_url(v.get("source_url"))) is not None
            })
            if urls:
                u_ph = ",".join("?" for _ in urls)
                for r in conn.execute(
                    f"SELECT image_url, status, labels_json, derived_json FROM image_observation"
                    f" WHERE status = 'ok' AND image_url IN ({u_ph})",
                    urls,
                ).fetchall():
                    d = dict(r)
                    norm = normalize_cdn_base_url(d.get("image_url"))
                    if norm:
                        obs_map[norm] = d
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return vision_map, photo_vision_map, obs_map


def _extract_vision_features(
    vis: dict[str, Any] | None,
    pvis: dict[str, Any] | None,
    obs: dict[str, Any] | None,
    *,
    floor_band: str | None,
    property_purpose: str | None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    vis = vis or {}
    pvis = pvis or {}
    obs = obs or {}

    derived: dict[str, Any] = {}
    labels: list[str] = []
    if obs.get("derived_json"):
        try:
            parsed = json.loads(str(obs["derived_json"]))
            if isinstance(parsed, dict):
                derived = parsed
        except Exception:
            pass
    if obs.get("labels_json"):
        try:
            parsed_l = json.loads(str(obs["labels_json"]))
            if isinstance(parsed_l, list):
                labels = [str(x) for x in parsed_l]
        except Exception:
            pass

    def _flag(key: str, label_kw: str | None = None) -> int | None:
        v = vis.get(key)
        if v is not None:
            return int(v)
        dv = derived.get(key)
        if dv is not None:
            return 1 if dv else 0
        if label_kw and any(label_kw in lb for lb in labels):
            return 1
        return None

    open_k = _flag("has_open_kitchen", "开放式厨房")
    if open_k is None and pvis.get("kitchen_open") is not None:
        open_k = int(pvis["kitchen_open"])

    fields: dict[str, Any] = {
        "has_balcony": _flag("has_balcony"),
        "balcony_count": _as_int(vis.get("balcony_count") or derived.get("balcony_count")),
        "has_garden": _flag("has_garden"),
        "garden_position": sanitize_public_text(vis.get("garden_position") or derived.get("garden_position")),
        "has_terrace": _flag("has_terrace"),
        "has_study": _flag("has_study"),
        "has_walk_in_closet": _flag("has_walk_in_closet", "衣帽间"),
        "has_open_kitchen": open_k,
        "is_duplex": _flag("is_duplex", "复式"),
        "is_photo_not_plan": _as_int(vis.get("is_photo_not_plan")),
        "toilet_type": sanitize_public_text(pvis.get("toilet_type")),
        "has_smart_toilet": _as_int(pvis.get("has_smart_toilet")),
        "has_wet_dry_separation": _as_int(pvis.get("has_wet_dry_separation")),
        "has_bright_bathroom": _as_int(pvis.get("has_bright_bathroom")),
        "has_bright_kitchen": _as_int(pvis.get("has_bright_kitchen")),
        "decoration_level": sanitize_public_text(pvis.get("decoration_level")),
        "lighting": sanitize_public_text(pvis.get("lighting")),
        "has_washing_machine": _as_int(pvis.get("has_washing_machine")),
        "has_fridge": _as_int(pvis.get("has_fridge")),
        "has_floor_to_ceiling_window": _as_int(pvis.get("has_floor_to_ceiling_window")),
    }

    highlights: list[str] = []
    if fields["has_balcony"] == 1:
        cnt = fields["balcony_count"]
        highlights.append(f"{cnt}个阳台" if cnt and cnt >= 2 else "带阳台")
    if fields["has_garden"] == 1:
        highlights.append(
            f"带花园({fields['garden_position']})" if fields["garden_position"] else "带花园"
        )
    for key, label in (
        ("has_terrace", "带露台"),
        ("has_study", "独立书房"),
        ("has_walk_in_closet", "带衣帽间"),
        ("has_open_kitchen", "开放式厨房"),
        ("is_duplex", "复式/跃层"),
        ("has_wet_dry_separation", "卫生间干湿分离"),
        ("has_bright_bathroom", "明卫"),
        ("has_bright_kitchen", "明厨"),
        ("has_smart_toilet", "智能马桶"),
        ("has_floor_to_ceiling_window", "落地窗"),
        ("has_washing_machine", "配洗衣机"),
        ("has_fridge", "配冰箱"),
    ):
        if fields[key] == 1:
            highlights.append(label)
    if fields["lighting"]:
        highlights.append(f"采光:{fields['lighting']}")

    notices: list[str] = []
    if fields["is_photo_not_plan"] == 1:
        notices.append("原户型图为实拍替代，已自动隐藏")
    if vis.get("rooms_conflict") == 1:
        notices.append("户型图标注室数与文字描述存在差异，建议核实")
    if vis.get("use_conflict") == 1:
        notices.append("户型图用途标识与登记用途存在差异，建议核实")
    if vis.get("is_parking") == 1 or (property_purpose and "车" in property_purpose):
        notices.append("车位/车库房源")
    elif vis.get("is_shop") == 1 or vis.get("is_office") == 1 or vis.get("is_warehouse") == 1:
        notices.append("商业/办公/仓储用途房源")
    if floor_band == "地下室":
        notices.append("地下室房源")

    return fields, highlights, notices


def _has_vision_or_extra_filters(filters: Mapping[str, Any]) -> bool:
    if filters.get("exclude_fake_plan") or filters.get("exclude_floor_bands"):
        return True
    if filters.get("decoration_level") or filters.get("lighting") or filters.get("toilet_type"):
        return True
    if filters.get("has_elevator") is not None:
        return True
    return any(filters.get(col) is not None for col in _VISION_BOOL_COLS)


def _is_parking_listing(
    *,
    community: str | None,
    layout: str | None,
    stat_function: str | None,
    property_purpose: str | None,
    vis: Mapping[str, Any] | None,
) -> bool:
    if vis and _as_int(vis.get("is_parking")) == 1:
        return True
    for raw in (stat_function, property_purpose):
        if not raw:
            continue
        s = str(raw).strip()
        if s in _PARKING_CODES or "车位" in s or "车库" in s:
            return True
    for text in (community, layout):
        if text and ("车位" in text or "车库" in text):
            return True
    return False


# -- bridge core ------------------------------------------------------------


class LiveMapBridge:
    """In-process live CRM bridge powering 8020 `/api/v1/internal/live-map/*`."""

    def __init__(
        self,
        *,
        settings: Settings,
        service: ConnectorService,
        rental_store: RentalArchiveStore,
        sale_store: SaleArchiveStore,
        now: Callable[[], datetime] | None = None,
        mono_clock: Callable[[], float] | None = None,
        vision_db_path: str | None = None,
    ) -> None:
        self._settings = settings
        self._service = service
        self._rental_store = rental_store
        self._sale_store = sale_store
        self._now = now or (lambda: datetime.now(UTC))
        self._mono = mono_clock or time_module.monotonic
        import os

        self._vision_db_path = (
            vision_db_path
            or os.getenv("CC_ARCHIVE_VISION_DB_PATH", "").strip()
            or str(Path(settings.rental_archive_db_path).with_name("archive_vision.sqlite3"))
        )
        self._code_map = _InternalCodeMapStore(settings.client_map_internal_code_map_db_path)
        self._geo = _GeoMasterLocalStore(settings.client_map_geo_master_db_path)
        self._map_limiter = _SlidingWindowRateLimiter(
            settings.live_map_upstream_map_rpm, mono=self._mono
        )
        self._detail_limiter = _SlidingWindowRateLimiter(
            settings.live_map_upstream_detail_rpm, mono=self._mono
        )
        self._singleflight = _SingleflightGroup()
        self._bubble_cache = _TTLCache(mono=self._mono)
        self._listings_cache = _TTLCache(mono=self._mono)
        self._live_row_cache = _TTLCache(mono=self._mono)
        self._community_coords_cache: dict[str, tuple[float, float]] = {}

    def _publication(self) -> PublicationManifest:
        return load_publication_manifest(self._settings.client_map_publication_file)

    def _recent_live_listing(self, cached: Mapping[str, Any] | None, now: datetime) -> bool:
        if not cached:
            return False
        listed_at = cached.get("listed_live_at")
        return isinstance(listed_at, datetime) and (
            timedelta(0) <= now - listed_at <=
            timedelta(seconds=self._settings.live_map_listings_cache_seconds)
        )

    def _currently_listed(self, biz_type: str, raw_id: str, now: datetime) -> bool:
        store = self._rental_store if biz_type == "rental" else self._sale_store
        if raw_id in store.inactive_listing_ids([raw_id]):
            return False
        return raw_id in store.active_listing_ids([raw_id]) or self._recent_live_listing(
            self._live_row_cache.get((biz_type, raw_id)), now,
        )

    def _may_publish_detail(self, biz_type: str, raw_id: str, now: datetime) -> bool:
        manifest = self._publication()
        active = biz_type in manifest.all_active_biz_types and self._currently_listed(biz_type, raw_id, now)
        return manifest.is_listing_approved(biz_type, raw_id, now=now, active=active)

    def _refresh_public_listing(self, biz_type: str, raw_id: str) -> bool:
        now = self._now()
        manifest = self._publication()
        if biz_type not in manifest.all_active_biz_types or not manifest.is_listing_approved(
            biz_type, raw_id, now=now, active=True,
        ):
            return False
        if not is_within_live_window(
            now, self._settings.live_map_window_start, self._settings.live_map_window_end,
        ):
            return False
        store = self._rental_store if biz_type == "rental" else self._sale_store
        if raw_id in store.inactive_listing_ids([raw_id]):
            return False
        if self._currently_listed(biz_type, raw_id, now):
            return True

        self._map_limiter.consume()
        if biz_type == "rental":
            page = self._service.search_rental_listings(
                RentalListingFilters(
                    community_keyword=None, resblock_ids=(), listing_id=raw_id, scope="all",
                    monthly_rent_yuan=None, area_sqm=None, rooms=(), orientations=(),
                    page=1, page_size=20,
                ),
            )
        else:
            page = self._service.search_sale_listings(
                SaleListingFilters(
                    scope="all", community_ids=(), district_id=None, listing_id=raw_id,
                    price_wan=None, area_sqm=None, rooms=(), floors=(), orientations=(),
                    house_layouts=(), tags=(), select=(), house_age=None, visitable_times=None,
                    payment_mode=None, building_type=None, sort="default", page=1,
                ),
            )
        row = next((item for item in page.items if item.listing_id == raw_id), None)
        if row is None:
            return False

        pair = ("rent" if biz_type == "rental" else "sale", raw_id)
        vis, photo_vis, observations = _load_vision_for_pairs(self._vision_db_path, [pair])
        if _is_parking_listing(
            community=row.community, layout=row.layout,
            stat_function=row.stat_function if isinstance(row, SaleListing) else None,
            property_purpose=None, vis=vis.get(pair),
        ):
            return False
        values = {
            "now_dt": self._now(), "fallback_district_id": None,
            "vis": vis.get(pair), "pvis": photo_vis.get(pair), "obs_map": observations,
        }
        card = (
            self._project_rental_card(row, **values)
            if isinstance(row, RentalListing)
            else self._project_sale_card(row, **values)
        )
        return card is not None and self._may_publish_detail(biz_type, raw_id, self._now())

    @staticmethod
    def _approved_media(
        payload: Mapping[str, Any],
        *,
        manifest: PublicationManifest,
        biz_type: str,
        raw_id: str,
        now: datetime,
        active: bool = False,
    ) -> dict[str, Any]:
        def approved(kind: str, url: Any) -> bool:
            return isinstance(url, str) and manifest.is_image_approved(
                biz_type, raw_id, kind, normalize_cdn_base_url(url), now=now, active=active
            )

        result = dict(payload)
        for key, kind in (
            ("cover_thumb_url", "cover"), ("cover_large_url", "cover"),
            ("floor_plan_url", "floor_plan"),
        ):
            if key in result and not approved(kind, result[key]):
                result[key] = None
        if "photo_groups" in result:
            result["photo_groups"] = [
                group for group in result["photo_groups"]
                if approved("gallery", group.get("thumb_url"))
                and approved("gallery", group.get("large_url"))
            ]
        return result

    def _require_enabled_and_window(self) -> datetime:
        if not self._settings.live_map_enabled:
            raise LiveMapDisabledError()
        now_dt = self._now()
        if not is_within_live_window(
            now_dt,
            self._settings.live_map_window_start,
            self._settings.live_map_window_end,
        ):
            raise LiveMapWindowClosedError(
                f"CRM 实时找房开放时间为 {self._settings.live_map_window_start}"
                f"-{self._settings.live_map_window_end}（北京时间），当前处于夜间休眠时段"
            )
        self._service._require_ready()
        return now_dt

    def health(self) -> dict[str, Any]:
        now_dt = self._now()
        within = is_within_live_window(
            now_dt,
            self._settings.live_map_window_start,
            self._settings.live_map_window_end,
        )
        local_date = now_dt.astimezone(SHANGHAI).date().isoformat()
        rental_counters = self._rental_store.daily_counters(local_date)
        sale_counters = self._sale_store.daily_counters(local_date)
        return {
            "status": "ok" if self._settings.live_map_enabled else "disabled",
            "mode": "live_crm",
            "enabled": self._settings.live_map_enabled,
            "within_window": within,
            "window_start": self._settings.live_map_window_start,
            "window_end": self._settings.live_map_window_end,
            "local_time_shanghai": now_dt.astimezone(SHANGHAI).isoformat(),
            "crm_connection_state": self._service.connection_status().state.value,
            "publication_ready": self._publication().available,
            "rate_limits": {
                "map_rpm": self._settings.live_map_upstream_map_rpm,
                "detail_rpm": self._settings.live_map_upstream_detail_rpm,
                "map_used_last_60s": self._map_limiter.used_count(),
                "detail_used_last_60s": self._detail_limiter.used_count(),
            },
            "caches": {
                "bubble_entries": len(self._bubble_cache),
                "listing_entries": len(self._listings_cache),
                "live_row_entries": len(self._live_row_cache),
            },
            "daily_counters": {
                "local_date": local_date,
                "rental_requests": rental_counters.request_count,
                "rental_details": rental_counters.detail_count,
                "sale_requests": sale_counters.request_count,
                "sale_details": sale_counters.detail_count,
            },
        }

    def _may_report_crm_inventory(self, biz_type: str) -> bool:
        manifest = self._publication()
        if not manifest.available or biz_type not in manifest.all_active_biz_types:
            return False
        now = self._now()
        # An upstream aggregate cannot apply a per-listing publication exception.
        return not any(biz == biz_type for biz, _ in manifest.revocations) and all(
            manifest.is_listing_approved(biz, raw_id, now=now, active=True)
            for biz, raw_id in manifest.listings if biz == biz_type
        )

    # -- bubbles ------------------------------------------------------------

    def query_bubbles(
        self,
        *,
        biz_type: str,
        bounds: dict[str, float] | None = None,
        zoom: int = 12,
        circle: dict[str, float] | None = None,
        polygon: list[dict[str, float]] | None = None,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        subway_line_id: str | None = None,
        subway_station_id: str | None = None,
        max_subway_distance_m: int = 1500,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        level = _zoom_to_level(zoom)
        native_scope = (
            not any((circle, polygon, subway_line_id, subway_station_id, filters))
            and (level != "district" or not (biz_circle or community_key))
            and (level == "community" or not community_key)
        )
        if native_scope and self._may_report_crm_inventory(biz_type):
            result = self._query_candidate_bubbles(
                biz_type=biz_type, bounds=bounds, zoom=zoom,
                district_id=district_id, biz_circle=biz_circle, community_key=community_key,
            )
            if self._may_report_crm_inventory(biz_type):
                bubbles = [
                    b for b in result["bubbles"]
                    if b["count"] > 0 and b["lat"] is not None and b["lng"] is not None
                ]
                return {
                    **result,
                    "bubbles": bubbles,
                    "unlocated_count": result["total_count"] - sum(b["count"] for b in bubbles),
                    "total_scope": "crm_inventory",
                }
        snapshot = self._query_listing_snapshot(
            biz_type=biz_type, bounds=bounds, circle=circle, polygon=polygon,
            district_id=district_id, biz_circle=biz_circle, community_key=community_key,
            subway_line_id=subway_line_id, subway_station_id=subway_station_id,
            max_subway_distance_m=max_subway_distance_m, filters=filters,
        )
        district_centers = self._geo.district_centers() if level == "district" else {}
        circle_centers = self._geo.bizcircle_centers()[0] if level == "bizcircle" else {}
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for card in snapshot["items"]:
            district = card.get("district_id") or ""
            label = (
                district if level == "district"
                else card.get("biz_circle") if level == "bizcircle"
                else card.get("community_key")
            )
            if label:
                groups.setdefault((district, label), []).append(card)

        plot_bounds = self._parse_bounds(bounds) if level != "district" else None
        bubbles: list[dict[str, Any]] = []
        for (district, label), group in groups.items():
            first = group[0]
            located = [c for c in group if c.get("lat") is not None and c.get("lng") is not None]
            if level == "district":
                center = district_centers.get(district)
                name = first.get("district_name") or district
                group_id = district
            elif level == "bizcircle":
                center = circle_centers.get((district, label))
                name = label
                group_id = f"{district}:{label}"
            else:
                center = None
                name = first["community_name"]
                group_id = label.removeprefix("id:")
            if center is None and located:
                center = (
                    sum(c["lat"] for c in located) / len(located),
                    sum(c["lng"] for c in located) / len(located),
                )
            if center is None or (plot_bounds is not None and not _in_bounds(*center, plot_bounds)):
                continue
            bubbles.append({
                "id": group_id,
                "name": name,
                "level": level,
                "count": len(group),
                "avg_price": sum(c["price_num"] for c in group) / len(group),
                "lat": center[0],
                "lng": center[1],
                "district_id": district or None,
                "district_name": first.get("district_name"),
                "biz_circle": first.get("biz_circle") if level != "district" else None,
            })
        bubbles.sort(key=lambda item: (-item["count"], item["id"]))
        result = {
            "biz_type": biz_type, "zoom": zoom, "level": level, "source": "live_crm",
            "total_count": len(snapshot["items"]), "bubbles": bubbles,
            "unlocated_count": len(snapshot["items"]) - sum(b["count"] for b in bubbles),
            "partial_results": snapshot["partial_results"],
        }
        scan_sensitive_leaks(result)
        return result

    def _query_candidate_bubbles(
        self,
        *,
        biz_type: str,
        bounds: dict[str, float] | None = None,
        zoom: int = 12,
        circle: dict[str, float] | None = None,
        polygon: list[dict[str, float]] | None = None,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        subway_line_id: str | None = None,
        subway_station_id: str | None = None,
        max_subway_distance_m: int = 1500,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now_dt = self._require_enabled_and_window()
        if biz_type not in ("rental", "sale"):
            raise LiveMapInvalidInputError(f"Unsupported biz_type: {biz_type}")

        level = _zoom_to_level(zoom)
        f = filters or {}
        req_bounds = self._parse_bounds(bounds)

        if level == "district":
            query_bounds = CHENGDU_CITY_BOUNDS
            ttl = float(self._settings.live_map_district_cache_seconds)
        elif level == "bizcircle":
            query_bounds = _quantize_bounds(req_bounds or CHENGDU_CITY_BOUNDS, 0.01)
            ttl = float(self._settings.live_map_bizcircle_cache_seconds)
        else:
            query_bounds = _quantize_bounds(req_bounds or CHENGDU_CITY_BOUNDS, 0.002)
            ttl = float(self._settings.live_map_community_cache_seconds)

        upstream_filter_key = self._upstream_bubble_filter_key(biz_type, f)
        split_viewport = req_bounds is not None and level != "district"
        cache_key = (
            "bubbles",
            biz_type,
            level,
            query_bounds.min_latitude,
            query_bounds.max_latitude,
            query_bounds.min_longitude,
            query_bounds.max_longitude,
            upstream_filter_key,
            split_viewport,
        )

        cached_viewport = self._bubble_cache.get(cache_key)
        if cached_viewport is None:
            def _load() -> tuple[list[dict[str, Any]], bool]:
                cached = self._bubble_cache.get(cache_key)
                if cached is not None:
                    return cached
                self._map_limiter.consume()
                bubbles, capped = self._fetch_upstream_bubbles(
                    biz_type=biz_type, level=level, bounds=query_bounds, filters=f, now_dt=now_dt,
                )
                if capped and split_viewport:
                    by_id = {bubble["id"]: bubble for bubble in bubbles}
                    capped = False
                    for subview in _bubble_subviews(query_bounds):
                        self._require_enabled_and_window()
                        try:
                            self._map_limiter.consume()
                            chunk, chunk_capped = self._fetch_upstream_bubbles(
                                biz_type=biz_type, level=level, bounds=subview, filters=f, now_dt=now_dt,
                            )
                        except (LiveMapRateLimitedError, UpstreamRateLimitedError, UpstreamChangedError, UpstreamInvalidInputError):
                            capped = True
                            break
                        capped |= chunk_capped
                        for bubble in chunk:
                            by_id.setdefault(bubble["id"], bubble)
                    bubbles = sorted(by_id.values(), key=lambda b: (-b["count"], b["id"]))
                result = (bubbles, capped)
                self._bubble_cache.set(cache_key, result, ttl)
                return result

            cached_viewport = self._singleflight.do(cache_key, _load)

        raw_bubbles, capped = cached_viewport
        unresolved_region = False
        if district_id or biz_circle:
            unresolved_region = any(
                (req_bounds is None or level == "district" or _in_bounds(b["lat"], b["lng"], req_bounds))
                and (not district_id or b["district_id"] in (None, district_id))
                and (not biz_circle or b["biz_circle"] in (None, biz_circle))
                and ((district_id and not b["district_id"]) or (biz_circle and not b["biz_circle"]))
                for b in raw_bubbles
            )
        filtered = self._filter_bubbles_spatial(
            raw_bubbles,
            level=level,
            req_bounds=req_bounds,
            circle=circle,
            polygon=polygon,
            district_id=district_id,
            biz_circle=biz_circle,
            community_key=community_key,
            subway_line_id=subway_line_id,
            subway_station_id=subway_station_id,
            max_subway_distance_m=max_subway_distance_m,
        )

        out = {
            "biz_type": biz_type,
            "zoom": zoom,
            "level": level,
            "source": "live_crm",
            "partial_results": capped or unresolved_region,
            "total_count": sum(int(b.get("count") or 0) for b in filtered),
            "bubbles": filtered,
        }
        scan_sensitive_leaks(out)
        return out

    def _fetch_upstream_bubbles(
        self,
        *,
        biz_type: str,
        level: str,
        bounds: MapBounds,
        filters: Mapping[str, Any],
        now_dt: datetime,
    ) -> tuple[list[dict[str, Any]], bool]:
        rows: Sequence[RentalMapBubble | SaleMapBubble]
        if biz_type == "rental":
            rows = self._service.rental_map_bubbles(RentalMapBubbleFilters(
                city_id=CITY_ID_CHENGDU, data_source="ZF", bounds=bounds,
                group_type=level, group_id=None,
                condition_tokens=self._build_rental_bubble_tokens(filters),
            ))
        else:
            rows = self._service.sale_map_bubbles(SaleMapBubbleFilters(
                city_id=CITY_ID_CHENGDU, bounds=bounds,
                group_type=level, filters=self._build_sale_bubble_filters(filters),
            ))

        districts, bizcircles = self._geo.bubble_regions()
        comm_by_rid = {
            str(comm["resblock_id"]): comm
            for comm in self._geo.list_communities() if comm.get("resblock_id")
        } if level == "community" else {}

        out = []
        passive_coords: list[tuple[str, str, float, float]] = []
        for row in rows:
            if not row.bubble_id:
                continue
            bubble = self._build_normalized_bubble(
                row, level=level, districts=districts, bizcircles=bizcircles,
                meta=comm_by_rid.get(row.bubble_id),
            )
            out.append(bubble)
            lat, lng = bubble["lat"], bubble["lng"]
            if level == "community" and lat is not None and lng is not None:
                self._community_coords_cache[row.bubble_id] = (lat, lng)
                meta = comm_by_rid.get(row.bubble_id)
                if meta is None or meta.get("lat") is None or meta.get("lng") is None:
                    passive_coords.append((row.bubble_id, bubble["name"], lat, lng))
        if passive_coords:
            self._geo.persist_passive_community_coords(passive_coords, now=now_dt)

        out.sort(key=lambda item: (-item["count"], item["id"]))
        return out, level != "district" and len(rows) >= _UPSTREAM_BUBBLE_LIMITS[biz_type]

    @staticmethod
    def _build_normalized_bubble(
        row: RentalMapBubble | SaleMapBubble,
        *,
        level: str,
        districts: Mapping[str, _MapRegion],
        bizcircles: Mapping[str, _MapRegion],
        meta: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        name = sanitize_public_text(row.name) or row.bubble_id
        lat, lng = row.latitude, row.longitude
        district_id, district_name, biz_circle = None, None, None
        if level == "district":
            district_id, district_name = _norm_district_id(row.bubble_id, name)
            region = districts.get(district_id or "")
            if region and (lat is None or lng is None):
                lat, lng = region.lat, region.lng
        elif level == "bizcircle":
            region = bizcircles.get(row.bubble_id)
            if region is None:
                named = [region for region in bizcircles.values() if region.name == name]
                if len(named) == 1:
                    region = named[0]
            if region:
                district_id, district_name = _norm_district_id(region.district_id, None)
                if lat is None or lng is None:
                    lat, lng = region.lat, region.lng
            biz_circle = name
        else:
            if meta:
                district_id, district_name = _norm_district_id(meta.get("district_id"), meta.get("district_name"))
                biz_circle = sanitize_public_text(meta.get("biz_circle"))
                if lat is None or lng is None:
                    lat, lng = meta.get("lat"), meta.get("lng")
            if lat is not None and lng is not None and (not district_id or not biz_circle):
                matches = {
                    (region.district_id, region.name)
                    for region in bizcircles.values()
                    if (not district_id or region.district_id == district_id)
                    and (not biz_circle or region.name == biz_circle)
                    and region.contains(lat, lng)
                }
                if len(matches) == 1:
                    match_district, match_circle = next(iter(matches))
                    district_id = district_id or match_district
                    biz_circle = biz_circle or match_circle
                if not district_id:
                    district_matches = [
                        did for did, region in districts.items() if region.contains(lat, lng)
                    ]
                    if len(district_matches) == 1:
                        district_id = district_matches[0]
                if district_id and not district_name:
                    dist = districts.get(district_id)
                    district_name = dist.name if dist else _DISTRICT_NAME_BY_ID.get(district_id)

        return {
            "id": row.bubble_id, "name": name, "level": level, "count": int(row.count or 0),
            "avg_price": _parse_price_text(row.price_text) if isinstance(row, RentalMapBubble) else None,
            "unit_price": row.unit_price if isinstance(row, SaleMapBubble) else None,
            "lat": lat, "lng": lng,
            "district_id": district_id, "district_name": district_name, "biz_circle": biz_circle,
        }

    def _filter_bubbles_spatial(
        self,
        bubbles: Sequence[dict[str, Any]],
        *,
        level: str,
        req_bounds: MapBounds | None,
        circle: dict[str, float] | None,
        polygon: list[dict[str, float]] | None,
        district_id: str | None,
        biz_circle: str | None,
        community_key: str | None,
        subway_line_id: str | None,
        subway_station_id: str | None,
        max_subway_distance_m: int,
    ) -> list[dict[str, Any]]:
        target_rid: str | None = None
        target_name: str | None = None
        if community_key:
            if community_key.startswith("id:"):
                target_rid = community_key[3:].strip()
            elif community_key.startswith("name:"):
                target_name = community_key.split(":", 2)[-1].strip()
            else:
                target_rid = community_key

        subway_comm_keys: set[str] | None = None
        subway_rids: set[str] | None = None
        subway_district_ids: set[str] | None = None
        subway_bizcircles: set[str] | None = None
        subway_stations: list[dict[str, Any]] = []

        if subway_line_id or subway_station_id:
            subway_comm_keys = self._geo.find_community_keys_near_subway(
                line_id=subway_line_id,
                station_id=subway_station_id,
                max_distance_m=max_subway_distance_m,
            )
            subway_stations = self._geo.find_subway_stations(
                line_id=subway_line_id,
                station_id=subway_station_id,
            )
            subway_rids = set()
            subway_district_ids = set()
            subway_bizcircles = set()
            for c in self._geo.list_communities():
                if str(c["community_key"]) in subway_comm_keys:
                    if c.get("resblock_id"):
                        subway_rids.add(str(c["resblock_id"]))
                    if c.get("district_id"):
                        subway_district_ids.add(str(c["district_id"]))
                    if c.get("biz_circle"):
                        subway_bizcircles.add(str(c["biz_circle"]))
            for k in subway_comm_keys:
                if k.startswith("id:"):
                    subway_rids.add(k[3:])

        ring = [(float(p["lat"]), float(p["lng"])) for p in polygon] if polygon else None
        out: list[dict[str, Any]] = []
        for item in bubbles:
            lat = item.get("lat")
            lng = item.get("lng")
            if level != "district" and req_bounds is not None:
                if not _in_bounds(lat, lng, req_bounds):
                    continue
            if district_id and item.get("district_id") != district_id:
                continue
            if biz_circle and item.get("biz_circle") != biz_circle:
                continue
            if target_rid and level == "community" and item["id"] != target_rid:
                continue
            if target_name and level == "community" and item["name"] != target_name:
                continue

            if circle is not None:
                if lat is None or lng is None:
                    continue
                if haversine_meters(
                    float(circle["lat"]), float(circle["lng"]), float(lat), float(lng)
                ) > float(circle["radius_m"]):
                    continue
            if ring is not None:
                if lat is None or lng is None or not point_in_polygon(float(lat), float(lng), ring):
                    continue

            if subway_comm_keys is not None:
                if level == "district":
                    if item["id"] not in (subway_district_ids or set()):
                        continue
                elif level == "bizcircle":
                    near_station = bool(
                        lat is not None and lng is not None and subway_stations
                        and any(
                            haversine_meters(float(lat), float(lng), float(s["lat"]), float(s["lng"]))
                            <= max(max_subway_distance_m, 2500)
                            for s in subway_stations
                        )
                    )
                    if item["name"] not in (subway_bizcircles or set()) and not near_station:
                        continue
                else:
                    matched = item["id"] in (subway_rids or set()) or f"id:{item['id']}" in subway_comm_keys
                    if not matched and lat is not None and lng is not None and subway_stations:
                        matched = any(
                            haversine_meters(float(lat), float(lng), float(s["lat"]), float(s["lng"]))
                            <= max_subway_distance_m
                            for s in subway_stations
                        )
                    if not matched:
                        continue

            out.append(dict(item))
        return out

    # -- live listings ------------------------------------------------------

    def query_listings(
        self,
        *,
        biz_type: str,
        bounds: dict[str, float] | None = None,
        circle: dict[str, float] | None = None,
        polygon: list[dict[str, float]] | None = None,
        subway_line_id: str | None = None,
        subway_station_id: str | None = None,
        max_subway_distance_m: int = 1500,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        filters: dict[str, Any] | None = None,
        sort: str = "value_asc",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        offset = (page - 1) * page_size
        end = offset + page_size
        scope = dict(
            biz_type=biz_type, bounds=bounds, circle=circle, polygon=polygon,
            district_id=district_id, biz_circle=biz_circle, community_key=community_key,
            subway_line_id=subway_line_id, subway_station_id=subway_station_id,
            max_subway_distance_m=max_subway_distance_m, filters=filters,
        )
        report_inventory = not any((
            bounds, circle, polygon, biz_circle, community_key,
            subway_line_id, subway_station_id, filters,
        )) and self._may_report_crm_inventory(biz_type)
        # The default order follows the live search. Explicit sorts still operate
        # on the bounded, verified snapshot because CRM has no equivalent order
        # for all of the public sort options.
        row_window = (offset, end) if report_inventory and sort == "value_asc" else None
        snapshot = self._query_listing_snapshot(**scope, row_window=row_window)
        report_inventory = report_inventory and self._may_report_crm_inventory(biz_type)
        if row_window is not None and not report_inventory:
            snapshot = self._query_listing_snapshot(**scope)
            row_window = None

        cards = snapshot["items"]
        upstream_total = snapshot.pop("_upstream_total", None)
        upstream_has_rows = snapshot.pop("_upstream_has_rows", False)
        total = upstream_total if report_inventory and upstream_total is not None else len(cards)
        result = {
            **snapshot, "page": page, "page_size": page_size, "total": total,
        }
        if row_window is not None:
            has_more = page < MAX_LISTING_PAGES and upstream_has_rows and end < total
            result.update(items=cards, has_more=has_more, partial_results=not has_more and end < total)
        else:
            self._sort_cards(cards, sort)
            result.update(items=cards[offset:end], has_more=end < len(cards))
        if report_inventory and upstream_total is not None:
            result["total_scope"] = "crm_inventory"
        scan_sensitive_leaks(result)
        return result

    def _query_listing_snapshot(
        self,
        *,
        biz_type: str,
        bounds: dict[str, float] | None = None,
        circle: dict[str, float] | None = None,
        polygon: list[dict[str, float]] | None = None,
        subway_line_id: str | None = None,
        subway_station_id: str | None = None,
        max_subway_distance_m: int = 1500,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        filters: dict[str, Any] | None = None,
        row_window: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        now_dt = self._require_enabled_and_window()
        if biz_type not in ("rental", "sale"):
            raise LiveMapInvalidInputError(f"Unsupported biz_type: {biz_type}")

        manifest = self._publication()
        if not manifest.available:
            raise LiveMapBridgeError("房源发布清单暂不可用", status_code=503, code="PUBLICATION_UNAVAILABLE")
        if biz_type not in manifest.all_active_biz_types and not manifest.approved_count(biz_type, now=now_dt):
            return {"biz_type": biz_type, "source": "live_crm", "items": [], "partial_results": False, "community_ids_truncated": False}
        f = filters or {}
        req_bounds = self._parse_bounds(bounds)
        empty_flag, target_resblock_ids, keyword_fallback, truncated = self._resolve_spatial_targets(
            biz_type=biz_type,
            req_bounds=req_bounds,
            circle=circle,
            polygon=polygon,
            district_id=district_id,
            biz_circle=biz_circle,
            community_key=community_key,
            subway_line_id=subway_line_id,
            subway_station_id=subway_station_id,
            max_subway_distance_m=max_subway_distance_m,
        )
        if empty_flag:
            return {
                "biz_type": biz_type,
                "source": "live_crm",
                "partial_results": False,
                "community_ids_truncated": False,
                "items": [],
            }

        cache_key = self._listings_cache_key(
            biz_type=biz_type,
            district_id=district_id,
            biz_circle=biz_circle,
            community_key=community_key,
            target_resblock_ids=target_resblock_ids,
            keyword_fallback=keyword_fallback,
            filters=f,
            approvals=repr(manifest),
            row_window=row_window,
            bounds=req_bounds,
            circle=circle,
            polygon=polygon,
        )
        ttl = float(self._settings.live_map_listings_cache_seconds)
        cached = self._listings_cache.get(cache_key)
        if cached is not None:
            return self._published_snapshot(cached, biz_type, manifest, now_dt)

        def _load() -> dict[str, Any]:
            again = self._listings_cache.get(cache_key)
            if again is not None:
                return again
            if biz_type == "rental":
                result = self._fetch_and_filter_rental_listings(
                    now_dt=now_dt,
                    district_id=district_id,
                    biz_circle=biz_circle,
                    resblock_ids=target_resblock_ids,
                    keyword=keyword_fallback,
                    filters=f,
                    manifest=manifest,
                    circle=circle,
                    polygon=polygon,
                    truncated=truncated,
                    row_window=row_window,
                )
            else:
                result = self._fetch_and_filter_sale_listings(
                    now_dt=now_dt,
                    district_id=district_id,
                    biz_circle=biz_circle,
                    community_ids=target_resblock_ids,
                    filters=f,
                    manifest=manifest,
                    circle=circle,
                    polygon=polygon,
                    truncated=truncated,
                    row_window=row_window,
                )
            self._listings_cache.set(cache_key, result, ttl)
            return result

        result = self._singleflight.do(cache_key, _load)
        return self._published_snapshot(result, biz_type, self._publication(), self._now())

    def _published_snapshot(
        self, snapshot: dict[str, Any], biz_type: str, manifest: PublicationManifest, now: datetime
    ) -> dict[str, Any]:
        cards = snapshot["items"]
        store = self._rental_store if biz_type == "rental" else self._sale_store
        listing_ids = [card["_raw_listing_id"] for card in cards]
        inactive = store.inactive_listing_ids(listing_ids)
        visible = {}
        for card in cards:
            raw_id = card["_raw_listing_id"]
            if raw_id in inactive or not manifest.is_listing_approved(
                biz_type, raw_id, now=now, active=True,
            ):
                continue
            projection = {key: value for key, value in card.items() if not key.startswith("_")}
            visible[card["public_code"]] = self._approved_media(
                projection, manifest=manifest, biz_type=biz_type, raw_id=raw_id, now=now,
                active=True,
            )
        return {**snapshot, "items": list(visible.values())}

    def _resolve_spatial_targets(
        self,
        *,
        biz_type: str,
        req_bounds: MapBounds | None,
        circle: dict[str, float] | None,
        polygon: list[dict[str, float]] | None,
        district_id: str | None,
        biz_circle: str | None,
        community_key: str | None,
        subway_line_id: str | None,
        subway_station_id: str | None,
        max_subway_distance_m: int,
    ) -> tuple[bool, tuple[str, ...], str | None, bool]:
        """Return `(is_empty_intersection, resblock_ids, keyword_fallback, truncated)`."""
        if not any((community_key, subway_line_id, subway_station_id, circle, polygon, req_bounds, biz_circle)):
            return False, (), None, False
        all_comms = self._geo.list_communities()
        by_ckey = {str(c["community_key"]): c for c in all_comms}

        if community_key:
            ckey = community_key.strip()
            rid: str | None = None
            keyword: str | None = None
            comm_meta = by_ckey.get(ckey)
            if comm_meta and comm_meta.get("resblock_id"):
                rid = str(comm_meta["resblock_id"])
            elif ckey.startswith("id:"):
                rid = ckey[3:].strip()
            elif ckey.startswith("name:"):
                parts = ckey.split(":", 2)
                keyword = parts[-1].strip() or None
            else:
                rid = ckey

            if comm_meta:
                if district_id and comm_meta.get("district_id") and comm_meta["district_id"] != district_id:
                    return True, (), None, False
                if biz_circle and comm_meta.get("biz_circle") and comm_meta["biz_circle"] != biz_circle:
                    return True, (), None, False

            if subway_line_id or subway_station_id:
                sub_keys = self._geo.find_community_keys_near_subway(
                    line_id=subway_line_id,
                    station_id=subway_station_id,
                    max_distance_m=max_subway_distance_m,
                )
                sub_rids = {by_ckey[k]["resblock_id"] for k in sub_keys if k in by_ckey and by_ckey[k].get("resblock_id")}
                sub_rids.update(k[3:] for k in sub_keys if k.startswith("id:"))
                if ckey not in sub_keys and (not rid or rid not in sub_rids):
                    return True, (), None, False
            return False, ((rid,) if rid else ()), keyword, False

        active_sets: list[set[str]] = []

        if subway_line_id or subway_station_id:
            sub_keys = self._geo.find_community_keys_near_subway(
                line_id=subway_line_id,
                station_id=subway_station_id,
                max_distance_m=max_subway_distance_m,
            )
            sub_rids: set[str] = set()
            for k in sub_keys:
                meta = by_ckey.get(k)
                if meta:
                    if district_id and meta.get("district_id") and meta["district_id"] != district_id:
                        continue
                    if biz_circle and meta.get("biz_circle") and meta["biz_circle"] != biz_circle:
                        continue
                    if meta.get("resblock_id"):
                        sub_rids.add(str(meta["resblock_id"]))
                elif k.startswith("id:"):
                    sub_rids.add(k[3:])
            if not sub_rids:
                return True, (), None, False
            active_sets.append(sub_rids)

        if circle is not None or polygon is not None or req_bounds is not None:
            bubbles_resp = self._query_candidate_bubbles(
                biz_type=biz_type,
                bounds={
                    "min_lat": req_bounds.min_latitude,
                    "max_lat": req_bounds.max_latitude,
                    "min_lng": req_bounds.min_longitude,
                    "max_lng": req_bounds.max_longitude,
                } if req_bounds else None,
                zoom=16,
                circle=circle,
                polygon=polygon,
                district_id=district_id,
                biz_circle=biz_circle,
                subway_line_id=subway_line_id,
                subway_station_id=subway_station_id,
                max_subway_distance_m=max_subway_distance_m,
            )
            geom_rids = {str(b["id"]) for b in bubbles_resp.get("bubbles", []) if b.get("id")}
            if not geom_rids and all_comms:
                ring = [(float(p["lat"]), float(p["lng"])) for p in polygon] if polygon else None
                for c in all_comms:
                    rid = str(c.get("resblock_id") or "").strip()
                    clat, clng = c.get("lat"), c.get("lng")
                    if not rid or clat is None or clng is None:
                        continue
                    if district_id and c.get("district_id") and c["district_id"] != district_id:
                        continue
                    if circle is not None and haversine_meters(
                        float(circle["lat"]), float(circle["lng"]), float(clat), float(clng)
                    ) > float(circle["radius_m"]):
                        continue
                    if ring is not None and not point_in_polygon(float(clat), float(clng), ring):
                        continue
                    if req_bounds is not None and not _in_bounds(float(clat), float(clng), req_bounds):
                        continue
                    geom_rids.add(rid)
            if not geom_rids:
                return True, (), None, False
            active_sets.append(geom_rids)

        if biz_circle and not (circle or polygon or req_bounds or subway_line_id or subway_station_id):
            bc_rids = {
                str(c["resblock_id"])
                for c in all_comms
                if c.get("resblock_id")
                and c.get("biz_circle") == biz_circle
                and (not district_id or not c.get("district_id") or c["district_id"] == district_id)
            }
            if bc_rids:
                active_sets.append(bc_rids)

        if not active_sets:
            return False, (), None, False

        intersected = set(active_sets[0])
        for s in active_sets[1:]:
            intersected &= s
        if not intersected:
            return True, (), None, False

        ordered = sorted(intersected)
        truncated = len(ordered) > MAX_COMMUNITY_IDS
        return False, tuple(ordered[:MAX_COMMUNITY_IDS]), None, truncated

    @staticmethod
    def _upstream_listing_pages(row_window: tuple[int, int] | None, page_size: int) -> range:
        if row_window is None:
            return range(1, MAX_VISION_SEARCH_PAGES + 1)
        start, end = row_window
        return range(start // page_size + 1, (end - 1) // page_size + 2)

    @staticmethod
    def _listing_page_rows(
        rows: tuple[ListingRow, ...], row_window: tuple[int, int] | None, page: int, page_size: int,
    ) -> tuple[ListingRow, ...]:
        if row_window is None:
            return rows
        page_start = (page - 1) * page_size
        start, end = row_window
        return rows[max(start - page_start, 0):end - page_start]

    def _fetch_and_filter_rental_listings(
        self,
        *,
        now_dt: datetime,
        district_id: str | None,
        biz_circle: str | None,
        resblock_ids: tuple[str, ...],
        keyword: str | None,
        filters: Mapping[str, Any],
        manifest: PublicationManifest,
        circle: dict[str, float] | None,
        polygon: list[dict[str, float]] | None,
        truncated: bool,
        row_window: tuple[int, int] | None,
    ) -> dict[str, Any]:
        conds: list[tuple[str, str | int | float]] = []
        if district_id:
            conds.append(("districtId", district_id))
        rent_mode = filters.get("rent_mode")
        if rent_mode == "整租":
            conds.append(("rentType", "001"))
        elif rent_mode == "合租":
            conds.append(("rentType", "002"))
        if filters.get("is_trusteeship") is True:
            conds.append(("delType", "5"))
        elif filters.get("is_trusteeship") is False:
            conds.append(("delType", "2"))
        if filters.get("floor_band") and str(filters["floor_band"]) in _RENTAL_FLOOR_MAP:
            conds.append(("floor", _RENTAL_FLOOR_MAP[str(filters["floor_band"])]))
        if filters.get("fitment") and str(filters["fitment"]) in _RENTAL_FITMENT_MAP:
            conds.append(("fitment", _RENTAL_FITMENT_MAP[str(filters["fitment"])]))

        orient_codes = ()
        if filters.get("orientation"):
            code = _RENTAL_ORIENT_MAP.get(str(filters["orientation"]).strip())
            if code:
                orient_codes = (code,)

        rooms = tuple(
            sorted({min(int(r), 5) for r in (filters.get("bedrooms") or []) if int(r) >= 1})
        )
        pmin, pmax = filters.get("price_min"), filters.get("price_max")
        amin, amax = filters.get("area_min"), filters.get("area_max")

        collected: list[dict[str, Any]] = []
        has_more = False
        upstream_total = None
        upstream_has_rows = False
        for current_page in self._upstream_listing_pages(row_window, RENTAL_UPSTREAM_PAGE_SIZE):
            self._require_enabled_and_window()
            self._map_limiter.consume()
            crm_page = self._service.search_rental_listings(
                RentalListingFilters(
                    community_keyword=keyword,
                    resblock_ids=resblock_ids,
                    listing_id=None,
                    scope="all",
                    monthly_rent_yuan=(pmin, pmax) if (pmin is not None or pmax is not None) else None,
                    area_sqm=(amin, amax) if (amin is not None or amax is not None) else None,
                    rooms=rooms,
                    orientations=orient_codes,
                    page=current_page,
                    page_size=RENTAL_UPSTREAM_PAGE_SIZE,
                    condition_filters=tuple(conds),
                )
            )
            has_more = crm_page.has_more
            upstream_total = crm_page.total if upstream_total is None else upstream_total
            if not crm_page.items:
                break
            upstream_has_rows = True
            rows = self._listing_page_rows(
                crm_page.items, row_window, current_page, RENTAL_UPSTREAM_PAGE_SIZE,
            )
            items = [
                row for row in rows
                if manifest.is_listing_approved("rental", row.listing_id, now=now_dt, active=True)
            ]
            pairs = [("rent", row.listing_id) for row in items]
            vis_map, pvis_map, obs_map = _load_vision_for_pairs(self._vision_db_path, pairs)

            for row in items:
                vis = vis_map.get(("rent", row.listing_id))
                if _is_parking_listing(
                    community=row.community,
                    layout=row.layout,
                    stat_function=None,
                    property_purpose=None,
                    vis=vis,
                ):
                    continue
                card = self._project_rental_card(
                    row,
                    now_dt=now_dt,
                    fallback_district_id=district_id,
                    vis=vis,
                    pvis=pvis_map.get(("rent", row.listing_id)),
                    obs_map=obs_map,
                )
                if card is None:
                    continue
                if not self._card_matches_filters(
                    card,
                    biz_circle=biz_circle,
                    filters=filters,
                    circle=circle,
                    polygon=polygon,
                ):
                    continue
                card["_raw_listing_id"] = row.listing_id
                collected.append(card)
            if not has_more:
                break

        return {
            "biz_type": "rental",
            "source": "live_crm",
            "community_ids_truncated": truncated,
            "partial_results": bool(has_more) or truncated,
            "items": collected,
            "_upstream_total": upstream_total,
            "_upstream_has_rows": upstream_has_rows,
        }


    def _fetch_and_filter_sale_listings(
        self,
        *,
        now_dt: datetime,
        district_id: str | None,
        biz_circle: str | None,
        community_ids: tuple[str, ...],
        filters: Mapping[str, Any],
        manifest: PublicationManifest,
        circle: dict[str, float] | None,
        polygon: list[dict[str, float]] | None,
        truncated: bool,
        row_window: tuple[int, int] | None,
    ) -> dict[str, Any]:
        rooms = tuple(
            sorted({min(int(r), 5) for r in (filters.get("bedrooms") or []) if int(r) >= 1})
        )
        pmin, pmax = filters.get("price_min"), filters.get("price_max")
        amin, amax = filters.get("area_min"), filters.get("area_max")
        floors = (
            (_SALE_FLOOR_MAP[str(filters["floor_band"])],)
            if filters.get("floor_band") in _SALE_FLOOR_MAP
            else ()
        )
        orientations = (
            (_RENTAL_ORIENT_MAP[str(filters["orientation"]).strip()],)
            if filters.get("orientation") in _RENTAL_ORIENT_MAP
            else ()
        )
        collected: list[dict[str, Any]] = []
        has_more = False
        upstream_total = None
        upstream_has_rows = False
        for current_page in self._upstream_listing_pages(row_window, SALE_UPSTREAM_PAGE_SIZE):
            self._require_enabled_and_window()
            self._map_limiter.consume()
            crm_page = self._service.search_sale_listings(
                SaleListingFilters(
                    scope="all",
                    community_ids=community_ids,
                    district_id=district_id,
                    listing_id=None,
                    price_wan=(pmin, pmax) if (pmin is not None or pmax is not None) else None,
                    area_sqm=(amin, amax) if (amin is not None or amax is not None) else None,
                    rooms=rooms,
                    floors=floors,
                    orientations=orientations,
                    house_layouts=(),
                    tags=(),
                    select=(),
                    house_age=None,
                    visitable_times=None,
                    payment_mode=None,
                    building_type=None,
                    sort="default",
                    page=current_page,
                )
            )
            has_more = crm_page.has_more
            upstream_total = crm_page.total if upstream_total is None else upstream_total
            if not crm_page.items:
                break
            upstream_has_rows = True
            rows = self._listing_page_rows(
                crm_page.items, row_window, current_page, SALE_UPSTREAM_PAGE_SIZE,
            )
            items = [
                row for row in rows
                if manifest.is_listing_approved("sale", row.listing_id, now=now_dt, active=True)
            ]
            pairs = [("sale", row.listing_id) for row in items]
            vis_map, pvis_map, obs_map = _load_vision_for_pairs(self._vision_db_path, pairs)

            for row in items:
                vis = vis_map.get(("sale", row.listing_id))
                if _is_parking_listing(
                    community=row.community,
                    layout=row.layout,
                    stat_function=row.stat_function,
                    property_purpose=None,
                    vis=vis,
                ):
                    continue
                card = self._project_sale_card(
                    row,
                    now_dt=now_dt,
                    fallback_district_id=district_id,
                    vis=vis,
                    pvis=pvis_map.get(("sale", row.listing_id)),
                    obs_map=obs_map,
                )
                if card is None:
                    continue
                if not self._card_matches_filters(
                    card,
                    biz_circle=biz_circle,
                    filters=filters,
                    circle=circle,
                    polygon=polygon,
                ):
                    continue
                card["_raw_listing_id"] = row.listing_id
                collected.append(card)
            if not has_more:
                break

        return {
            "biz_type": "sale",
            "source": "live_crm",
            "community_ids_truncated": truncated,
            "partial_results": bool(has_more) or truncated,
            "items": collected,
            "_upstream_total": upstream_total,
            "_upstream_has_rows": upstream_has_rows,
        }


    def _project_rental_card(
        self,
        row: RentalListing,
        *,
        now_dt: datetime,
        fallback_district_id: str | None,
        vis: dict[str, Any] | None,
        pvis: dict[str, Any] | None,
        obs_map: Mapping[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        if any(bad in str(row.del_status_text or "") for bad in _NON_LISTING_DEL_STATES):
            return None
        price_num = _as_float(row.monthly_rent_yuan)
        if price_num is None or price_num <= 0:
            return None

        comm_meta = self._geo.get_community(
            resblock_id=row.resblock_id,
            name=row.community or row.resblock_name,
            district_id=fallback_district_id,
        )
        did, dname = _norm_district_id(
            (comm_meta.get("district_id") if comm_meta else None) or fallback_district_id,
            comm_meta.get("district_name") if comm_meta else None,
        )
        cname = sanitize_public_text(row.community or row.resblock_name) or "未知小区"
        ckey = (
            str(comm_meta["community_key"])
            if comm_meta
            else _make_community_key(row.resblock_id, cname, did)
        )
        biz_circle = sanitize_public_text(row.biz_circle or (comm_meta.get("biz_circle") if comm_meta else None))
        lat, lng = self._resolve_coords(row.resblock_id, comm_meta)

        subways = self._geo.get_community_subway_edges(ckey)
        nearest_sub = subways[0] if subways else None
        area_sqm = _as_float(row.area_sqm)
        unit_price = round(price_num / area_sqm, 2) if (area_sqm and area_sqm > 0) else None
        floor_band = normalize_floor_band(row.floor_desc)

        obs = None
        if vis and vis.get("source_url"):
            obs = obs_map.get(normalize_cdn_base_url(vis.get("source_url")) or "")
        vfields, highlights, notices = _extract_vision_features(
            vis, pvis, obs, floor_band=floor_band, property_purpose=None
        )

        is_fake = vfields.get("is_photo_not_plan") == 1
        cover_thumb = format_cdn_url(row.title_image_url, variant="thumb", del_type=row.del_type)
        fp_base = normalize_cdn_base_url(row.floor_plan_image_url)
        fp_url = (
            None
            if (is_fake or fp_base is None or _is_placeholder_floor_plan_url(fp_base))
            else format_cdn_url(fp_base, variant="large", del_type=row.del_type)
        )

        layout_text = sanitize_public_text(row.layout)
        pb_b, pb_h, pb_bath = _parse_layout_triplet(layout_text)
        bedrooms = row.bedroom_amount if row.bedroom_amount is not None else pb_b
        halls = row.hall_amount if row.hall_amount is not None else pb_h
        bathrooms = row.bathroom_amount if row.bathroom_amount is not None else pb_bath

        public_code = self._code_map.get_or_create("rental", row.listing_id, now=now_dt)
        card = {
            "public_code": public_code,
            "biz_type": "rental",
            "del_type": row.del_type,
            "rent_mode": sanitize_public_text(row.rent_mode_label),
            "is_trusteeship": row.del_type == DEL_TYPE_TRUSTEESHIP,
            "community_key": ckey,
            "community_name": cname,
            "district_id": did,
            "district_name": dname,
            "biz_circle": biz_circle,
            "lat": lat,
            "lng": lng,
            "nearest_subway_line": nearest_sub["line_name"] if nearest_sub else None,
            "nearest_subway_station": nearest_sub["station_name"] if nearest_sub else None,
            "nearest_subway_distance_m": nearest_sub["distance_m"] if nearest_sub else None,
            "price_num": price_num,
            "unit_price": unit_price,
            "area_sqm": area_sqm,
            "bedrooms": bedrooms,
            "halls": halls,
            "bathrooms": bathrooms,
            "layout_text": layout_text,
            "orientation": sanitize_public_text(row.orientation),
            "floor_band": floor_band,
            "total_floors": row.total_floors,
            "fitment": sanitize_public_text(row.fitment_status_desc),
            "has_elevator": None,
            "build_year": None,
            "listed_at": row.create_time.isoformat() if row.create_time else None,
            "cover_thumb_url": cover_thumb,
            "floor_plan_url": fp_url,
            "is_photo_not_plan": is_fake,
            "vision_highlights": highlights,
            "vision_notices": notices,
            "price_vs_community_pct": None,
            "_vision": vfields,
        }

        sanitized_list = sanitize_archive_payload({"list": as_archive_dict(row)})
        archive_row = ArchiveListingRow(
            listing_id=row.listing_id,
            district_id=did or fallback_district_id or "",
            price_band=None,
            del_type=row.del_type,
            community=cname,
            payload=sanitized_list if isinstance(sanitized_list, dict) else {},
            content_hash=_rental_content_hash(row),
        )
        self._live_row_cache.set(
            ("rental", row.listing_id),
            {
                "public_code": public_code,
                "price_num": price_num,
                "del_type": row.del_type,
                "district_id": did or fallback_district_id or "",
                "archive_row": archive_row,
                "listed_live_at": self._now(),
                "card": {k: v for k, v in card.items() if not k.startswith("_")},
            },
            LIVE_ROW_CACHE_TTL_SECONDS,
        )
        return card

    def _project_sale_card(
        self,
        row: SaleListing,
        *,
        now_dt: datetime,
        fallback_district_id: str | None,
        vis: dict[str, Any] | None,
        pvis: dict[str, Any] | None,
        obs_map: Mapping[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        total_yuan = _as_float(row.total_price_yuan)
        price_num = (
            round(total_yuan / 10000.0, 2)
            if total_yuan and total_yuan > 1000
            else _as_float(_parse_price_text(row.total_price_text) or 0)
        )
        if total_yuan and total_yuan > 1000:
            price_num = round(total_yuan / 10000.0, 2)
        elif row.total_price_text:
            m = re.search(r"(\d+(?:\.\d+)?)", row.total_price_text)
            price_num = float(m.group(1)) if m else None
        if price_num is None or price_num <= 0:
            return None

        comm_meta = self._geo.get_community(
            resblock_id=row.community_id,
            name=row.community,
            district_id=fallback_district_id,
        )
        did, dname = _norm_district_id(
            (comm_meta.get("district_id") if comm_meta else None) or fallback_district_id,
            comm_meta.get("district_name") if comm_meta else None,
        )
        cname = sanitize_public_text(row.community) or "未知小区"
        ckey = (
            str(comm_meta["community_key"])
            if comm_meta
            else _make_community_key(row.community_id, cname, did)
        )
        biz_circle = sanitize_public_text(row.biz_circle or (comm_meta.get("biz_circle") if comm_meta else None))
        lat, lng = self._resolve_coords(row.community_id, comm_meta)

        subways = self._geo.get_community_subway_edges(ckey)
        nearest_sub = subways[0] if subways else None
        area_sqm = _as_float(row.area_sqm)
        unit_price = _as_float(row.unit_price_yuan_per_sqm)
        if unit_price is None and area_sqm and area_sqm > 0:
            unit_price = round(price_num * 10000.0 / area_sqm, 2)
        floor_band = normalize_floor_band(row.floor_desc or row.floor_type)

        obs = None
        if vis and vis.get("source_url"):
            obs = obs_map.get(normalize_cdn_base_url(vis.get("source_url")) or "")
        vfields, highlights, notices = _extract_vision_features(
            vis, pvis, obs, floor_band=floor_band, property_purpose=row.stat_function
        )

        is_fake = vfields.get("is_photo_not_plan") == 1
        cover_thumb = format_cdn_url(row.surface_image_url, variant="thumb", del_type=1)
        fp_base = normalize_cdn_base_url(row.floor_plan_image_url)
        fp_url = (
            None
            if (is_fake or fp_base is None or _is_placeholder_floor_plan_url(fp_base))
            else format_cdn_url(fp_base, variant="large", del_type=1)
        )

        pb_b, pb_h, pb_bath = _parse_layout_triplet(row.layout)
        layout_text = (
            f"{pb_b}室{pb_h or 0}厅{pb_bath or 0}卫"
            if pb_b is not None
            else sanitize_public_text(row.layout)
        )
        total_floors = None
        if isinstance(row.floor_desc, str) and "/" in row.floor_desc:
            total_floors = _as_int(row.floor_desc.split("/")[-1])

        public_code = self._code_map.get_or_create("sale", row.listing_id, now=now_dt)
        card = {
            "public_code": public_code,
            "biz_type": "sale",
            "del_type": row.del_type or 1,
            "rent_mode": None,
            "is_trusteeship": False,
            "community_key": ckey,
            "community_name": cname,
            "district_id": did,
            "district_name": dname,
            "biz_circle": biz_circle,
            "lat": lat,
            "lng": lng,
            "nearest_subway_line": nearest_sub["line_name"] if nearest_sub else row.subway_line,
            "nearest_subway_station": nearest_sub["station_name"] if nearest_sub else row.subway_station,
            "nearest_subway_distance_m": nearest_sub["distance_m"] if nearest_sub else None,
            "price_num": price_num,
            "unit_price": unit_price,
            "area_sqm": area_sqm,
            "bedrooms": pb_b,
            "halls": pb_h,
            "bathrooms": pb_bath,
            "layout_text": layout_text,
            "orientation": sanitize_public_text(row.orientation),
            "floor_band": floor_band,
            "total_floors": total_floors,
            "fitment": None,
            "has_elevator": None,
            "build_year": None,
            "listed_at": row.create_time.isoformat() if row.create_time else None,
            "cover_thumb_url": cover_thumb,
            "floor_plan_url": fp_url,
            "is_photo_not_plan": is_fake,
            "vision_highlights": highlights,
            "vision_notices": notices,
            "price_vs_community_pct": None,
            "_vision": vfields,
        }

        sanitized_list = sanitize_sale_archive_payload({"list": as_archive_dict(row)})
        archive_row = SaleArchiveListingRow(
            listing_id=row.listing_id,
            district_id=did or fallback_district_id or "",
            price_band=None,
            del_type=row.del_type or 1,
            community=cname,
            payload=sanitized_list if isinstance(sanitized_list, dict) else {},
            content_hash=_sale_content_hash(row),
        )
        self._live_row_cache.set(
            ("sale", row.listing_id),
            {
                "public_code": public_code,
                "price_num": price_num,
                "del_type": row.del_type or 1,
                "district_id": did or fallback_district_id or "",
                "archive_row": archive_row,
                "listed_live_at": self._now(),
                "card": {k: v for k, v in card.items() if not k.startswith("_")},
            },
            LIVE_ROW_CACHE_TTL_SECONDS,
        )
        return card

    def _card_matches_filters(
        self,
        card: dict[str, Any],
        *,
        biz_circle: str | None,
        filters: Mapping[str, Any],
        circle: dict[str, float] | None,
        polygon: list[dict[str, float]] | None,
    ) -> bool:
        v = card.pop("_vision", {})
        if biz_circle and card.get("biz_circle") and card["biz_circle"] != biz_circle:
            return False
        if circle is not None and card.get("lat") is not None and card.get("lng") is not None:
            if haversine_meters(
                float(circle["lat"]), float(circle["lng"]),
                float(card["lat"]), float(card["lng"]),
            ) > float(circle["radius_m"]):
                return False
        if polygon and card.get("lat") is not None and card.get("lng") is not None:
            ring = [(float(p["lat"]), float(p["lng"])) for p in polygon]
            if not point_in_polygon(float(card["lat"]), float(card["lng"]), ring):
                return False

        bedrooms = filters.get("bedrooms")
        if bedrooms:
            b = card.get("bedrooms")
            if b is None:
                return False
            wanted = [int(x) for x in bedrooms]
            if not any((b >= 4 if w >= 4 else b == w) for w in wanted):
                return False
        if filters.get("orientation") and filters["orientation"] not in str(card.get("orientation") or ""):
            return False
        if filters.get("floor_band") and card.get("floor_band") != filters["floor_band"]:
            return False
        if filters.get("fitment") and card.get("fitment") != filters["fitment"]:
            return False
        ex_floors = filters.get("exclude_floor_bands")
        if ex_floors and card.get("floor_band") in set(ex_floors):
            return False
        if filters.get("exclude_fake_plan") and card.get("is_photo_not_plan"):
            return False
        if filters.get("decoration_level") and v.get("decoration_level") != filters["decoration_level"]:
            return False
        if filters.get("lighting") and v.get("lighting") != filters["lighting"]:
            return False
        if filters.get("toilet_type"):
            want_t = str(filters["toilet_type"]).lower()
            got_t = str(v.get("toilet_type") or "").lower()
            if want_t in ("sitting", "squat"):
                if got_t not in (want_t, "both"):
                    return False
            elif got_t != want_t:
                return False
        for col in _VISION_BOOL_COLS:
            val = filters.get(col)
            if val is True and v.get(col) != 1:
                return False
            if val is False and v.get(col) != 0:
                return False
        return True

    def _sort_cards(self, cards: list[dict[str, Any]], sort: str) -> None:
        if sort != "value_asc":
            cards.sort(key=lambda card: card["public_code"])
        if sort == "price_asc":
            cards.sort(key=lambda c: (float(c["price_num"]), -(float(c.get("area_sqm") or 0))))
        elif sort == "price_desc":
            cards.sort(key=lambda c: (-float(c["price_num"]), -(float(c.get("area_sqm") or 0))))
        elif sort == "area_desc":
            cards.sort(key=lambda c: (-(float(c.get("area_sqm") or 0)), float(c["price_num"])))
        elif sort == "latest":
            cards.sort(key=lambda c: (str(c.get("listed_at") or ""), -float(c["price_num"])), reverse=True)

    # -- read-through detail & lazy archiving -------------------------------

    def get_listing_detail(self, public_code: str) -> dict[str, Any] | None:
        code = str(public_code or "").strip().upper()
        if not PUBLIC_CODE_RE.match(code):
            return None
        resolved = self._code_map.resolve(code)
        if resolved is None:
            return None
        public_code = code
        biz_type, raw_id = resolved
        now_dt = self._now()
        if not self._settings.live_map_enabled:
            raise LiveMapDisabledError()
        if not self._may_publish_detail(biz_type, raw_id, now_dt):
            if not self._singleflight.do(
                f"listing-status:{biz_type}:{raw_id}",
                lambda: self._refresh_public_listing(biz_type, raw_id),
            ):
                return None

        stored = (
            self._rental_store.get_listing(raw_id)
            if biz_type == "rental"
            else self._sale_store.get_listing(raw_id)
        )
        if stored is not None and not stored.is_active:
            return None
        live_entry = self._live_row_cache.get((biz_type, raw_id))

        if self._is_fresh_archive_hit(biz_type, stored, live_entry, now_dt):
            detail = self._assemble_detail_from_stored(
                public_code=public_code,
                biz_type=biz_type,
                stored=stored,  # type: ignore[arg-type]
                detail_source="archive_hit",
            )
            return self._checked_detail(detail, biz_type, raw_id)

        within = self._settings.live_map_enabled and is_within_live_window(
            now_dt,
            self._settings.live_map_window_start,
            self._settings.live_map_window_end,
        )
        if not within:
            if (
                stored is not None
                and stored.detail_status == DETAIL_STATUS_COMPLETE
                and isinstance(stored.payload.get("detail"), dict)
            ):
                detail = self._assemble_detail_from_stored(
                    public_code=public_code,
                    biz_type=biz_type,
                    stored=stored,
                    detail_source="archive_stale_outside_window",
                )
                return self._checked_detail(detail, biz_type, raw_id)
            raise LiveMapWindowClosedError(
                f"CRM 实时详情仅在 {self._settings.live_map_window_start}"
                f"-{self._settings.live_map_window_end}（北京时间）开放"
            )

        def _fetch_and_archive() -> dict[str, Any] | None:
            cur_dt = self._require_enabled_and_window()
            if not self._may_publish_detail(biz_type, raw_id, cur_dt):
                return None
            latest = (
                self._rental_store.get_listing(raw_id)
                if biz_type == "rental"
                else self._sale_store.get_listing(raw_id)
            )
            if latest is not None and not latest.is_active:
                return None
            latest_live = self._live_row_cache.get((biz_type, raw_id))
            if self._is_fresh_archive_hit(biz_type, latest, latest_live, cur_dt):
                detail = self._assemble_detail_from_stored(
                    public_code=public_code,
                    biz_type=biz_type,
                    stored=latest,  # type: ignore[arg-type]
                    detail_source="archive_hit",
                )
                return self._checked_detail(detail, biz_type, raw_id)

            self._detail_limiter.consume()
            if biz_type == "rental":
                self._archive_live_rental_detail(
                    raw_id=raw_id,
                    stored=latest if isinstance(latest, StoredListing) else None,
                    live_entry=latest_live,
                    now_dt=cur_dt,
                )
                refreshed = self._rental_store.get_listing(raw_id)
            else:
                self._archive_live_sale_detail(
                    raw_id=raw_id,
                    stored=latest if isinstance(latest, SaleStoredListing) else None,
                    live_entry=latest_live,
                    now_dt=cur_dt,
                )
                refreshed = self._sale_store.get_listing(raw_id)

            if refreshed is None or not refreshed.is_active:
                return None
            if not self._may_publish_detail(biz_type, raw_id, self._now()):
                return None

            detail = self._assemble_detail_from_stored(
                public_code=public_code,
                biz_type=biz_type,
                stored=refreshed,
                detail_source="live_archived",
            )
            return self._checked_detail(detail, biz_type, raw_id)

        return self._singleflight.do(f"detail:{biz_type}:{raw_id}", _fetch_and_archive)

    def _checked_detail(
        self, detail: dict[str, Any], biz_type: str, raw_id: str
    ) -> dict[str, Any] | None:
        now = self._now()
        manifest = self._publication()
        active = biz_type in manifest.all_active_biz_types and self._currently_listed(biz_type, raw_id, now)
        if not manifest.is_listing_approved(biz_type, raw_id, now=now, active=active):
            return None
        result = self._approved_media(detail, manifest=manifest, biz_type=biz_type, raw_id=raw_id, now=now, active=active)
        scan_sensitive_leaks(result, raw_ids={raw_id})
        return result

    def _is_fresh_archive_hit(
        self,
        biz_type: str,
        stored: StoredListing | SaleStoredListing | None,
        live_entry: Mapping[str, Any] | None,
        now_dt: datetime,
    ) -> bool:
        if stored is None or stored.detail_status != DETAIL_STATUS_COMPLETE:
            return False
        if not isinstance(stored.payload.get("detail"), dict) or stored.detail_captured_at is None:
            return False
        ttl_days = (
            self._settings.rental_archive_detail_ttl_days
            if biz_type == "rental"
            else self._settings.sale_archive_detail_ttl_days
        )
        if ttl_days > 0 and (now_dt - stored.detail_captured_at) >= timedelta(days=ttl_days):
            return False
        if live_entry is not None and live_entry.get("price_num") is not None:
            live_price = float(live_entry["price_num"])
            lst = stored.payload.get("list") if isinstance(stored.payload.get("list"), dict) else {}
            head = stored.payload["detail"].get("head") if isinstance(stored.payload["detail"].get("head"), dict) else {}
            if biz_type == "rental":
                stored_price = _as_float(
                    lst.get("monthly_rent_yuan")
                    or head.get("monthly_rent_yuan")
                    or head.get("guide_price_yuan")
                )
            else:
                yuan = _as_float(lst.get("total_price_yuan") or head.get("latest_price_yuan"))
                stored_price = round(yuan / 10000.0, 2) if (yuan and yuan > 1000) else _as_float(head.get("display_price"))
            if stored_price is not None and abs(live_price - stored_price) > 0.01:
                return False
        return True

    def _archive_live_rental_detail(
        self,
        *,
        raw_id: str,
        stored: StoredListing | None,
        live_entry: Mapping[str, Any] | None,
        now_dt: datetime,
    ) -> None:
        del_type = (
            (live_entry.get("del_type") if live_entry else None)
            or (stored.del_type if stored else None)
        )
        local_date = now_dt.astimezone(SHANGHAI).date().isoformat()
        req_count = 0

        if del_type == DEL_TYPE_TRUSTEESHIP:
            cell_code = self._service.get_rental_listing_redirect_url(raw_id)
            req_count += 1
            if cell_code:
                t_detail = self._service.get_trusteeship_detail(cell_code)
                req_count += 1
                raw_detail = {"kind": "trusteeship", "cell_code": cell_code, "head": as_archive_dict(t_detail)}
                community_fallback = t_detail.resblock_name
                resblock_id = getattr(t_detail, "resblock_id", None)
                did_guess, _ = _norm_district_id(None, t_detail.district_name)
                district_id_fallback = did_guess or ""
                baseline_payload = {"kind": "trusteeship", "head": as_archive_dict(t_detail)}
            else:
                raw_detail = {"kind": "trusteeship", "cell_code": None}
                community_fallback = None
                resblock_id = None
                district_id_fallback = ""
                baseline_payload = {}
        else:
            del_type = del_type or DEL_TYPE_PLAIN
            head = self._service.get_rental_listing_detail(raw_id)
            req_count += 1
            prospect = self._service.get_rental_listing_prospect(raw_id)
            req_count += 1
            info = self._service.get_rental_listing_house_info(raw_id, include_follows=False)
            req_count += 1
            raw_detail = {
                "kind": "plain",
                "head": as_archive_dict(head),
                "prospect": as_archive_dict(prospect),
                "house_info": as_archive_dict(info),
            }
            community_fallback = head.resblock_name
            resblock_id = head.resblock_id
            did_guess, _ = _norm_district_id(None, info.property_info.district if info.property_info else None)
            district_id_fallback = did_guess or ""
            baseline_payload = {"list": as_archive_dict(head)}

        sanitized_detail = sanitize_archive_payload(raw_detail)
        if not isinstance(sanitized_detail, dict):
            sanitized_detail = {}

        if live_entry is not None and isinstance(live_entry.get("archive_row"), ArchiveListingRow):
            archive_row = live_entry["archive_row"]
        elif stored is not None:
            archive_row = ArchiveListingRow(
                listing_id=raw_id,
                district_id=stored.district_id or district_id_fallback,
                price_band=stored.price_band,
                del_type=del_type,
                community=stored.community or community_fallback,
                payload=stored.payload,
                content_hash=stored.content_hash,
            )
        else:
            sanitized_base = sanitize_archive_payload(baseline_payload)
            if not isinstance(sanitized_base, dict):
                sanitized_base = {}
            comm_meta = self._geo.get_community(resblock_id=resblock_id, name=community_fallback)
            did_resolved = (comm_meta.get("district_id") if comm_meta else None) or district_id_fallback
            archive_row = ArchiveListingRow(
                listing_id=raw_id,
                district_id=str(did_resolved or ""),
                price_band=None,
                del_type=del_type,
                community=community_fallback,
                payload=sanitized_base,
                content_hash=hashlib.sha256(f"on_demand:rental:{raw_id}".encode("utf-8")).hexdigest(),
            )

        if not isinstance(sanitized_detail.get("head"), dict) or not sanitized_detail["head"]:
            raise LiveMapBridgeError("房源详情暂不可用", status_code=503, code="CRM_UPSTREAM_UNAVAILABLE")
        if not self._may_publish_detail("rental", raw_id, self._now()):
            return
        self._rental_store.persist_on_demand_detail(
            archive_row,
            detail_status=DETAIL_STATUS_COMPLETE,
            detail=sanitized_detail,
            now=now_dt,
            local_date=local_date,
            requests=req_count,
            details=1,
            log_note=f"del_type={del_type}",
        )

    def _archive_live_sale_detail(
        self,
        *,
        raw_id: str,
        stored: SaleStoredListing | None,
        live_entry: Mapping[str, Any] | None,
        now_dt: datetime,
    ) -> None:
        local_date = now_dt.astimezone(SHANGHAI).date().isoformat()
        head = self._service.get_sale_listing_detail_head(raw_id)
        maintain = self._service.get_sale_listing_maintain_info(raw_id)
        try:
            owner = self._service.get_sale_listing_owner_recommend(raw_id)
        except UpstreamInvalidInputError:
            owner = empty_sale_owner_recommend()
        req_count = 4  # detail_head=2 + maintain=1 + owner_recommend=1

        sanitized_detail = sanitize_sale_archive_payload(
            {
                "head": as_archive_dict(head),
                "maintain": as_archive_dict(maintain),
                "owner_recommend": as_archive_dict(owner),
            }
        )
        if not isinstance(sanitized_detail, dict):
            sanitized_detail = {}

        if live_entry is not None and isinstance(live_entry.get("archive_row"), SaleArchiveListingRow):
            archive_row = live_entry["archive_row"]
        elif stored is not None:
            archive_row = SaleArchiveListingRow(
                listing_id=raw_id,
                district_id=stored.district_id or "",
                price_band=stored.price_band,
                del_type=stored.del_type or 1,
                community=stored.community or head.display_name,
                payload=stored.payload,
                content_hash=stored.content_hash,
            )
        else:
            did_guess, _ = _norm_district_id(None, head.district_name)
            comm_meta = self._geo.get_community(resblock_id=head.resblock_id, name=head.display_name)
            did_resolved = (comm_meta.get("district_id") if comm_meta else None) or did_guess or ""
            sanitized_base = sanitize_sale_archive_payload({"list": as_archive_dict(head)})
            if not isinstance(sanitized_base, dict):
                sanitized_base = {}
            archive_row = SaleArchiveListingRow(
                listing_id=raw_id,
                district_id=str(did_resolved),
                price_band=None,
                del_type=1,
                community=head.display_name,
                payload=sanitized_base,
                content_hash=hashlib.sha256(f"on_demand:sale:{raw_id}".encode("utf-8")).hexdigest(),
            )

        if not isinstance(sanitized_detail.get("head"), dict) or not sanitized_detail["head"]:
            raise LiveMapBridgeError("房源详情暂不可用", status_code=503, code="CRM_UPSTREAM_UNAVAILABLE")
        if not self._may_publish_detail("sale", raw_id, self._now()):
            return
        self._sale_store.persist_on_demand_detail(
            archive_row,
            detail_status=DETAIL_STATUS_COMPLETE,
            detail=sanitized_detail,
            now=now_dt,
            local_date=local_date,
            requests=req_count,
            details=1,
            log_note="sale",
        )

    def _assemble_detail_from_stored(
        self,
        *,
        public_code: str,
        biz_type: str,
        stored: StoredListing | SaleStoredListing,
        detail_source: str,
    ) -> dict[str, Any]:
        payload = stored.payload if isinstance(stored.payload, dict) else {}
        lst = payload.get("list") if isinstance(payload.get("list"), dict) else payload
        det = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}
        head = det.get("head") if isinstance(det.get("head"), dict) else {}

        vis_biz = "rent" if biz_type == "rental" else "sale"
        vis_map, pvis_map, obs_map = _load_vision_for_pairs(
            self._vision_db_path, [(vis_biz, stored.listing_id)]
        )
        vis = vis_map.get((vis_biz, stored.listing_id))
        pvis = pvis_map.get((vis_biz, stored.listing_id))
        obs = obs_map.get(normalize_cdn_base_url(vis.get("source_url")) or "") if vis and vis.get("source_url") else None

        if biz_type == "rental":
            house_info = det.get("house_info") if isinstance(det.get("house_info"), dict) else {}
            prop = house_info.get("property_info") if isinstance(house_info.get("property_info"), dict) else {}
            prospect = det.get("prospect") if isinstance(det.get("prospect"), dict) else {}
            del_type = _as_int(stored.del_type or lst.get("del_type"))
            is_trust = del_type == DEL_TYPE_TRUSTEESHIP
            price_num = _as_float(lst.get("monthly_rent_yuan") or head.get("monthly_rent_yuan") or head.get("guide_price_yuan")) or 0.0
            area_sqm = _as_float(lst.get("area_sqm") or head.get("area_sqm") or head.get("area_number"))
            resblock_id = lst.get("resblock_id") or head.get("resblock_id")
            cname = sanitize_public_text(stored.community or lst.get("community") or lst.get("resblock_name") or head.get("resblock_name")) or "未知小区"
            did, dname = _norm_district_id(stored.district_id, prop.get("district") or head.get("district_name"))
            biz_circle = sanitize_public_text(lst.get("biz_circle") or prop.get("biz_circle") or head.get("biz_circle"))
            layout_text = sanitize_public_text(lst.get("layout") or head.get("layout") or head.get("house_type_desc"))
            pb_b, pb_h, pb_bath = _parse_layout_triplet(layout_text)
            bedrooms = _as_int(lst.get("bedroom_amount") or head.get("bedroom_amount"))
            bedrooms = bedrooms if bedrooms is not None else pb_b
            halls = _as_int(lst.get("hall_amount") or head.get("hall_amount"))
            halls = halls if halls is not None else pb_h
            bathrooms = _as_int(lst.get("bathroom_amount") or head.get("bathroom_amount"))
            bathrooms = bathrooms if bathrooms is not None else pb_bath
            floor_band = normalize_floor_band(lst.get("floor_desc") or head.get("floor_desc") or head.get("floor_type"))
            total_floors = _as_int(lst.get("total_floors") or head.get("total_floors") or head.get("total_floor"))
            orientation = sanitize_public_text(lst.get("orientation") or head.get("orientation"))
            fitment = sanitize_public_text(lst.get("fitment_status_desc") or head.get("fitment_status_desc"))
            rent_mode = sanitize_public_text(lst.get("rent_mode_label") or head.get("rent_mode_label"))
            if not rent_mode and is_trust:
                tags = head.get("tags") or []
                if "合租" in tags:
                    rent_mode = "合租"
                elif "整租" in tags:
                    rent_mode = "整租"
            elev_str = prop.get("elevator") if prop else None
            has_elevator = True if elev_str == "有" else (False if elev_str == "无" else None)
            build_year = _as_int(prop.get("building_year")) if prop else None
            listed_at = sanitize_public_text(lst.get("create_time") or stored.first_seen_at)
            prop_purpose = prop.get("property_purpose") if prop else None

            raw_photos: list[tuple[str | None, str | None]] = []
            raw_cover = lst.get("title_image_url") or head.get("title_image_url")
            if del_type == DEL_TYPE_TRUSTEESHIP:
                for ph in head.get("prospects") or []:
                    if isinstance(ph, dict):
                        if ph.get("primary_flag") and not raw_cover:
                            raw_cover = ph.get("url")
                        raw_photos.append((ph.get("url"), ph.get("name")))
            else:
                for ph in prospect.get("photos") or []:
                    if isinstance(ph, dict):
                        raw_photos.append((ph.get("url"), ph.get("room_name")))
            raw_fp = (
                prospect.get("floor_plan_url")
                or (head.get("house_type_images") or [None])[0]
                or lst.get("floor_plan_image_url")
            )
            profile_src = prop
        else:
            del_type = _as_int(stored.del_type or lst.get("del_type") or 1)
            is_trust = False
            rent_mode = None
            yuan = _as_float(lst.get("total_price_yuan") or head.get("latest_price_yuan"))
            price_num = round(yuan / 10000.0, 2) if (yuan and yuan > 1000) else (_as_float(head.get("display_price")) or 0.0)
            area_sqm = _as_float(lst.get("area_sqm") or head.get("area_sqm"))
            resblock_id = lst.get("community_id") or head.get("resblock_id")
            cname = sanitize_public_text(stored.community or lst.get("community") or head.get("display_name")) or "未知小区"
            did, dname = _norm_district_id(stored.district_id, head.get("district_name"))
            biz_circle = sanitize_public_text(lst.get("biz_circle") or head.get("biz_circle"))
            layout_text = sanitize_public_text(lst.get("layout"))
            pb_b, pb_h, pb_bath = _parse_layout_triplet(layout_text)
            bedrooms = _as_int(head.get("bedroom_amount")) if head.get("bedroom_amount") is not None else pb_b
            halls = _as_int(head.get("parlor_amount")) if head.get("parlor_amount") is not None else pb_h
            bathrooms = _as_int(head.get("toilet_amount")) if head.get("toilet_amount") is not None else pb_bath
            if not layout_text and bedrooms is not None:
                layout_text = f"{bedrooms}室{halls or 0}厅{bathrooms or 0}卫"
            raw_floor = lst.get("floor_desc") or lst.get("floor_type") or head.get("display_floor")
            floor_band = normalize_floor_band(raw_floor)
            total_floors = _as_int(raw_floor.split("/")[-1]) if isinstance(raw_floor, str) and "/" in raw_floor else None
            orientation = sanitize_public_text(lst.get("orientation") or head.get("orientation"))
            fitment = None
            has_elevator = True if head.get("has_lift") == "有" else (False if head.get("has_lift") == "无" else None)
            build_year = _as_int(head.get("build_year"))
            listed_at = sanitize_public_text(lst.get("create_time") or stored.first_seen_at)
            prop_purpose = lst.get("stat_function") or head.get("house_usage")

            raw_cover = lst.get("surface_image_url")
            raw_photos = []
            owner_rec = det.get("owner_recommend") if isinstance(det.get("owner_recommend"), dict) else {}
            for pu in owner_rec.get("picture_urls") or []:
                raw_photos.append((pu, "实勘"))
            raw_fp = lst.get("floor_plan_image_url")
            profile_src = head

        unit_price = (
            _as_float(lst.get("unit_price_yuan_per_sqm") or head.get("unit_price_text"))
            if biz_type == "sale"
            else (round(price_num / area_sqm, 2) if (area_sqm and area_sqm > 0) else None)
        )
        if biz_type == "sale" and unit_price is None and area_sqm and area_sqm > 0:
            unit_price = round(price_num * 10000.0 / area_sqm, 2)

        comm_meta = self._geo.get_community(resblock_id=str(resblock_id) if resblock_id else None, name=cname, district_id=did)
        ckey = str(comm_meta["community_key"]) if comm_meta else _make_community_key(str(resblock_id) if resblock_id else None, cname, did)
        if not did and comm_meta:
            did, dname = _norm_district_id(comm_meta.get("district_id"), comm_meta.get("district_name"))
        if not biz_circle and comm_meta:
            biz_circle = sanitize_public_text(comm_meta.get("biz_circle"))
        lat, lng = self._resolve_coords(str(resblock_id) if resblock_id else None, comm_meta)

        vfields, highlights, notices = _extract_vision_features(
            vis, pvis, obs, floor_band=floor_band, property_purpose=prop_purpose
        )
        is_fake = vfields.get("is_photo_not_plan") == 1

        photo_groups: list[dict[str, str]] = []
        seen_bases: set[str] = set()
        for pu, glabel in raw_photos:
            base = normalize_cdn_base_url(pu)
            if base is None or _is_placeholder_floor_plan_url(base) or base in seen_bases:
                continue
            thumb = format_cdn_url(base, variant="thumb", del_type=del_type)
            large = format_cdn_url(base, variant="large", del_type=del_type)
            if thumb and large:
                seen_bases.add(base)
                photo_groups.append({"group": _sanitize_room_label(glabel), "thumb_url": thumb, "large_url": large})

        if not raw_cover and photo_groups:
            raw_cover = photo_groups[0]["large_url"]
        cover_thumb = format_cdn_url(raw_cover, variant="thumb", del_type=del_type)
        cover_large = format_cdn_url(raw_cover, variant="large", del_type=del_type) if cover_thumb else None
        if not photo_groups and cover_thumb and cover_large:
            photo_groups.append({"group": "封面", "thumb_url": cover_thumb, "large_url": cover_large})

        fp_base = normalize_cdn_base_url(raw_fp) if isinstance(raw_fp, str) else None
        floor_plan_url = (
            None
            if (is_fake or fp_base is None or _is_placeholder_floor_plan_url(fp_base))
            else format_cdn_url(fp_base, variant="large", del_type=del_type)
        )

        gm_profile = self._geo.get_community_profile(ckey)
        profile_payload = gm_profile or self._build_fallback_profile(biz_type, profile_src)
        subways = self._geo.get_community_subway_edges(ckey)

        return {
            "public_code": public_code,
            "biz_type": biz_type,
            "del_type": del_type,
            "rent_mode": rent_mode,
            "is_trusteeship": is_trust,
            "community_key": ckey,
            "community_name": cname,
            "district_id": did,
            "district_name": dname,
            "biz_circle": biz_circle,
            "lat": lat,
            "lng": lng,
            "price_num": price_num,
            "unit_price": unit_price,
            "area_sqm": area_sqm,
            "bedrooms": bedrooms,
            "halls": halls,
            "bathrooms": bathrooms,
            "layout_text": layout_text,
            "orientation": orientation,
            "floor_band": floor_band,
            "total_floors": total_floors,
            "fitment": fitment,
            "has_elevator": has_elevator,
            "build_year": build_year,
            "listed_at": listed_at,
            "cover_thumb_url": cover_thumb,
            "cover_large_url": cover_large,
            "floor_plan_url": floor_plan_url,
            "photo_groups": photo_groups,
            "vision": {
                **vfields,
                "highlights": highlights,
                "notices": notices,
            },
            "community_profile": profile_payload,
            "nearest_subways": subways,
            "price_benchmark": {
                "sample_count": 1,
                "p25": price_num,
                "p50": price_num,
                "p75": price_num,
                "price_vs_community_pct": None,
            },
            "comparable_listings": [],
            "detail_source": detail_source,
            "detail_captured_at": stored.detail_captured_at.isoformat() if stored.detail_captured_at else None,
        }

    def _build_fallback_profile(self, biz_type: str, src: Mapping[str, Any]) -> dict[str, Any] | None:
        if not src:
            return None
        if biz_type == "rental":
            prof = {
                "build_year": _as_int(src.get("building_year")),
                "build_type": sanitize_public_text(src.get("building_type")),
                "build_struct": sanitize_public_text(src.get("building_structure")),
                "tenement_fee": sanitize_public_text(src.get("tenement_fee")),
                "green_rate": _as_float(src.get("green_rate")),
                "cubage_rate": _as_float(src.get("cubage_rate")),
                "car_ratio": sanitize_public_text(src.get("parking_ratio")),
                "has_lift": sanitize_public_text(src.get("elevator")),
                "lift_house_ratio": sanitize_public_text(src.get("ti_hu_ratio")),
                "water_type": sanitize_public_text(src.get("water_type")),
                "electric_type": sanitize_public_text(src.get("electric_type")),
                "gas": sanitize_public_text(src.get("gas")),
            }
        else:
            prof = {
                "build_year": _as_int(src.get("build_year")),
                "build_type": sanitize_public_text(src.get("build_type")),
                "build_struct": sanitize_public_text(src.get("build_struct")),
                "tenement_fee": sanitize_public_text(src.get("tenement_fee")),
                "car_ratio": sanitize_public_text(src.get("car_ratio")),
                "has_lift": sanitize_public_text(src.get("has_lift")),
                "lift_house_ratio": sanitize_public_text(src.get("lift_house_ratio")),
                "water_type": sanitize_public_text(src.get("water_type")),
                "electric_type": sanitize_public_text(src.get("electric_type")),
                "gas": sanitize_public_text(src.get("has_gas")),
                "school_info": sanitize_public_text(src.get("school_info")),
            }
        return prof if any(v is not None for v in prof.values()) else None

    # -- batch projection & suggest -----------------------------------------

    def get_listings_by_codes(self, public_codes: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Project currently approved cards without requesting CRM."""
        manifest, now = self._publication(), self._now()
        if not self._settings.live_map_enabled or not manifest.available:
            return {}
        out: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        for raw_code in public_codes:
            code = str(raw_code or "").strip().upper()
            if not code or code in seen or not PUBLIC_CODE_RE.match(code):
                continue
            seen.add(code)
            resolved = self._code_map.resolve(code)
            if resolved is None:
                continue
            biz_type, raw_id = resolved
            stored = (
                self._rental_store.get_listing(raw_id)
                if biz_type == "rental"
                else self._sale_store.get_listing(raw_id)
            )
            if stored is not None and not stored.is_active:
                continue
            cached = self._live_row_cache.get((biz_type, raw_id))
            active = stored is not None or self._recent_live_listing(cached, now)
            if not manifest.is_listing_approved(biz_type, raw_id, now=now, active=active):
                continue
            if cached is not None and isinstance(cached.get("card"), dict):
                out[code] = self._approved_media(
                    cached["card"], manifest=manifest, biz_type=biz_type, raw_id=raw_id, now=now, active=active
                )
                continue
            if stored is None:
                continue
            detail_proj = self._assemble_detail_from_stored(
                public_code=code,
                biz_type=biz_type,
                stored=stored,
                detail_source="archive_hit",
            )
            detail_proj = self._approved_media(
                detail_proj, manifest=manifest, biz_type=biz_type, raw_id=raw_id, now=now, active=active
            )
            subways = detail_proj.get("nearest_subways") or []
            nearest_sub = subways[0] if subways else None
            vis = detail_proj.get("vision") or {}
            out[code] = {
                "public_code": code,
                "biz_type": biz_type,
                "del_type": detail_proj["del_type"],
                "rent_mode": detail_proj["rent_mode"],
                "is_trusteeship": detail_proj["is_trusteeship"],
                "community_key": detail_proj["community_key"],
                "community_name": detail_proj["community_name"],
                "district_id": detail_proj["district_id"],
                "district_name": detail_proj["district_name"],
                "biz_circle": detail_proj["biz_circle"],
                "lat": detail_proj["lat"],
                "lng": detail_proj["lng"],
                "nearest_subway_line": nearest_sub.get("line_name") if nearest_sub else None,
                "nearest_subway_station": nearest_sub.get("station_name") if nearest_sub else None,
                "nearest_subway_distance_m": nearest_sub.get("distance_m") if nearest_sub else None,
                "price_num": detail_proj["price_num"],
                "unit_price": detail_proj["unit_price"],
                "area_sqm": detail_proj["area_sqm"],
                "bedrooms": detail_proj["bedrooms"],
                "halls": detail_proj["halls"],
                "bathrooms": detail_proj["bathrooms"],
                "layout_text": detail_proj["layout_text"],
                "orientation": detail_proj["orientation"],
                "floor_band": detail_proj["floor_band"],
                "total_floors": detail_proj["total_floors"],
                "fitment": detail_proj["fitment"],
                "has_elevator": detail_proj["has_elevator"],
                "build_year": detail_proj["build_year"],
                "listed_at": detail_proj["listed_at"],
                "cover_thumb_url": detail_proj["cover_thumb_url"],
                "floor_plan_url": detail_proj["floor_plan_url"],
                "is_photo_not_plan": bool(vis.get("is_photo_not_plan")),
                "vision_highlights": vis.get("highlights") or [],
                "vision_notices": vis.get("notices") or [],
                "price_vs_community_pct": None,
            }
        scan_sensitive_leaks(out)
        return out

    def suggest_live(
        self,
        *,
        query: str,
        biz_type: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        self._require_enabled_and_window()
        raw_q = query.strip()
        if not raw_q:
            return {"query": "", "source": "empty", "items": []}

        def _load() -> list[dict[str, Any]]:
            results: list[dict[str, Any]] = []
            seen_ids: set[tuple[str, str]] = set()
            if biz_type in (None, "rental"):
                self._map_limiter.consume()
                for s in self._service.rental_map_suggest(
                    RentalMapSuggestionFilters(
                        city_id=CITY_ID_CHENGDU,
                        data_source="ZF",
                        query=raw_q,
                    )
                ):
                    itype = "community" if "小区" in (s.item_type_name or "") or s.item_type in ("resblock", "community", "2") else s.item_type
                    title = sanitize_public_text(s.name)
                    if not title or (itype, s.item_id) in seen_ids:
                        continue
                    seen_ids.add((itype, s.item_id))
                    results.append(
                        {
                            "item_type": itype,
                            "item_id": f"id:{s.item_id}" if itype == "community" else s.item_id,
                            "biz_type": "rental",
                            "title": title,
                            "subtitle": sanitize_public_text(s.item_type_name) or "区域/小区",
                            "lat": s.latitude,
                            "lng": s.longitude,
                            "district_id": None,
                            "district_name": None,
                            "biz_circle": None,
                            "listing_count": _parse_int_prefix(s.count_text),
                        }
                    )
            if biz_type in (None, "sale"):
                self._map_limiter.consume()
                for s in self._service.sale_map_suggest(raw_q):
                    title = sanitize_public_text(s.text)
                    if not title or ("community", s.suggestion_id) in seen_ids:
                        continue
                    seen_ids.add(("community", s.suggestion_id))
                    did, dname = _norm_district_id(None, s.district_name)
                    results.append(
                        {
                            "item_type": "community",
                            "item_id": f"id:{s.suggestion_id}",
                            "biz_type": "sale",
                            "title": title,
                            "subtitle": sanitize_public_text(" ".join(x for x in (dname, s.bizcircle_name, s.alias) if x)),
                            "lat": s.latitude,
                            "lng": s.longitude,
                            "district_id": did,
                            "district_name": dname,
                            "biz_circle": sanitize_public_text(s.bizcircle_name),
                            "listing_count": int(s.count or 0),
                        }
                    )
            return results

        items = self._singleflight.do(("suggest", raw_q.lower(), biz_type or "all"), _load)
        out = {"query": raw_q, "source": "live_crm", "items": items[: max(1, limit)]}
        scan_sensitive_leaks(out)
        return out

    # -- internal utility helpers -------------------------------------------

    def _resolve_coords(
        self, resblock_id: str | None, comm_meta: Mapping[str, Any] | None
    ) -> tuple[float | None, float | None]:
        if comm_meta and comm_meta.get("lat") is not None and comm_meta.get("lng") is not None:
            return float(comm_meta["lat"]), float(comm_meta["lng"])
        if resblock_id and str(resblock_id) in self._community_coords_cache:
            return self._community_coords_cache[str(resblock_id)]
        return None, None

    @staticmethod
    def _parse_bounds(raw: Mapping[str, Any] | None) -> MapBounds | None:
        if not raw:
            return None
        try:
            return MapBounds(
                min_latitude=float(raw["min_lat"]),
                max_latitude=float(raw["max_lat"]),
                min_longitude=float(raw["min_lng"]),
                max_longitude=float(raw["max_lng"]),
            )
        except (KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def _build_rental_bubble_tokens(f: Mapping[str, Any]) -> tuple[str, ...]:
        tokens: list[str] = []
        if f.get("price_min") is not None:
            tokens.append(f"obrp{int(float(f['price_min']))}")
        if f.get("price_max") is not None:
            tokens.append(f"oerp{int(float(f['price_max']))}")
        for r in sorted({min(int(x), 5) for x in (f.get("bedrooms") or []) if int(x) >= 1}):
            tokens.append(f"l{r}")
        if f.get("rent_mode") == "整租":
            tokens.append("rt001")
        elif f.get("rent_mode") == "合租":
            tokens.append("rt002")
        return tuple(tokens)

    @staticmethod
    def _build_sale_bubble_filters(f: Mapping[str, Any]) -> dict[str, object]:
        out: dict[str, object] = {}
        rooms = sorted({min(int(x), 6) for x in (f.get("bedrooms") or []) if int(x) >= 1})
        if rooms:
            out["room_count"] = [f"l{r}" for r in rooms]
        if f.get("price_min") is not None or f.get("price_max") is not None:
            out["price"] = [
                {
                    "min": int(float(f["price_min"])) if f.get("price_min") is not None else 0,
                    "max": int(float(f["price_max"])) if f.get("price_max") is not None else -1,
                }
            ]
        return out

    @staticmethod
    def _upstream_bubble_filter_key(biz_type: str, f: Mapping[str, Any]) -> str:
        relevant = {
            k: f.get(k)
            for k in ("price_min", "price_max", "bedrooms", "rent_mode", "is_trusteeship")
            if f.get(k) is not None
        }
        return json.dumps(relevant, sort_keys=True, ensure_ascii=False)

    @staticmethod
    def _listings_cache_key(**kwargs: Any) -> str:
        return hashlib.sha256(
            json.dumps(kwargs, sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")
        ).hexdigest()


def _parse_int_prefix(raw: str | None) -> int:
    if not raw:
        return 0
    m = re.search(r"(\d+)", str(raw))
    return int(m.group(1)) if m else 0
