"""Strict positive-allowlist sanitization, public codes, CDN URL normalization, and redline guards."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from app.domain.models import PublicListingRecord

# Unambiguous 32-character Base32 alphabet for newly minted codes (excludes 0, O, 1, I).
BASE32_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
# Legacy Crockford Base32 alphabet previously emitted by live_map_bridge (contains 0/1).
LEGACY_CROCKFORD_BASE32_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
# Unified public_code contract accepting both canonical codes and existing Crockford codes.
PUBLIC_CODE_RE = re.compile(
    r"^CD-[RS]-(?:[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{8}|[0123456789ABCDEFGHJKMNPQRSTVWXYZ]{8})$"
)


def normalize_public_code(public_code: str | None) -> str:
    """Normalize whitespace and casing for public_code validation and lookup."""
    return str(public_code or "").strip().upper()

ALLOWED_IMAGE_HOSTS: frozenset[str] = frozenset({"img.ljcdn.com"})
_DEFAULT_CDN_HOST = "https://img.ljcdn.com"
_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_SIZE_SUFFIX_RE = re.compile(r"(?:[.!]\d+x[^/?#]*)+$", re.IGNORECASE)
_PLACEHOLDER_FLOOR_PLAN_RE = re.compile(
    r"/hdic-frame/standard_\d{2}\.jpe?g", re.IGNORECASE
)

# Mobile regex that avoids matching decimal coordinates like `30.138123456789`
_MOBILE_RE = re.compile(r"(?<![\d.])1[3-9]\d{9}(?!\d)")
_COOKIE_TOKEN_RE = re.compile(
    r"(?:lianjia_token|ke_token|sessid|jsessionid|ucid\s*[:=]\s*\S+|seckey\s*[:=]\s*\S+|bearer\s+[a-z0-9._-]{8,}|cookie\s*[:=])",
    re.IGNORECASE,
)
_OUTER_SHOW_RE = re.compile(r"外网(?:已|未)呈现|已外展|未外展")
_GRADE_RE = re.compile(r"(?:^|[\s,，;；|])([ABCabc]级(?:\s*[:：]\s*\d+(?:\.\d+)?分?)?)")
_EXACT_FLOOR_NUM_RE = re.compile(r"(?:^|\D)(\d{1,3})\s*(?:层|楼|F)(?!\d)", re.IGNORECASE)
_INELIGIBLE_STATUS_RE = re.compile(
    r"(?:失效|已?成交|已租|已售|下架|撤销|无效|冻结|停售|暂不推荐|禁止外展|内部屏蔽)"
)

FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "listing_id",
        "listingid",
        "raw_listing_id",
        "delcode",
        "del_code",
        "housedelcode",
        "house_del_code",
        "house_id",
        "houseid",
        "cell_code",
        "cellcode",
        "acn_house_id",
        "follows",
        "follow",
        "follow_records",
        "follow_total",
        "follow_last_7d",
        "followupcontent",
        "remark",
        "remarks",
        "owner_lowest_price",
        "ownerlowestprice",
        "owner_reserve_price",
        "ownerreserveprice",
        "purchase_price",
        "purchaseprice",
        "signal_floor",
        "signalfloor",
        "具体楼层",
        "详细地址",
        "address",
        "house_address",
        "houseaddress",
        "hqi",
        "hqi_score",
        "inventory_score",
        "quality_score",
        "house_grade",
        "del_grade",
        "broker_grade",
        "holder_level",
        "visible_scope",
        "out_show_desc",
        "net_work_status",
        "external_url_ke",
        "external_url_lianjia",
        "external_url_beike",
        "lianjia_url",
        "beike_url",
        "maintain_org",
        "holder_name",
        "holder_org",
        "maintainer_name",
        "maintainer_tag",
        "manager",
        "manager_phone",
        "phone",
        "mobile",
        "ucid",
        "cookie",
        "cookies",
        "token",
        "seckey",
        "ak",
        "upload_user",
        "creator_name",
    }
)


class SanitizationGateError(RuntimeError):
    """Raised when pre-publish sanitization gate detects disallowed data."""


def generate_public_code(
    biz_type: str,
    raw_listing_id: str,
    *,
    attempt: int = 0,
) -> str:
    """Deterministically generate a `CD-R-XXXXXXXX` or `CD-S-XXXXXXXX` code."""
    prefix = "CD-R-" if biz_type == "rental" else "CD-S-"
    digest = hashlib.sha256(
        f"{biz_type}:{raw_listing_id}:{attempt}".encode("utf-8")
    ).digest()
    val = int.from_bytes(digest[:5], "big")  # 40 bits = 8 * 5 bits
    chars = []
    for _ in range(8):
        chars.append(BASE32_ALPHABET[val & 0x1F])
        val >>= 5
    return prefix + "".join(reversed(chars))


def generate_short_id(seed: str | None = None) -> str:
    """Generate an 8-character unambiguous Base32 short ID for share collections."""
    if seed:
        digest = hashlib.sha256(seed.encode("utf-8")).digest()
        val = int.from_bytes(digest[:5], "big")
        return "".join(BASE32_ALPHABET[(val >> (5 * i)) & 0x1F] for i in range(7, -1, -1))
    return "".join(secrets.choice(BASE32_ALPHABET) for _ in range(8))


def is_placeholder_floor_plan_url(url: str | None) -> bool:
    return bool(url and _PLACEHOLDER_FLOOR_PLAN_RE.search(url))


def is_allowed_image_url(url: str | None) -> bool:
    """Return True iff `url` is a clean HTTPS URL pointing to ALLOWED_IMAGE_HOSTS."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username or parsed.password or parsed.port is not None:
        return False
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_IMAGE_HOSTS:
        return False
    if not parsed.path or parsed.path == "/":
        return False
    return True


