"""Local admin operations for client_map_finder (/archive#client-map, 8020 only).

Strictly decoupled from `services/client_map_finder` Python modules: communicates
only via stdlib `sqlite3` on configured DB paths and subprocess CLI invocation.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_BASE32_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_PUBLIC_CODE_BODY_PATTERN = (
    r"CD-[RS]-(?:[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{8}|[0123456789ABCDEFGHJKMNPQRSTVWXYZ]{8})"
)
_PUBLIC_CODE_FULL_RE = re.compile(rf"^{_PUBLIC_CODE_BODY_PATTERN}$")
_PUBLIC_CODE_FIND_RE = re.compile(_PUBLIC_CODE_BODY_PATTERN, re.IGNORECASE)
_SHORT_URL_FIND_RE = re.compile(
    r"/s/([23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{6,16})", re.IGNORECASE
)
_STANDALONE_SHORT_ID_RE = re.compile(
    r"(?<![A-Z0-9_-])([23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{8})(?![A-Z0-9_-])"
)
_PINNED_SPLIT_RE = re.compile(r"[\s,，;；]+")

_FORBIDDEN_CONFIG_KEYS: frozenset[str] = frozenset(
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
_ALLOWED_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "zoom",
        "center",
        "district_id",
        "district_name",
        "biz_circle",
        "community_key",
        "subway_line_id",
        "subway_line_name",
        "subway_station_id",
        "subway_station_name",
        "max_subway_distance_m",
        "circle",
        "polygon",
        "filters",
    }
)
_ALLOWED_FILTER_KEYS: frozenset[str] = frozenset(
    {
        "price_min",
        "price_max",
        "area_min",
        "area_max",
        "bedrooms",
        "rent_mode",
        "is_trusteeship",
        "orientation",
        "floor_band",
        "fitment",
        "has_elevator",
        "decoration_level",
        "lighting",
        "toilet_type",
        "exclude_floor_bands",
        "exclude_fake_plan",
        "has_balcony",
        "has_garden",
        "has_terrace",
        "has_study",
        "has_walk_in_closet",
        "has_open_kitchen",
        "is_duplex",
        "has_smart_toilet",
        "has_wet_dry_separation",
        "has_bright_bathroom",
        "has_bright_kitchen",
        "has_washing_machine",
        "has_fridge",
        "has_floor_to_ceiling_window",
    }
)
_MOBILE_RE = re.compile(r"(?<![\d.])1[3-9]\d{9}(?!\d)")
_COOKIE_TOKEN_RE = re.compile(
    r"(?:lianjia_token|ke_token|sessid|jsessionid|ucid\s*[:=]\s*\S+|seckey\s*[:=]\s*\S+|bearer\s+[a-z0-9._-]{8,}|cookie\s*[:=])",
    re.IGNORECASE,
)
_OUTER_SHOW_RE = re.compile(r"外网(?:已|未)呈现|已外展|未外展")
_GRADE_RE = re.compile(r"(?:^|[\s,，;；|])([ABCabc]级(?:\s*[:：]\s*\d+(?:\.\d+)?分?)?)")

_REBUILD_LOCK = threading.Lock()
_DEFAULT_ETL_SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "client_map_finder"
    / "app"
    / "etl"
    / "build_public_map_index.py"
)


class ClientMapAdminError(Exception):
    """Base error for client map admin operations."""


class ClientMapUnavailableError(ClientMapAdminError):
    """Raised when geo_master or public_map_index database is missing."""


class CollectionInputError(ClientMapAdminError):
    """Raised when collection creation/update input is invalid."""

    def __init__(self, message: str, *, missing_inputs: list[str] | None = None) -> None:
        super().__init__(message)
        self.missing_inputs = missing_inputs or []


class CollectionNotFoundError(ClientMapAdminError):
    """Raised when a target share collection short_id does not exist."""


class RebuildInProgressError(ClientMapAdminError):
    """Raised when an offline index rebuild is already running."""


class RebuildFailedError(ClientMapAdminError):
    """Raised when the offline index rebuild CLI fails."""


# ---------------------------------------------------------------------------
# Pure-Python Byte-mode QR Code Generator (ECC-M, Versions 1..9 fallback)
# ---------------------------------------------------------------------------

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]

# Version -> (total_codewords, ec_per_block, group1_blocks, group1_data, group2_blocks, group2_data, align_coords)
_QR_VERSION_TABLE: dict[int, tuple[int, int, int, int, int, int, tuple[int, ...]]] = {
    1: (26, 10, 1, 16, 0, 0, ()),
    2: (44, 16, 1, 28, 0, 0, (6, 18)),
    3: (70, 26, 1, 44, 0, 0, (6, 22)),
    4: (100, 18, 2, 32, 0, 0, (6, 26)),
    5: (134, 24, 2, 43, 0, 0, (6, 30)),
    6: (172, 16, 4, 27, 0, 0, (6, 34)),
    7: (196, 18, 4, 31, 0, 0, (6, 22, 38)),
    8: (242, 22, 2, 38, 2, 39, (6, 24, 42)),
    9: (292, 22, 3, 36, 2, 37, (6, 26, 46)),
}


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, factor)
        poly = next_poly
    return poly


def _rs_remainder(data: Sequence[int], ec_len: int) -> list[int]:
    gen = _rs_generator(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = rem[i]
        if coef != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data) :]


def _qr_bch_format(data5: int) -> int:
    d = data5 << 10
    rem = d
    for shift in range(14, 9, -1):
        if rem & (1 << shift):
            rem ^= 0x537 << (shift - 10)
    return ((data5 << 10) | rem) ^ 0x5412


def _qr_bch_version(ver: int) -> int:
    d = ver << 12
    rem = d
    for shift in range(17, 11, -1):
        if rem & (1 << shift):
            rem ^= 0x1F25 << (shift - 12)
    return (ver << 12) | rem


def _pure_python_qr_matrix(text: str) -> list[list[bool]]:
    raw = text.encode("utf-8")
    ver = 0
    for v, (_, _, g1b, g1d, g2b, g2d, _) in _QR_VERSION_TABLE.items():
        cap_bits = (g1b * g1d + g2b * g2d) * 8
        needed_bits = 4 + 8 + len(raw) * 8 + 4
        if needed_bits <= cap_bits:
            ver = v
            break
    if ver == 0:
        raise ValueError("Payload too long for built-in pure-Python QR fallback")

    _, ec_len, g1b, g1d, g2b, g2d, align_coords = _QR_VERSION_TABLE[ver]
    data_cap_bytes = g1b * g1d + g2b * g2d

    bits: list[int] = []
    # Mode 0100 (Byte)
    bits.extend([0, 1, 0, 0])
    # 8-bit char count
    for s in range(7, -1, -1):
        bits.append((len(raw) >> s) & 1)
    for byte in raw:
        for s in range(7, -1, -1):
            bits.append((byte >> s) & 1)
    # Terminator
    for _ in range(min(4, data_cap_bytes * 8 - len(bits))):
        bits.append(0)
    while len(bits) % 8 != 0:
        bits.append(0)
    data_bytes = [
        sum(bits[i + k] << (7 - k) for k in range(8))
        for i in range(0, len(bits), 8)
    ]
    pad_cycle = (0xEC, 0x11)
    idx = 0
    while len(data_bytes) < data_cap_bytes:
        data_bytes.append(pad_cycle[idx % 2])
        idx += 1

    blocks_data: list[list[int]] = []
    blocks_ec: list[list[int]] = []
    pos = 0
    for count, size in ((g1b, g1d), (g2b, g2d)):
        for _ in range(count):
            blk = data_bytes[pos : pos + size]
            pos += size
            blocks_data.append(blk)
            blocks_ec.append(_rs_remainder(blk, ec_len))

    interleaved: list[int] = []
    max_data = max(len(b) for b in blocks_data)
    for col in range(max_data):
        for blk in blocks_data:
            if col < len(blk):
                interleaved.append(blk[col])
    for col in range(ec_len):
        for ec_blk in blocks_ec:
            interleaved.append(ec_blk[col])

    dim = 17 + 4 * ver
    grid: list[list[bool | None]] = [[None] * dim for _ in range(dim)]
    is_func = [[False] * dim for _ in range(dim)]

    def _set_func(r: int, c: int, val: bool) -> None:
        grid[r][c] = val
        is_func[r][c] = True

    def _place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < dim and 0 <= c < dim):
                    continue
                in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                val = in_outer and (
                    dr in (0, 6)
                    or dc in (0, 6)
                    or (2 <= dr <= 4 and 2 <= dc <= 4)
                )
                _set_func(r, c, val)

    _place_finder(0, 0)
    _place_finder(0, dim - 7)
    _place_finder(dim - 7, 0)

    # Alignment patterns
    for ar in align_coords:
        for ac in align_coords:
            if (ar == 6 and ac == 6) or (ar == 6 and ac == dim - 7) or (ar == dim - 7 and ac == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)
                    _set_func(ar + dr, ac + dc, val)

    # Timing patterns
    for k in range(8, dim - 8):
        bit = k % 2 == 0
        if not is_func[6][k]:
            _set_func(6, k, bit)
        if not is_func[k][6]:
            _set_func(k, 6, bit)

    # Dark module & reserve format info
    _set_func(dim - 8, 8, True)
    for k in range(9):
        if k != 6:
            is_func[8][k] = True
            is_func[k][8] = True
    for k in range(dim - 8, dim):
        is_func[8][k] = True
    for k in range(dim - 7, dim):
        is_func[k][8] = True

    if ver >= 7:
        ver_bits = _qr_bch_version(ver)
        for i in range(18):
            bit = bool((ver_bits >> i) & 1)
            r = i // 3
            c = dim - 11 + (i % 3)
            _set_func(r, c, bit)
            _set_func(c, r, bit)

    # Place data bits in zig-zag
    bit_stream: list[int] = []
    for byte in interleaved:
        for s in range(7, -1, -1):
            bit_stream.append((byte >> s) & 1)

    bit_idx = 0
    upward = True
    col = dim - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(dim - 1, -1, -1) if upward else range(dim)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    b = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    grid[r][c] = bool(b)
                    bit_idx += 1
        upward = not upward
        col -= 2

    def _apply_mask(mask_id: int) -> list[list[bool]]:
        out = [[False] * dim for _ in range(dim)]
        for r in range(dim):
            for c in range(dim):
                v = bool(grid[r][c])
                if not is_func[r][c]:
                    if mask_id == 0:
                        cond = (r + c) % 2 == 0
                    elif mask_id == 1:
                        cond = r % 2 == 0
                    elif mask_id == 2:
                        cond = c % 3 == 0
                    elif mask_id == 3:
                        cond = (r + c) % 3 == 0
                    elif mask_id == 4:
                        cond = ((r // 2) + (c // 3)) % 2 == 0
                    elif mask_id == 5:
                        cond = ((r * c) % 2 + (r * c) % 3) == 0
                    elif mask_id == 6:
                        cond = (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
                    else:
                        cond = (((r + c) % 2) + ((r * c) % 3)) % 2 == 0
                    if cond:
                        v = not v
                out[r][c] = v

        # ECC-M indicator is 00
        fmt = _qr_bch_format((0 << 3) | mask_id)
        for i in range(15):
            bit = bool((fmt >> i) & 1)
            if i < 6:
                out[i][8] = bit
            elif i == 6:
                out[7][8] = bit
            elif i == 7:
                out[8][8] = bit
            elif i == 8:
                out[8][7] = bit
            else:
                out[8][14 - i] = bit

            if i < 8:
                out[8][dim - 1 - i] = bit
            else:
                out[dim - 15 + i][8] = bit
        return out

    def _penalty(mat: list[list[bool]]) -> int:
        score = 0
        # Rule 1
        for r in range(dim):
            run_col = 1
            run_row = 1
            for c in range(1, dim):
                if mat[r][c] == mat[r][c - 1]:
                    run_row += 1
                else:
                    if run_row >= 5:
                        score += 3 + (run_row - 5)
                    run_row = 1
                if mat[c][r] == mat[c - 1][r]:
                    run_col += 1
                else:
                    if run_col >= 5:
                        score += 3 + (run_col - 5)
                    run_col = 1
            if run_row >= 5:
                score += 3 + (run_row - 5)
            if run_col >= 5:
                score += 3 + (run_col - 5)
        # Rule 2
        for r in range(dim - 1):
            for c in range(dim - 1):
                v = mat[r][c]
                if mat[r][c + 1] == v and mat[r + 1][c] == v and mat[r + 1][c + 1] == v:
                    score += 3
        # Rule 4
        dark = sum(1 for r in range(dim) for c in range(dim) if mat[r][c])
        pct = dark * 100 // (dim * dim)
        score += min(abs(pct - 50) // 5, 10) * 10
        return score

    best_mat = None
    best_score = 10**9
    for mid in range(8):
        cand = _apply_mask(mid)
        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_mat = cand
    assert best_mat is not None
    return best_mat


def _matrix_to_svg(matrix: Sequence[Sequence[bool]], *, border: int = 4, size_px: int = 180) -> str:
    dim = len(matrix)
    total = dim + border * 2
    cmds: list[str] = []
    for y, row in enumerate(matrix):
        x = 0
        while x < dim:
            if row[x]:
                start = x
                while x < dim and row[x]:
                    x += 1
                cmds.append(f"M{start + border} {y + border}h{x - start}v1h-{x - start}z")
            else:
                x += 1
    path_d = "".join(cmds)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="{size_px}" height="{size_px}" shape-rendering="crispEdges" '
        f'role="img" aria-label="定制选房二维码">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#0f172a"/>'
        f"</svg>"
    )


def generate_qr_svg(data: str, *, force_pure_python: bool = False) -> str:
    """Generate a standard scannable QR code strictly locally as an inline SVG."""
    payload = (data or "").strip()
    if not payload:
        raise ValueError("QR data cannot be empty")
    if not force_pure_python:
        try:
            import qrcode  # type: ignore[import-untyped]

            qr = qrcode.QRCode(
                version=None,
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=1,
                border=0,
            )
            qr.add_data(payload)
            qr.make(fit=True)
            return _matrix_to_svg(qr.get_matrix(), border=4, size_px=180)
        except ImportError:
            pass
    return _matrix_to_svg(_pure_python_qr_matrix(payload), border=4, size_px=180)


# ---------------------------------------------------------------------------
# SQLite helpers & sanitizers
# ---------------------------------------------------------------------------


_SHARE_RUNTIME_SCHEMA = """
CREATE TABLE IF NOT EXISTS share_collections (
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
    updated_at TEXT NOT NULL,
    expires_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sc_expires_at ON share_collections(expires_at);

CREATE TABLE IF NOT EXISTS poi_geo_cache (
    query_norm TEXT PRIMARY KEY,
    raw_query TEXT NOT NULL,
    is_negative INTEGER NOT NULL DEFAULT 0,
    results_json TEXT NOT NULL,
    hit_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT
);
"""


def _default_sibling_db(geo_master_path: str, filename: str) -> str:
    return str(Path(geo_master_path).with_name(filename))


def _iso_now() -> str:
    return datetime.now(UTC).isoformat()


def _sanitize_text(val: Any, *, max_len: int | None = None) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    s = _MOBILE_RE.sub("", s)
    s = _COOKIE_TOKEN_RE.sub("", s)
    s = _OUTER_SHOW_RE.sub("", s)
    s = _GRADE_RE.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" ,，;；|")
    if not s:
        return None
    if max_len and len(s) > max_len:
        s = s[:max_len]
    return s


def _scan_sensitive_leaks(payload: Any, path: str = "$") -> list[str]:
    findings: list[str] = []

    def _walk(node: Any, cur_path: str) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                kl = str(k).strip().lower()
                if kl in _FORBIDDEN_CONFIG_KEYS:
                    findings.append(f"forbidden_key:{cur_path}.{k}")
                _walk(v, f"{cur_path}.{k}")
        elif isinstance(node, (list, tuple)):
            for idx, item in enumerate(node):
                _walk(item, f"{cur_path}[{idx}]")
        elif isinstance(node, str):
            if _MOBILE_RE.search(node):
                findings.append(f"mobile_leak:{cur_path}")
            if _COOKIE_TOKEN_RE.search(node):
                findings.append(f"token_or_cookie_leak:{cur_path}")
            if _OUTER_SHOW_RE.search(node):
                findings.append(f"outer_show_leak:{cur_path}")
            if _GRADE_RE.search(node) and "floor" not in cur_path.lower():
                findings.append(f"grade_leak:{cur_path}")

    _walk(payload, path)
    return findings


def _project_lat_lng(val: Any) -> dict[str, float] | None:
    if not isinstance(val, Mapping):
        return None
    try:
        lat = float(val["lat"])
        lng = float(val["lng"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    return {"lat": lat, "lng": lng}


def _project_collection_config(cfg: Any) -> dict[str, Any]:
    """Strictly allowlist-project collection config matching CollectionConfigSchema."""
    if not isinstance(cfg, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in _ALLOWED_CONFIG_KEYS:
        if key not in cfg or cfg[key] is None:
            continue
        val = cfg[key]
        if key == "zoom":
            try:
                z = int(val)
                if 1 <= z <= 22:
                    out["zoom"] = z
            except (TypeError, ValueError):
                continue
        elif key == "max_subway_distance_m":
            try:
                dist = int(val)
                if 100 <= dist <= 5000:
                    out["max_subway_distance_m"] = dist
            except (TypeError, ValueError):
                continue
        elif key == "center":
            pt = _project_lat_lng(val)
            if pt is not None:
                out["center"] = pt
        elif key == "circle":
            if isinstance(val, Mapping):
                pt = _project_lat_lng(val)
                try:
                    rad = float(val["radius_m"])
                except (KeyError, TypeError, ValueError):
                    rad = 0.0
                if pt is not None and 0.0 < rad <= 50000.0:
                    c_obj: dict[str, Any] = {**pt, "radius_m": rad}
                    title = _sanitize_text(val.get("title"), max_len=80)
                    if title:
                        c_obj["title"] = title
                    out["circle"] = c_obj
        elif key == "polygon":
            if isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
                pts = [pt for item in val[:200] if (pt := _project_lat_lng(item)) is not None]
                if len(pts) >= 3:
                    out["polygon"] = pts
        elif key == "filters":
            if isinstance(val, Mapping):
                f_out: dict[str, Any] = {}
                for fk, fv in val.items():
                    fks = str(fk).strip()
                    if fks not in _ALLOWED_FILTER_KEYS or fv is None:
                        continue
                    if isinstance(fv, str):
                        cleaned = _sanitize_text(fv, max_len=64)
                        if cleaned is not None:
                            f_out[fks] = cleaned
                    elif isinstance(fv, list):
                        f_out[fks] = [
                            _sanitize_text(x, max_len=32) if isinstance(x, str) else x
                            for x in fv
                            if x is not None
                        ]
                    else:
                        f_out[fks] = fv
                if f_out:
                    out["filters"] = f_out
        else:
            cleaned = _sanitize_text(val, max_len=64)
            if cleaned is not None:
                out[key] = cleaned
    return out


def _probe_cross_process_build_lock(public_index_path: str) -> None:
    """Fail fast with RebuildInProgressError if another process holds `<index>.build.lock`."""
    lock_path = Path(f"{public_index_path}.build.lock")
    if not lock_path.parent.exists():
        return
    fd: int | None = None
    locked_os = False
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RebuildInProgressError("宽表索引正在被其他进程同步重建中，请稍后再试") from exc
            locked_os = True
        else:
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RebuildInProgressError("宽表索引正在被其他进程同步重建中，请稍后再试") from exc
            locked_os = True
    finally:
        if fd is not None:
            if locked_os:
                try:
                    if os.name == "nt":
                        import msvcrt

                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


@contextmanager
def _readonly_conn(path: str):
    target = Path(path)
    if not target.is_file():
        yield None
        return
    conn = sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        yield conn
    finally:
        conn.close()


@contextmanager
def _rw_share_conn(path: str):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SHARE_RUNTIME_SCHEMA)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(share_collections)").fetchall()}
        if "expires_at" not in cols:
            conn.execute("ALTER TABLE share_collections ADD COLUMN expires_at TEXT")
        yield conn
        conn.commit()
    finally:
        conn.close()


def _parse_pinned_tokens(pinned_inputs: Sequence[str] | str | None) -> list[str]:
    if pinned_inputs is None:
        return []
    if isinstance(pinned_inputs, str):
        raw_items = _PINNED_SPLIT_RE.split(pinned_inputs.strip())
    else:
        raw_items = []
        for item in pinned_inputs:
            if item is None:
                continue
            raw_items.extend(_PINNED_SPLIT_RE.split(str(item).strip()))
    return list(dict.fromkeys(tok.strip() for tok in raw_items if tok and tok.strip()))


def _resolve_pinned_codes(
    internal_code_map_path: str,
    pinned_inputs: Sequence[str] | str | None,
    *,
    default_biz: str,
) -> list[str]:
    tokens = _parse_pinned_tokens(pinned_inputs)
    if not tokens:
        return []
    if len(tokens) > 20:
        raise CollectionInputError("主推房源最多支持 20 套")

    with _readonly_conn(internal_code_map_path) as icm_conn:
        if icm_conn is None:
            raise ClientMapUnavailableError("internal_code_map 数据库尚未初始化，无法解析主推房源编号")

        resolved: list[str] = []
        missing: list[str] = []

        for tok in tokens:
            up = tok.upper()
            has_pcm = _has_table(icm_conn, "public_code_map")
            has_cm = _has_table(icm_conn, "code_map")
            if _PUBLIC_CODE_FULL_RE.match(up):
                row = (
                    icm_conn.execute(
                        "SELECT public_code FROM public_code_map WHERE public_code = ?",
                        (up,),
                    ).fetchone()
                    if has_pcm
                    else None
                )
                if row is None and has_cm:
                    row = icm_conn.execute(
                        "SELECT public_code FROM code_map WHERE public_code = ?",
                        (up,),
                    ).fetchone()
                if row:
                    resolved.append(row["public_code"])
                else:
                    missing.append(tok)
                continue

            rows = (
                list(
                    icm_conn.execute(
                        "SELECT public_code, biz_type FROM public_code_map WHERE raw_listing_id = ?",
                        (tok,),
                    ).fetchall()
                )
                if has_pcm
                else []
            )
            if not rows and has_cm:
                rows = list(
                    icm_conn.execute(
                        "SELECT public_code, biz_type FROM code_map WHERE internal_listing_id = ?",
                        (tok,),
                    ).fetchall()
                )
            if not rows:
                missing.append(tok)
                continue
            chosen = next((r for r in rows if r["biz_type"] == default_biz), rows[0])
            resolved.append(chosen["public_code"])

    if missing:
        raise CollectionInputError(
            f"未找到以下房源编号: {', '.join(missing[:10])}",
            missing_inputs=missing,
        )
    return list(dict.fromkeys(resolved))


def _fill_default_center_zoom(
    geo_master_path: str,
    public_index_path: str,
    config: dict[str, Any],
    pinned_codes: Sequence[str],
) -> dict[str, Any]:
    out = dict(config)
    has_center = (
        isinstance(out.get("center"), Mapping)
        and out["center"].get("lat") is not None
        and out["center"].get("lng") is not None
    )
    if has_center:
        return out

    station_id = out.get("subway_station_id")
    line_id = out.get("subway_line_id")
    district_id = out.get("district_id")
    with _readonly_conn(geo_master_path) as gm_conn:
        if gm_conn is not None:
            if station_id:
                st = gm_conn.execute(
                    "SELECT lat, lng FROM geo_subway_stations WHERE station_id = ?",
                    (str(station_id),),
                ).fetchone()
                if st and st["lat"] is not None and st["lng"] is not None:
                    out["center"] = {"lat": float(st["lat"]), "lng": float(st["lng"])}
                    out.setdefault("zoom", 15)
                    return out
            if district_id:
                dist = gm_conn.execute(
                    "SELECT center_lat, center_lng FROM geo_districts WHERE district_id = ?",
                    (str(district_id),),
                ).fetchone()
                if dist and dist["center_lat"] is not None and dist["center_lng"] is not None:
                    out["center"] = {
                        "lat": float(dist["center_lat"]),
                        "lng": float(dist["center_lng"]),
                    }
                    out.setdefault("zoom", 14)
                    return out
            if line_id:
                stations = gm_conn.execute(
                    "SELECT lat, lng FROM geo_subway_stations WHERE line_id = ? ORDER BY seq, station_id",
                    (str(line_id),),
                ).fetchall()
                if stations:
                    mid = stations[len(stations) // 2]
                    if mid["lat"] is not None and mid["lng"] is not None:
                        out["center"] = {"lat": float(mid["lat"]), "lng": float(mid["lng"])}
                        out.setdefault("zoom", 13)
                        return out

    if pinned_codes:
        with _readonly_conn(public_index_path) as idx_conn:
            if idx_conn is not None:
                placeholders = ",".join("?" for _ in pinned_codes)
                row = idx_conn.execute(
                    f"SELECT lat, lng FROM public_listings WHERE public_code IN ({placeholders}) "
                    "AND lat IS NOT NULL AND lng IS NOT NULL LIMIT 1",
                    list(pinned_codes),
                ).fetchone()
                if row:
                    out["center"] = {"lat": float(row["lat"]), "lng": float(row["lng"])}
                    out.setdefault("zoom", 15)
                    return out
    return out


def _format_collection_row(
    row: sqlite3.Row, *, public_base_url: str, include_qr: bool = False
) -> dict[str, Any]:
    short_id = row["short_id"]
    base = (public_base_url or "http://127.0.0.1:8030").rstrip("/")
    share_url = f"{base}/s/{short_id}"
    try:
        cfg = json.loads(row["config_json"] or "{}")
    except ValueError:
        cfg = {}
    try:
        pinned = json.loads(row["pinned_codes_json"] or "[]")
    except ValueError:
        pinned = []
    keys = set(row.keys())
    item = {
        "short_id": short_id,
        "kind": row["kind"],
        "title": row["title"],
        "subtitle": row["subtitle"],
        "default_biz": row["default_biz"],
        "config": cfg if isinstance(cfg, dict) else {},
        "pinned_codes": pinned if isinstance(pinned, list) else [],
        "view_count": int(row["view_count"] or 0),
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "expires_at": row["expires_at"] if "expires_at" in keys else None,
        "share_url": share_url,
    }
    if include_qr:
        item["qr_svg"] = generate_qr_svg(share_url)
    return item


# ---------------------------------------------------------------------------
# Public Admin API Functions
# ---------------------------------------------------------------------------


def client_map_status(
    geo_master_path: str,
    public_index_path: str,
    public_base_url: str = "http://127.0.0.1:8030",
    *,
    internal_code_map_path: str | None = None,
    share_db_path: str | None = None,
) -> dict[str, Any]:
    """Read-only status summary across the isolated DBs (never creates missing DBs)."""
    base = (public_base_url or "http://127.0.0.1:8030").rstrip("/")
    icm_path = internal_code_map_path or _default_sibling_db(
        geo_master_path, "internal_code_map.sqlite3"
    )
    sh_path = share_db_path or _default_sibling_db(
        geo_master_path, "share_collections.sqlite3"
    )

    gm_summary: dict[str, Any] = {
        "available": False,
        "districts": 0,
        "bizcircles": 0,
        "subway_lines": 0,
        "subway_stations": 0,
        "communities_total": 0,
        "communities_with_coords": 0,
        "coords_coverage_pct": 0.0,
        "community_profiles": 0,
        "subway_edges": 0,
        "poi_cache_entries": 0,
        "poi_total_hits": 0,
        "public_codes": 0,
        "collections_total": 0,
        "collections_active": 0,
        "static_seeded_at": None,
        "community_synced_at": None,
    }
    districts_list: list[dict[str, Any]] = []
    lines_list: list[dict[str, Any]] = []

    with _readonly_conn(geo_master_path) as gm_conn:
        if gm_conn is not None:
            def _cnt(conn: sqlite3.Connection, sql: str) -> int:
                row = conn.execute(sql).fetchone()
                return int(row[0] or 0) if row else 0

            meta = {
                r["key"]: r["value"]
                for r in gm_conn.execute("SELECT key, value FROM geo_meta").fetchall()
            }
            comm_total = _cnt(gm_conn, "SELECT COUNT(*) FROM geo_communities")
            comm_coords = _cnt(
                gm_conn,
                "SELECT COUNT(*) FROM geo_communities WHERE lat IS NOT NULL AND lng IS NOT NULL",
            )
            gm_summary.update(
                available=True,
                districts=_cnt(gm_conn, "SELECT COUNT(*) FROM geo_districts"),
                bizcircles=_cnt(gm_conn, "SELECT COUNT(*) FROM geo_bizcircles"),
                subway_lines=_cnt(gm_conn, "SELECT COUNT(*) FROM geo_subway_lines"),
                subway_stations=_cnt(gm_conn, "SELECT COUNT(*) FROM geo_subway_stations"),
                communities_total=comm_total,
                communities_with_coords=comm_coords,
                coords_coverage_pct=round((comm_coords / comm_total * 100.0), 2)
                if comm_total > 0
                else 0.0,
                community_profiles=_cnt(gm_conn, "SELECT COUNT(*) FROM community_profiles"),
                subway_edges=_cnt(gm_conn, "SELECT COUNT(*) FROM community_subway_edges"),
                static_seeded_at=meta.get("static_seeded_at"),
                community_synced_at=meta.get("community_synced_at"),
            )
            districts_list = [
                {
                    "district_id": r["district_id"],
                    "name": r["name"],
                    "center_lat": r["center_lat"],
                    "center_lng": r["center_lng"],
                }
                for r in gm_conn.execute(
                    "SELECT district_id, name, center_lat, center_lng FROM geo_districts ORDER BY district_id"
                ).fetchall()
            ]
            lines_list = [
                {
                    "line_id": r["line_id"],
                    "name": r["name"],
                    "sort_order": int(r["sort_order"] or 0),
                }
                for r in gm_conn.execute(
                    "SELECT line_id, name, sort_order FROM geo_subway_lines ORDER BY sort_order, line_id"
                ).fetchall()
            ]

    with _readonly_conn(icm_path) as icm_conn:
        if icm_conn is not None:
            has_pcm = _has_table(icm_conn, "public_code_map")
            has_cm = _has_table(icm_conn, "code_map")
            if has_pcm and has_cm:
                row = icm_conn.execute(
                    "SELECT COUNT(*) FROM ("
                    " SELECT public_code FROM public_code_map"
                    " UNION"
                    " SELECT public_code FROM code_map"
                    ")"
                ).fetchone()
            elif has_pcm:
                row = icm_conn.execute("SELECT COUNT(*) FROM public_code_map").fetchone()
            elif has_cm:
                row = icm_conn.execute("SELECT COUNT(*) FROM code_map").fetchone()
            else:
                row = None
            gm_summary["public_codes"] = int(row[0] or 0) if row else 0

    with _readonly_conn(sh_path) as sh_conn:
        if sh_conn is not None:
            def _scnt(sql: str) -> int:
                row = sh_conn.execute(sql).fetchone()
                return int(row[0] or 0) if row else 0

            gm_summary.update(
                poi_cache_entries=_scnt("SELECT COUNT(*) FROM poi_geo_cache"),
                poi_total_hits=_scnt("SELECT COALESCE(SUM(hit_count), 0) FROM poi_geo_cache"),
                collections_total=_scnt("SELECT COUNT(*) FROM share_collections"),
                collections_active=_scnt(
                    "SELECT COUNT(*) FROM share_collections WHERE is_active = 1"
                ),
            )

    idx_summary: dict[str, Any] = {
        "available": False,
        "built_at": None,
        "rental_count": 0,
        "sale_count": 0,
        "total_count": 0,
        "filtered_fake_plan_count": 0,
        "geo_located_count": 0,
        "geo_coverage_pct": 0.0,
    }
    with _readonly_conn(public_index_path) as idx_conn:
        if idx_conn is not None:
            meta = {
                r["key"]: r["value"]
                for r in idx_conn.execute("SELECT key, value FROM index_meta").fetchall()
            }
            idx_summary.update(
                available=True,
                built_at=meta.get("built_at"),
                rental_count=int(meta.get("rental_count", 0) or 0),
                sale_count=int(meta.get("sale_count", 0) or 0),
                total_count=int(meta.get("total_count", 0) or 0),
                filtered_fake_plan_count=int(meta.get("filtered_fake_plan_count", 0) or 0),
                geo_located_count=int(meta.get("geo_located_count", 0) or 0),
                geo_coverage_pct=float(meta.get("geo_coverage_pct", 0.0) or 0.0),
            )

    return {
        "available": bool(gm_summary["available"] and idx_summary["available"]),
        "public_base_url": base,
        "geo_master": gm_summary,
        "public_index": idx_summary,
        "districts": districts_list,
        "subway_lines": lines_list,
    }


def rebuild_public_map_index(
    *,
    geo_master_path: str,
    public_index_path: str,
    rental_db_path: str | None,
    sale_db_path: str | None,
    vision_db_path: str | None,
    public_base_url: str = "http://127.0.0.1:8030",
    internal_code_map_path: str | None = None,
    share_db_path: str | None = None,
    script_path: str | None = None,
    publication_file: str | None = None,
    python_executable: str | None = None,
    timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    """Trigger pure-offline ETL rebuild via subprocess CLI with cross-process concurrency check."""
    if not _REBUILD_LOCK.acquire(blocking=False):
        raise RebuildInProgressError("宽表索引正在同步重建中，请稍后再试")

    icm_path = internal_code_map_path or _default_sibling_db(
        geo_master_path, "internal_code_map.sqlite3"
    )
    sh_path = share_db_path or _default_sibling_db(
        geo_master_path, "share_collections.sqlite3"
    )

    started = time.monotonic()
    try:
        if not Path(geo_master_path).is_file():
            raise ClientMapUnavailableError("geo_master 数据库不存在，无法重建宽表索引")

        _probe_cross_process_build_lock(public_index_path)

        etl_script = Path(script_path) if script_path else _DEFAULT_ETL_SCRIPT
        if not etl_script.is_file():
            raise RebuildFailedError(f"找不到离线建表脚本: {etl_script}")

        service_root = etl_script.parents[2]
        py_exe = python_executable or sys.executable
        cmd = [
            py_exe,
            str(etl_script),
            "--geo-master-db",
            str(geo_master_path),
            "--internal-code-map-db",
            str(icm_path),
            "--share-db",
            str(sh_path),
            "--output-db",
            str(public_index_path),
        ]
        if rental_db_path:
            cmd.extend(["--rental-db", str(rental_db_path)])
        if sale_db_path:
            cmd.extend(["--sale-db", str(sale_db_path)])
        if vision_db_path:
            cmd.extend(["--vision-db", str(vision_db_path)])

        env = os.environ.copy()
        env["PYTHONPATH"] = str(service_root)
        if publication_file:
            env["CMF_PUBLICATION_FILE"] = publication_file

        proc = subprocess.run(
            cmd,
            cwd=str(service_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        if proc.returncode == 49 or "[INDEX_BUILD_LOCKED]" in (proc.stderr or ""):
            raise RebuildInProgressError("宽表索引正在被其他进程同步重建中，请稍后再试")
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RebuildFailedError(
                f"离线重建索引失败 (code={proc.returncode}): {err_tail}"
            )

        report: dict[str, Any] = {}
        stdout_lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        for ln in reversed(stdout_lines):
            try:
                parsed = json.loads(ln)
                if isinstance(parsed, dict):
                    report = parsed
                    break
            except ValueError:
                continue

        elapsed = round(time.monotonic() - started, 3)
        return {
            "ok": True,
            "elapsed_seconds": elapsed,
            "report": report,
            "status": client_map_status(
                geo_master_path,
                public_index_path,
                public_base_url,
                internal_code_map_path=icm_path,
                share_db_path=sh_path,
            ),
        }
    finally:
        _REBUILD_LOCK.release()


def list_collections_page(
    share_db_path: str,
    public_base_url: str = "http://127.0.0.1:8030",
    *,
    kind: str | None = None,
    include_inactive: bool = True,
    include_qr: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """List paginated share_collections from share_collections.sqlite3 (read-only)."""
    with _readonly_conn(share_db_path) as conn:
        if conn is None:
            return {"items": [], "total": 0, "page": page, "page_size": page_size}
        clauses: list[str] = []
        params: list[Any] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if not include_inactive:
            clauses.append("is_active = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        total_row = conn.execute(
            f"SELECT COUNT(*) FROM share_collections {where}", params
        ).fetchone()
        total = int(total_row[0] or 0) if total_row else 0
        offset = max(0, (page - 1) * page_size)
        rows = conn.execute(
            f"SELECT * FROM share_collections {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (*params, page_size, offset),
        ).fetchall()
        items = [
            _format_collection_row(
                r, public_base_url=public_base_url, include_qr=include_qr
            )
            for r in rows
        ]
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }


def list_collections(
    share_db_path: str,
    public_base_url: str = "http://127.0.0.1:8030",
    *,
    kind: str | None = None,
    include_inactive: bool = True,
    include_qr: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> list[dict[str, Any]]:
    """List share_collections items from share_collections.sqlite3 (read-only)."""
    return list_collections_page(
        share_db_path,
        public_base_url,
        kind=kind,
        include_inactive=include_inactive,
        include_qr=include_qr,
        page=page,
        page_size=page_size,
    )["items"]


def get_collection_qr(
    share_db_path: str,
    public_base_url: str = "http://127.0.0.1:8030",
    *,
    short_id: str,
) -> dict[str, Any]:
    """Generate QR SVG on demand for a single share collection."""
    sid = (short_id or "").strip().upper()
    with _readonly_conn(share_db_path) as conn:
        if conn is None:
            raise CollectionNotFoundError(f"未找到分享短链 {short_id}")
        row = conn.execute(
            "SELECT short_id, title FROM share_collections WHERE short_id = ?",
            (sid,),
        ).fetchone()
        if row is None:
            raise CollectionNotFoundError(f"未找到分享短链 {short_id}")
    base = (public_base_url or "http://127.0.0.1:8030").rstrip("/")
    share_url = f"{base}/s/{row['short_id']}"
    return {
        "short_id": row["short_id"],
        "title": row["title"],
        "share_url": share_url,
        "qr_svg": generate_qr_svg(share_url),
    }


def _validate_no_sensitive_leaks(
    *,
    title: str | None,
    subtitle: str | None,
    config: Mapping[str, Any] | None,
) -> None:
    leaks = _scan_sensitive_leaks(
        {"title": title, "subtitle": subtitle, "config": config}
    )
    if leaks:
        cats = ", ".join(sorted({item.split(":", 1)[0] for item in leaks}))
        raise CollectionInputError(f"输入包含受限字段或敏感内容 ({cats})")


def create_custom_collection(
    geo_master_path: str,
    public_index_path: str,
    public_base_url: str = "http://127.0.0.1:8030",
    *,
    internal_code_map_path: str | None = None,
    share_db_path: str | None = None,
    title: str | None,
    subtitle: str | None = None,
    default_biz: str = "rental",
    config: Mapping[str, Any] | None = None,
    pinned_inputs: Sequence[str] | str | None = None,
) -> dict[str, Any]:
    """Create an `agent_custom` share collection in share_collections.sqlite3."""
    _validate_no_sensitive_leaks(title=title, subtitle=subtitle, config=config)

    icm_path = internal_code_map_path or _default_sibling_db(
        geo_master_path, "internal_code_map.sqlite3"
    )
    sh_path = share_db_path or _default_sibling_db(
        geo_master_path, "share_collections.sqlite3"
    )
    if not Path(geo_master_path).is_file():
        raise ClientMapUnavailableError("geo_master 数据库尚未初始化，无法创建定制短链")

    biz = "sale" if default_biz == "sale" else "rental"
    clean_title = _sanitize_text(title, max_len=120) or "顾问精选找房方案"
    clean_subtitle = _sanitize_text(subtitle, max_len=200)
    clean_cfg = _project_collection_config(config)

    pinned_codes = _resolve_pinned_codes(icm_path, pinned_inputs, default_biz=biz)
    enriched_cfg = _fill_default_center_zoom(
        geo_master_path, public_index_path, clean_cfg, pinned_codes
    )

    with _rw_share_conn(sh_path) as sh_conn:
        short_id = ""
        for _ in range(16):
            cand = "".join(secrets.choice(_BASE32_ALPHABET) for _ in range(8))
            exists = sh_conn.execute(
                "SELECT 1 FROM share_collections WHERE short_id = ?", (cand,)
            ).fetchone()
            if exists is None:
                short_id = cand
                break
        if not short_id:
            raise RuntimeError("failed to allocate unique short_id")

        stamp = _iso_now()
        sh_conn.execute(
            """
            INSERT INTO share_collections (
                short_id, kind, title, subtitle, default_biz,
                config_json, pinned_codes_json, view_count, is_active, created_at, updated_at, expires_at
            ) VALUES (?, 'agent_custom', ?, ?, ?, ?, ?, 0, 1, ?, ?, NULL)
            """,
            (
                short_id,
                clean_title,
                clean_subtitle,
                biz,
                json.dumps(enriched_cfg, ensure_ascii=False),
                json.dumps(pinned_codes, ensure_ascii=False),
                stamp,
                stamp,
            ),
        )
        row = sh_conn.execute(
            "SELECT * FROM share_collections WHERE short_id = ?", (short_id,)
        ).fetchone()
        assert row is not None
        return _format_collection_row(
            row, public_base_url=public_base_url, include_qr=True
        )


def update_collection(
    geo_master_path: str,
    public_index_path: str,
    public_base_url: str = "http://127.0.0.1:8030",
    *,
    internal_code_map_path: str | None = None,
    share_db_path: str | None = None,
    short_id: str,
    title: str | None = None,
    subtitle: str | None = None,
    default_biz: str | None = None,
    config: Mapping[str, Any] | None = None,
    pinned_inputs: Sequence[str] | str | None = None,
    is_active: bool | None = None,
) -> dict[str, Any]:
    """Update title/subtitle/default_biz/config/pinned_inputs or toggle is_active in share_collections.sqlite3."""
    _validate_no_sensitive_leaks(title=title, subtitle=subtitle, config=config)

    icm_path = internal_code_map_path or _default_sibling_db(
        geo_master_path, "internal_code_map.sqlite3"
    )
    sh_path = share_db_path or _default_sibling_db(
        geo_master_path, "share_collections.sqlite3"
    )
    if not Path(sh_path).is_file():
        raise CollectionNotFoundError(f"未找到分享短链 {short_id}")

    sid = (short_id or "").strip().upper()
    with _rw_share_conn(sh_path) as sh_conn:
        row = sh_conn.execute(
            "SELECT * FROM share_collections WHERE short_id = ?", (sid,)
        ).fetchone()
        if row is None:
            raise CollectionNotFoundError(f"未找到分享短链 {short_id}")

        next_biz = (
            ("sale" if default_biz == "sale" else "rental")
            if default_biz is not None
            else row["default_biz"]
        )
        next_title = (
            _sanitize_text(title, max_len=120) if title is not None else row["title"]
        )
        next_subtitle = (
            _sanitize_text(subtitle, max_len=200)
            if subtitle is not None
            else row["subtitle"]
        )
        next_pinned = (
            _resolve_pinned_codes(icm_path, pinned_inputs, default_biz=next_biz)
            if pinned_inputs is not None
            else json.loads(row["pinned_codes_json"] or "[]")
        )
        if config is not None:
            next_cfg = _fill_default_center_zoom(
                geo_master_path,
                public_index_path,
                _project_collection_config(config),
                next_pinned,
            )
        else:
            next_cfg = json.loads(row["config_json"] or "{}")

        next_active = (
            (1 if is_active else 0) if is_active is not None else int(row["is_active"])
        )
        stamp = _iso_now()
        sh_conn.execute(
            """
            UPDATE share_collections
            SET title = ?, subtitle = ?, default_biz = ?,
                config_json = ?, pinned_codes_json = ?, is_active = ?, updated_at = ?
            WHERE short_id = ?
            """,
            (
                next_title,
                next_subtitle,
                next_biz,
                json.dumps(next_cfg, ensure_ascii=False),
                json.dumps(next_pinned, ensure_ascii=False),
                next_active,
                stamp,
                sid,
            ),
        )
        updated = sh_conn.execute(
            "SELECT * FROM share_collections WHERE short_id = ?", (sid,)
        ).fetchone()
        assert updated is not None
        return _format_collection_row(
            updated, public_base_url=public_base_url, include_qr=False
        )


def _extract_archive_info(
    archive_conn: sqlite3.Connection | None,
    raw_listing_id: str,
    biz_type: str,
) -> dict[str, Any]:
    if archive_conn is None:
        return {}
    try:
        row = archive_conn.execute(
            "SELECT listing_id, district_id, del_type, community, payload_json, is_active "
            "FROM listing_current WHERE listing_id = ?",
            (raw_listing_id,),
        ).fetchone()
    except sqlite3.Error:
        return {}
    if row is None:
        return {}

    info: dict[str, Any] = {
        "is_active": bool(row["is_active"]),
        "del_type": int(row["del_type"]) if row["del_type"] is not None else None,
        "community_name": row["community"],
        "district_id": row["district_id"],
    }
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except ValueError:
        payload = {}
    lst = payload.get("list") if isinstance(payload.get("list"), dict) else payload
    if isinstance(lst, dict):
        if info.get("del_type") is None and lst.get("del_type") is not None:
            try:
                info["del_type"] = int(lst["del_type"])
            except (TypeError, ValueError):
                pass
        if not info.get("community_name"):
            info["community_name"] = lst.get("community") or lst.get("resblock_name")
        info["biz_circle"] = lst.get("biz_circle")
        info["layout_text"] = lst.get("layout")
        info["area_sqm"] = lst.get("area_sqm")
        if biz_type == "rental":
            info["price_num"] = lst.get("monthly_rent_yuan")
        else:
            tp = lst.get("total_price_yuan")
            if tp:
                try:
                    tp_f = float(tp)
                    info["price_num"] = round(tp_f / 10000.0, 2) if tp_f > 1000 else tp_f
                except (TypeError, ValueError):
                    pass
    return info


def resolve_codes(
    geo_master_path: str,
    public_index_path: str,
    rental_db_path: str | None,
    sale_db_path: str | None,
    text: str,
    *,
    internal_code_map_path: str | None = None,
    share_db_path: str | None = None,
) -> dict[str, Any]:
    """Resolve short links, short_ids, public_codes, or pasted WeChat text to real CRM IDs."""
    raw_text = (text or "").strip()
    if not raw_text:
        return {"collections": [], "items": [], "not_found_codes": []}

    icm_path = internal_code_map_path or _default_sibling_db(
        geo_master_path, "internal_code_map.sqlite3"
    )
    sh_path = share_db_path or _default_sibling_db(
        geo_master_path, "share_collections.sqlite3"
    )

    upper_text = raw_text.upper()
    direct_codes = list(dict.fromkeys(_PUBLIC_CODE_FIND_RE.findall(upper_text)))
    explicit_short_ids = list(dict.fromkeys(_SHORT_URL_FIND_RE.findall(upper_text)))
    masked = _PUBLIC_CODE_FIND_RE.sub(" ", upper_text)
    masked = _SHORT_URL_FIND_RE.sub(" ", masked)
    standalone_candidates = list(dict.fromkeys(_STANDALONE_SHORT_ID_RE.findall(masked)))

    resolved_collections: list[dict[str, Any]] = []
    not_found_codes: list[str] = []
    candidate_codes: list[str] = []

    with _readonly_conn(sh_path) as sh_conn:
        seen_sids: set[str] = set()
        for sid in explicit_short_ids:
            if sid in seen_sids:
                continue
            seen_sids.add(sid)
            row = (
                sh_conn.execute(
                    "SELECT * FROM share_collections WHERE short_id = ?", (sid,)
                ).fetchone()
                if sh_conn is not None
                else None
            )
            if row is None:
                not_found_codes.append(f"/s/{sid}")
                continue
            pinned = json.loads(row["pinned_codes_json"] or "[]")
            resolved_collections.append(
                {
                    "short_id": row["short_id"],
                    "kind": row["kind"],
                    "title": row["title"],
                    "subtitle": row["subtitle"],
                    "default_biz": row["default_biz"],
                    "pinned_codes": pinned,
                    "is_active": bool(row["is_active"]),
                    "created_at": row["created_at"],
                }
            )
            candidate_codes.extend(str(c).upper() for c in pinned if c)

        single_token_input = bool(
            len(standalone_candidates) == 1
            and not explicit_short_ids
            and not direct_codes
            and upper_text == standalone_candidates[0]
        )
        for sid in standalone_candidates:
            if sid in seen_sids:
                continue
            row = (
                sh_conn.execute(
                    "SELECT * FROM share_collections WHERE short_id = ?", (sid,)
                ).fetchone()
                if sh_conn is not None
                else None
            )
            if row is not None:
                seen_sids.add(sid)
                pinned = json.loads(row["pinned_codes_json"] or "[]")
                resolved_collections.append(
                    {
                        "short_id": row["short_id"],
                        "kind": row["kind"],
                        "title": row["title"],
                        "subtitle": row["subtitle"],
                        "default_biz": row["default_biz"],
                        "pinned_codes": pinned,
                        "is_active": bool(row["is_active"]),
                        "created_at": row["created_at"],
                    }
                )
                candidate_codes.extend(str(c).upper() for c in pinned if c)
            elif single_token_input:
                not_found_codes.append(sid)

    candidate_codes.extend(direct_codes)
    ordered_codes = list(dict.fromkeys(c for c in candidate_codes if c))

    items: list[dict[str, Any]] = []
    with _readonly_conn(icm_path) as icm_conn:
        if icm_conn is None:
            if ordered_codes or not (resolved_collections or not_found_codes):
                raise ClientMapUnavailableError("internal_code_map 数据库不存在，无法反查短码")
            return {
                "collections": resolved_collections,
                "items": [],
                "not_found_codes": list(dict.fromkeys(not_found_codes)),
            }

        with (
            _readonly_conn(public_index_path) as idx_conn,
            _readonly_conn(rental_db_path or "") as rental_conn,
            _readonly_conn(sale_db_path or "") as sale_conn,
        ):
            has_pcm = _has_table(icm_conn, "public_code_map")
            has_cm = _has_table(icm_conn, "code_map")
            for pcode in ordered_codes:
                map_row = (
                    icm_conn.execute(
                        "SELECT public_code, biz_type, raw_listing_id FROM public_code_map WHERE public_code = ?",
                        (pcode,),
                    ).fetchone()
                    if has_pcm
                    else None
                )
                if map_row is None and has_cm:
                    map_row = icm_conn.execute(
                        "SELECT public_code, biz_type, internal_listing_id AS raw_listing_id "
                        "FROM code_map WHERE public_code = ?",
                        (pcode,),
                    ).fetchone()
                if map_row is None:
                    not_found_codes.append(pcode)
                    continue

                biz_type = map_row["biz_type"]
                raw_id = map_row["raw_listing_id"]

                idx_row = None
                if idx_conn is not None:
                    idx_row = idx_conn.execute(
                        "SELECT community_name, district_name, biz_circle, layout_text, "
                        "area_sqm, price_num, del_type, vision_highlights_json "
                        "FROM public_listings WHERE public_code = ?",
                        (pcode,),
                    ).fetchone()

                arch = _extract_archive_info(
                    rental_conn if biz_type == "rental" else sale_conn,
                    raw_id,
                    biz_type,
                )

                del_type = arch.get("del_type")
                if del_type is None and idx_row is not None and idx_row["del_type"] is not None:
                    del_type = int(idx_row["del_type"])

                highlights: list[str] = []
                if idx_row is not None and idx_row["vision_highlights_json"]:
                    try:
                        parsed_hl = json.loads(idx_row["vision_highlights_json"])
                        if isinstance(parsed_hl, list):
                            highlights = [str(x) for x in parsed_hl]
                    except ValueError:
                        highlights = []

                items.append(
                    {
                        "public_code": pcode,
                        "biz_type": biz_type,
                        "raw_listing_id": raw_id,
                        "del_type": del_type,
                        "is_active": arch.get("is_active")
                        if "is_active" in arch
                        else (idx_row is not None),
                        "community_name": (
                            idx_row["community_name"] if idx_row else arch.get("community_name")
                        ),
                        "district_name": idx_row["district_name"] if idx_row else None,
                        "biz_circle": (
                            idx_row["biz_circle"] if idx_row else arch.get("biz_circle")
                        ),
                        "layout_text": (
                            idx_row["layout_text"] if idx_row else arch.get("layout_text")
                        ),
                        "area_sqm": idx_row["area_sqm"] if idx_row else arch.get("area_sqm"),
                        "price_num": idx_row["price_num"] if idx_row else arch.get("price_num"),
                        "vision_highlights": highlights,
                        "workbench_open_supported": bool(
                            biz_type == "rental" and del_type == 2
                        ),
                    }
                )

    return {
        "collections": resolved_collections,
        "items": items,
        "not_found_codes": list(dict.fromkeys(not_found_codes)),
    }