def normalize_cdn_base_url(raw_url: str | None) -> str | None:
    """Normalize CDN URLs and enforce strict HTTPS + ALLOWED_IMAGE_HOSTS allowlist.

    - Relative paths (`/hdic-frame/a.jpg` or `110000-inspection/a.jpg`) resolve onto
      `https://img.ljcdn.com`.
    - Protocol-relative `//host/path` upgrades to `https://` ONLY when `host` is in
      `ALLOWED_IMAGE_HOSTS`.
    - Explicit `http://` upgrades to `https://` ONLY when `host` is in `ALLOWED_IMAGE_HOSTS`.
    - Any non-allowlisted host, userinfo, non-standard port, or illegal scheme
      (`javascript:`, `data:`, `file:`, etc.) returns `None`.
    """
    if not raw_url or not isinstance(raw_url, str):
        return None
    url = raw_url.strip()
    if not url:
        return None

    if url.startswith("//"):
        url = "https:" + url
    else:
        scheme_match = _SCHEME_PREFIX_RE.match(url)
        if scheme_match:
            scheme = scheme_match.group(1).lower()
            if scheme not in ("http", "https") or not url.lower().startswith(f"{scheme}://"):
                return None
        elif url.startswith("/"):
            url = _DEFAULT_CDN_HOST + url
        else:
            first_seg = url.split("/", 1)[0]
            # Reject bare `evil.example/foo.jpg` strings without a leading slash
            if "." in first_seg and not first_seg.lower().endswith(
                (".jpg", ".jpeg", ".png", ".webp", ".gif")
            ):
                return None
            url = _DEFAULT_CDN_HOST + "/" + url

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
    if "!" in path:
        path = path.split("!", 1)[0]
    path = _SIZE_SUFFIX_RE.sub("", path)
    path = re.sub(r"/{2,}", "/", path).rstrip("!.")
    if not path.startswith("/"):
        path = "/" + path
    if path == "/":
        return None
    return f"https://{host}{path}"


def format_cdn_url(
    raw_url: str | None,
    *,
    variant: str = "thumb",
    del_type: int | None = None,
) -> str | None:
    """Normalize and append CDN variant suffix without downloading images."""
    base = normalize_cdn_base_url(raw_url)
    if not base:
        return None

    is_lease_bucket = "lease-image/house/" in base
    if is_lease_bucket or (del_type == 5 and "lease-image/" in base):
        if variant == "thumb":
            return f"{base}!m_fill,h_450,w_600,l_fbk,ls_50,f_jpg"
        return f"{base}!m_fit,h_630,w_516,l_bk,f_jpg"

    if variant == "thumb":
        return f"{base}.450x.jpg"
    return f"{base}.750x.jpg"


def _is_truthy_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return False


def _is_explicit_false_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val is False
    if isinstance(val, (int, float)):
        return val == 0
    if isinstance(val, str):
        return val.strip().lower() in ("0", "false", "no", "off")
    return False


def check_listing_publish_eligibility(
    biz_type: str,
    payload: Mapping[str, Any] | None,
    lst: Mapping[str, Any] | None,
    det: Mapping[str, Any] | None,
    head: Mapping[str, Any] | None,
    del_status_text: str | None = None,
) -> tuple[bool, str | None]:
    """Verify listing is actively publishable; filter sold/rented/removed/hidden items."""
    _ = biz_type
    containers = [c for c in (payload, lst, det, head) if isinstance(c, Mapping)]
    for c in containers:
        for flag_key in (
            "is_hidden",
            "hidden",
            "forbidden",
            "is_forbidden",
            "is_deleted",
            "deleted",
            "is_sold",
            "is_rented",
            "off_shelf",
        ):
            if flag_key in c and _is_truthy_flag(c.get(flag_key)):
                return False, "ineligible_status"
        if "is_active" in c and c.get("is_active") is not None and _is_explicit_false_flag(c.get("is_active")):
            return False, "ineligible_status"

    status_candidates: list[str] = []
    if del_status_text:
        status_candidates.append(str(del_status_text))
    for c in containers:
        for skey in (
            "del_status_text",
            "del_status_desc",
            "del_status",
            "status_desc",
            "status_name",
            "status_text",
            "house_status",
            "state_desc",
            "publish_status",
            "audit_status",
            "status",
        ):
            val = c.get(skey)
            if isinstance(val, str) and val.strip():
                status_candidates.append(val.strip())

    for text in status_candidates:
        if _INELIGIBLE_STATUS_RE.search(text):
            return False, "ineligible_status"

    return True, None


def normalize_floor_band(raw_floor: str | None) -> str | None:
    """Reduce floor strings strictly to coarse bands without exact floor numbers."""
    if not raw_floor or not isinstance(raw_floor, str):
        return None
    text = raw_floor.strip()
    if not text:
        return None
    if "地下" in text:
        return "地下室"
    if "一层" in text or "底层" in text or "首层" in text:
        return "一层"
    if "顶层" in text:
        return "顶层"
    if "低" in text:
        return "低楼层"
    if "中" in text:
        return "中楼层"
    if "高" in text:
        return "高楼层"
    return None


def sanitize_public_text(text: str | None) -> str | None:
    """Strip mobile numbers, cookie/token fragments, internal grades, and outer-show flags."""
    if text is None:
        return None
    val = str(text).strip()
    if not val:
        return None
    val = _MOBILE_RE.sub("", val)
    val = _COOKIE_TOKEN_RE.sub("", val)
    val = _OUTER_SHOW_RE.sub("", val)
    val = _GRADE_RE.sub("", val)
    val = re.sub(r"\s{2,}", " ", val).strip(" ,，;；|")
    return val or None


def sanitize_room_label(raw_label: str | None) -> str:
    """Keep only safe room group labels (e.g. 主卧 / 客厅 / 实勘)."""
    cleaned = sanitize_public_text(raw_label)
    if not cleaned:
        return "实勘"
    if len(cleaned) > 24:
        cleaned = cleaned[:24]
    return cleaned


def sanitize_config_dict(config: Mapping[str, Any] | None) -> dict[str, Any]:
    """Recursively drop any forbidden key from a client collection config dict."""
    if not isinstance(config, Mapping):
        return {}
    out: dict[str, Any] = {}
    for k, v in config.items():
        ks = str(k).strip()
        if ks.lower() in FORBIDDEN_KEYS:
            continue
        if isinstance(v, Mapping):
            out[ks] = sanitize_config_dict(v)
        elif isinstance(v, list):
            out[ks] = [
                sanitize_config_dict(item)
                if isinstance(item, Mapping)
                else (sanitize_public_text(item) if isinstance(item, str) else item)
                for item in v
            ]
        elif isinstance(v, str):
            out[ks] = sanitize_public_text(v)
        else:
            out[ks] = v
    return out


def scan_sensitive_leaks(
    payload: Any,
    *,
    forbidden_literals: Iterable[str] = (),
    path: str = "$",
) -> list[str]:
    """Inspect a public payload for any forbidden keys, patterns, or injected secrets."""
    findings: list[str] = []
    literals = [str(lit).strip() for lit in forbidden_literals if lit and len(str(lit).strip()) >= 4]

    def _walk(node: Any, cur_path: str) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                kl = str(k).strip().lower()
                if kl in FORBIDDEN_KEYS:
                    findings.append(f"forbidden_key:{cur_path}.{k}")
                _walk(v, f"{cur_path}.{k}")
        elif isinstance(node, (list, tuple)):
            for idx, item in enumerate(node):
                _walk(item, f"{cur_path}[{idx}]")
        elif isinstance(node, str):
            if cur_path.endswith(("photos_json", "vision_highlights_json", "vision_notices_json")):
                try:
                    parsed = json.loads(node)
                    _walk(parsed, cur_path)
                    return
                except Exception:
                    pass
            # Allow upload epoch timestamps & MD5/UUID hashes in CDN filenames
            mobile_check_text = node
            if cur_path.endswith(("url", "_url")) and node.startswith("https://img.ljcdn.com/"):
                mobile_check_text = re.sub(r"/\d{10,13}(?=_[A-Za-z0-9]+)", "/TIMESTAMP", mobile_check_text)
                mobile_check_text = re.sub(r"/[0-9a-fA-F-]{24,}(?=\.[A-Za-z0-9]+)", "/HASH", mobile_check_text)
            if _MOBILE_RE.search(mobile_check_text):
                findings.append(f"mobile_leak:{cur_path}")
            if _COOKIE_TOKEN_RE.search(node):
                findings.append(f"token_or_cookie_leak:{cur_path}")
            if _OUTER_SHOW_RE.search(node):
                findings.append(f"outer_show_leak:{cur_path}")
            if _GRADE_RE.search(node) and "floor" not in cur_path.lower():
                findings.append(f"grade_leak:{cur_path}")
            if cur_path.endswith("floor_band") and _EXACT_FLOOR_NUM_RE.search(node):
                findings.append(f"exact_floor_leak:{cur_path}")
            for lit in literals:
                if lit in node:
                    findings.append(f"forbidden_literal:{cur_path}")

    _walk(payload, path)
    return findings


def assert_publish_payload_clean(
    listings: Sequence[PublicListingRecord],
    community_rows: Sequence[Mapping[str, Any]],
    fts_rows: Sequence[tuple[Any, ...]],
) -> None:
    """Blocking pre-publish redline gate across all listings, communities, and FTS rows.

    Raises SanitizationGateError with category counts only (never prints raw secret values).
    """
    counts: Counter[str] = Counter()

    for rec in listings:
        if not PUBLIC_CODE_RE.match(rec.public_code or ""):
            counts["invalid_public_code"] += 1
        for img_url in (rec.cover_thumb_url, rec.cover_large_url, rec.floor_plan_url):
            if img_url is not None and not is_allowed_image_url(img_url):
                counts["disallowed_image_url"] += 1
        try:
            photos = json.loads(rec.photos_json or "[]")
            if not isinstance(photos, list):
                counts["invalid_photos_json"] += 1
            else:
                for ph in photos:
                    if not isinstance(ph, Mapping):
                        counts["invalid_photos_json"] += 1
                        continue
                    for key in ("thumb_url", "large_url"):
                        u = ph.get(key)
                        if u is not None and not is_allowed_image_url(str(u)):
                            counts["disallowed_image_url"] += 1
        except Exception:
            counts["invalid_photos_json"] += 1

        for finding in scan_sensitive_leaks(asdict(rec)):
            cat = finding.split(":", 1)[0]
            counts[cat] += 1

    for row in community_rows:
        for finding in scan_sensitive_leaks(row):
            cat = finding.split(":", 1)[0]
            counts[cat] += 1

    for row in fts_rows:
        for finding in scan_sensitive_leaks(row):
            cat = finding.split(":", 1)[0]
            counts[cat] += 1

    if counts:
        total = sum(counts.values())
        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        raise SanitizationGateError(
            f"Publish sanitization gate blocked {total} violation(s): {summary}"
        )
