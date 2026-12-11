"""Pure offline read-only builder for public_map_index.sqlite3.

Reads rental_archive.sqlite3, sale_archive.sqlite3, archive_vision.sqlite3 (all
read-only, 0 CRM requests) + geo_master.sqlite3 + internal_code_map.sqlite3 +
share_collections.sqlite3, enforces source validation, drop-ratio & sanitization
gates under an exclusive cross-process build lock, and atomically swaps
`public_map_index.sqlite3.<pid>.<rand>.tmp` -> `public_map_index.sqlite3`.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.domain.models import (
    CommunityPriceStats,
    CommunityProfile,
    GeoCommunity,
    PublicListingRecord,
)
from app.domain.publication_manifest import (
    PublicationManifest,
    PublicationManifestError,
    load_publication_manifest,
)
from app.domain.sanitize import (
    SanitizationGateError,
    check_listing_publish_eligibility,
    format_cdn_url,
    is_placeholder_floor_plan_url,
    normalize_cdn_base_url,
    normalize_floor_band,
    sanitize_public_text,
    sanitize_room_label,
)
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.internal_code_store import InternalCodeMapStore
from app.infrastructure.migrations import migrate_legacy_geo_master
from app.infrastructure.public_index_store import (
    IndexBuildLockedError,
    build_process_lock,
    make_search_tokens,
    write_public_map_index_atomic,
)
from app.infrastructure.settings import Settings
from app.infrastructure.share_store import ShareRuntimeStore


class IndexSourceError(RuntimeError):
    """Raised when a required or configured source archive DB is missing/corrupt/unusable."""


class IndexPublishAbortedError(RuntimeError):
    """Raised when published count drops sharply or to zero compared to existing index."""


@dataclass(frozen=True)
class BuildIndexReport:
    rental_count: int
    sale_count: int
    total_count: int
    filtered_fake_plan_count: int
    geo_located_count: int
    geo_coverage_pct: float
    community_count: int
    geo_community_count: int
    profiles_updated: int
    built_at: str
    businesses: dict[str, dict[str, Any]] = field(default_factory=dict)
    dropped_reasons: dict[str, int] = field(default_factory=dict)
    publishable: bool = True
    publication_mode: str = "manifest_enforced"
    publication_manifest_version: int | None = None
    publication_manifest_updated_at: str | None = None


def _as_int(val: Any) -> int | None:
    if val in (None, "", "无"):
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
        b = int(m.group(1))
        h = int(m.group(2))
        bath = int(m.group(4) or m.group(3)) if (m.group(4) or m.group(3)) else None
        return b, h, bath
    mb = re.search(r"(\d+)\s*室", s)
    mh = re.search(r"(\d+)\s*厅", s)
    mw = re.search(r"(\d+)\s*卫", s)
    return (
        int(mb.group(1)) if mb else None,
        int(mh.group(1)) if mh else None,
        int(mw.group(1)) if mw else None,
    )


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    pos = (len(sorted_vals) - 1) * pct
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac, 2)


def _normalize_district_name(name: str | None) -> str:
    if not name:
        return ""
    s = name.strip()
    for suffix in ("区", "市", "县"):
        if len(s) > 2 and s.endswith(suffix):
            return s[:-1]
    return s


def _load_vision_maps(
    vision_db_path: str | None,
) -> tuple[
    dict[tuple[str, str], dict[str, Any]],
    dict[tuple[str, str], dict[str, Any]],
    dict[str, dict[str, Any]],
]:
    """Read archive_vision.sqlite3 gracefully (handles absent tables or extra columns)."""
    if not vision_db_path or not Path(vision_db_path).exists():
        return {}, {}, {}
    p = Path(vision_db_path)
    conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    vision_map: dict[tuple[str, str], dict[str, Any]] = {}
    photo_vision_map: dict[tuple[str, str], dict[str, Any]] = {}
    obs_map: dict[str, dict[str, Any]] = {}
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "listing_vision" in tables:
            for r in conn.execute("SELECT * FROM listing_vision").fetchall():
                d = dict(r)
                vision_map[(str(d.get("biz") or ""), str(d.get("listing_id") or ""))] = d
        if "listing_photo_vision" in tables:
            for r in conn.execute("SELECT * FROM listing_photo_vision").fetchall():
                d = dict(r)
                photo_vision_map[(str(d.get("biz") or ""), str(d.get("listing_id") or ""))] = d
        if "image_observation" in tables:
            for r in conn.execute(
                "SELECT image_url, status, labels_json, derived_json FROM image_observation WHERE status = 'ok'"
            ).fetchall():
                d = dict(r)
                norm = normalize_cdn_base_url(d.get("image_url"))
                if norm:
                    obs_map[norm] = d
    finally:
        conn.close()
    return vision_map, photo_vision_map, obs_map


def _read_archive_rows(
    biz_type: str,
    db_path: str | None,
    *,
    required: bool,
) -> list[dict[str, Any]]:
    """Strictly validate and read active rows from a source archive SQLite DB."""
    path_str = (db_path or "").strip()
    if not path_str:
        if required:
            raise IndexSourceError(f"Required business '{biz_type}' archive DB path is not configured")
        return []

    p = Path(path_str)
    if not p.is_file():
        raise IndexSourceError(f"Archive DB for '{biz_type}' not found: {p}")

    try:
        conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
    except sqlite3.Error as exc:
        raise IndexSourceError(f"Failed to open '{biz_type}' archive DB {p}: {exc}") from exc

    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "listing_current" not in tables:
            raise IndexSourceError(
                f"Archive DB for '{biz_type}' is missing 'listing_current' table: {p}"
            )
        rows = conn.execute(
            """
            SELECT listing_id, district_id, del_type, community, payload_json, first_seen_at
            FROM listing_current
            WHERE is_active = 1
            """
        ).fetchall()
        return [dict(r) for r in rows]
    except sqlite3.Error as exc:
        raise IndexSourceError(
            f"Corrupt or unreadable '{biz_type}' archive DB {p}: {exc}"
        ) from exc
    finally:
        conn.close()


def _read_existing_index_biz_counts(output_db_path: str | Path) -> dict[str, int]:
    p = Path(output_db_path)
    if not p.is_file():
        return {}
    try:
        conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            counts: dict[str, int] = {}
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "public_listings" in tables:
                for r in conn.execute(
                    "SELECT biz_type, COUNT(*) AS cnt FROM public_listings GROUP BY biz_type"
                ).fetchall():
                    counts[str(r["biz_type"])] = int(r["cnt"] or 0)
            if "index_meta" in tables:
                meta = {
                    r["key"]: r["value"]
                    for r in conn.execute("SELECT key, value FROM index_meta").fetchall()
                }
                for biz in ("rental", "sale"):
                    if f"{biz}_count" in meta and biz not in counts:
                        counts[biz] = int(meta.get(f"{biz}_count") or 0)
            return counts
        finally:
            conn.close()
    except sqlite3.Error:
        return {}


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
    derived: dict[str, Any] = {}
    labels: list[str] = []
    if obs:
        try:
            derived = json.loads(obs.get("derived_json") or "{}") or {}
        except Exception:
            derived = {}
        try:
            labels = json.loads(obs.get("labels_json") or "[]") or []
        except Exception:
            labels = []

    def _flag(key: str, label_kw: str | None = None) -> int | None:
        v = vis.get(key)
        if v is None:
            v = pvis.get(key)
        if v is None:
            v = derived.get(key)
        if v is None and label_kw and labels:
            if any(label_kw in str(lbl) and "无" not in str(lbl) for lbl in labels):
                return 1
        return int(v) if v is not None else None

    fields = {
        "has_balcony": _flag("has_balcony"),
        "balcony_count": _as_int(vis.get("balcony_count") or derived.get("balcony_count")),
        "has_garden": _flag("has_garden"),
        "garden_position": sanitize_public_text(vis.get("garden_position") or derived.get("garden_position")),
        "has_terrace": _flag("has_terrace"),
        "has_study": _flag("has_study"),
        "has_walk_in_closet": _flag("has_walk_in_closet", "衣帽间"),
        "has_open_kitchen": _flag("has_open_kitchen", "开放式厨房")
        if _flag("has_open_kitchen", "开放式厨房") is not None
        else (int(pvis["kitchen_open"]) if pvis.get("kitchen_open") is not None else None),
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
    bcnt = fields["balcony_count"]
    if fields["has_balcony"] == 1:
        if bcnt and bcnt >= 2:
            highlights.append(f"{bcnt}个阳台")
        else:
            highlights.append("带阳台")
    if fields["has_garden"] == 1:
        highlights.append(
            f"带花园({fields['garden_position']})" if fields["garden_position"] else "带花园"
        )
    if fields["has_terrace"] == 1:
        highlights.append("带露台")
    if fields["has_study"] == 1:
        highlights.append("独立书房")
    if fields["has_walk_in_closet"] == 1:
        highlights.append("带衣帽间")
    if fields["has_open_kitchen"] == 1:
        highlights.append("开放式厨房")
    if fields["is_duplex"] == 1:
        highlights.append("复式/跃层")
    if fields["has_wet_dry_separation"] == 1:
        highlights.append("卫生间干湿分离")
    if fields["has_bright_bathroom"] == 1:
        highlights.append("明卫")
    if fields["has_bright_kitchen"] == 1:
        highlights.append("明厨")
    if fields["has_smart_toilet"] == 1:
        highlights.append("智能马桶")
    if fields["has_floor_to_ceiling_window"] == 1:
        highlights.append("落地窗")
    if fields["has_washing_machine"] == 1:
        highlights.append("配洗衣机")
    if fields["has_fridge"] == 1:
        highlights.append("配冰箱")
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


def _mode_value(values: list[Any]) -> Any:
    cleaned = [v for v in values if v not in (None, "")]
    if not cleaned:
        return None
    counts = Counter(cleaned)
    return counts.most_common(1)[0][0]


def _resolve_publication_manifest(
    *,
    publication_file_path: str | Path | None,
    publication_manifest: PublicationManifest | None,
    require_publication_manifest: bool,
    now: datetime,
) -> PublicationManifest | None:
    """Resolve and validate the publication manifest (fail closed unless internal diagnostic opt-out)."""
    if publication_manifest is not None:
        if not publication_manifest.available:
            raise PublicationManifestError(
                f"Publication manifest unavailable ({publication_manifest.reason or 'unavailable'}): "
                f"{publication_manifest.file_path or '<in-memory>'}"
            )
        return publication_manifest

    raw_path = str(publication_file_path or "").strip()
    if raw_path:
        manifest = load_publication_manifest(raw_path, now=now)
        if not manifest.available:
            raise PublicationManifestError(
                f"Publication manifest unavailable ({manifest.reason or 'unavailable'}): "
                f"{manifest.file_path or raw_path}"
            )
        return manifest

    if require_publication_manifest:
        manifest = load_publication_manifest(None, now=now)
        raise PublicationManifestError(
            f"Publication manifest required ({manifest.reason or 'publication_manifest_unconfigured'}): "
            "configure CMF_PUBLICATION_FILE or pass --publication-file"
        )
    return None


def _count_manifest_approved(
    manifest: PublicationManifest,
    biz_type: str,
    *,
    now: datetime,
) -> int:
    return sum(
        1
        for (b, rid) in manifest.listings
        if b == biz_type and manifest.is_listing_approved(b, rid, now=now)
    )


def _resolve_approved_image_base(
    raw_url: Any,
    dropped_counter: Counter[str],
    *,
    biz_type: str,
    raw_listing_id: str,
    kind: str,
    manifest: PublicationManifest | None,
    now: datetime,
    active: bool = False,
    reject_placeholder: bool = False,
) -> str | None:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None
    base = normalize_cdn_base_url(raw_url)
    if base is None:
        dropped_counter["blocked_image_host_count"] += 1
        return None
    if reject_placeholder and is_placeholder_floor_plan_url(base):
        return None
    if manifest is not None and not manifest.is_image_approved(
        biz_type, raw_listing_id, kind, base, now=now, active=active
    ):
        dropped_counter["unapproved_image_count"] += 1
        return None
    return base


def _resolve_floor_plan_url(
    raw_fp: Any,
    vfields: dict[str, Any],
    dropped_counter: Counter[str],
    *,
    biz_type: str,
    raw_listing_id: str,
    del_type: int | None,
    manifest: PublicationManifest | None,
    now: datetime,
    active: bool = False,
) -> tuple[str | None, bool]:
    if vfields.get("is_photo_not_plan") == 1:
        dropped_counter["fake_plan_filtered"] += 1
        return None, True
    fp_base = _resolve_approved_image_base(
        raw_fp,
        dropped_counter,
        biz_type=biz_type,
        raw_listing_id=raw_listing_id,
        kind="floor_plan",
        manifest=manifest,
        now=now,
        active=active,
        reject_placeholder=True,
    )
    if not fp_base:
        return None, False
    return format_cdn_url(fp_base, variant="large", del_type=del_type), False


def build_public_map_index(
    geo_master: GeoMasterStore,
    *,
    rental_db_path: str | None,
    sale_db_path: str | None,
    vision_db_path: str | None,
    output_db_path: str,
    internal_code_store: InternalCodeMapStore | None = None,
    internal_code_map_db_path: str | None = None,
    share_store: ShareRuntimeStore | None = None,
    share_db_path: str | None = None,
    publication_file_path: str | Path | None = None,
    publication_manifest: PublicationManifest | None = None,
    require_publication_manifest: bool = True,
    required_businesses: Sequence[str] = ("rental",),
    max_drop_ratio: float = 0.5,
    allow_drop_override: bool = False,
    now: datetime | None = None,
) -> BuildIndexReport:
    now_dt = (now or datetime.now(UTC)).astimezone(UTC)
    built_at = now_dt.isoformat()
    req_biz = tuple(dict.fromkeys(b.strip().lower() for b in required_businesses if b and b.strip()))

    icm_store = internal_code_store or InternalCodeMapStore(
        internal_code_map_db_path
        or str(Path(geo_master.db_path).with_name("internal_code_map.sqlite3"))
    )
    sh_store = share_store or ShareRuntimeStore(
        share_db_path or str(Path(geo_master.db_path).with_name("share_collections.sqlite3"))
    )

    with build_process_lock(output_db_path):
        # 0. Strictly resolve/validate publication manifest BEFORE reading or mutating any DB
        manifest = _resolve_publication_manifest(
            publication_file_path=publication_file_path,
            publication_manifest=publication_manifest,
            require_publication_manifest=require_publication_manifest,
            now=now_dt,
        )
        manifest_approved_counts = (
            {
                "rental": _count_manifest_approved(manifest, "rental", now=now_dt),
                "sale": _count_manifest_approved(manifest, "sale", now=now_dt),
            }
            if manifest is not None
            else {"rental": 0, "sale": 0}
        )

        # 1. Strictly validate and read source archives BEFORE mutating any target DB
        rental_raw = _read_archive_rows(
            "rental", rental_db_path, required=("rental" in req_biz)
        )
        sale_raw = _read_archive_rows(
            "sale", sale_db_path, required=("sale" in req_biz)
        )

        # 2. Idempotently migrate legacy monolithic geo_master if legacy tables remain
        if geo_master.exists():
            migrate_legacy_geo_master(
                geo_master.db_path,
                internal_code_map_path=icm_store.db_path,
                share_db_path=sh_store.db_path,
            )
        geo_master.ensure_schema()

        districts = geo_master.list_districts()
        district_name_by_id = {d.district_id: d.name for d in districts}
        district_id_by_norm_name: dict[str, str] = {}
        for d in districts:
            district_id_by_norm_name[d.name] = d.district_id
            district_id_by_norm_name[_normalize_district_name(d.name)] = d.district_id

        communities = geo_master.list_communities()
        comm_by_key = {c.community_key: c for c in communities}
        comm_by_name_dist: dict[tuple[str, str], GeoCommunity] = {}
        comm_by_name: dict[str, GeoCommunity] = {}
        for c in communities:
            if c.lat is not None and c.lng is not None:
                if c.district_id:
                    comm_by_name_dist[(c.name, c.district_id)] = c
                comm_by_name.setdefault(c.name, c)

        subway_edges_by_comm = geo_master.get_all_subway_edges_by_community()
        vision_map, photo_vision_map, obs_map = _load_vision_maps(vision_db_path)

        biz_dropped: dict[str, Counter[str]] = {
            "rental": Counter(),
            "sale": Counter(),
        }
        eligible_counts: dict[str, int] = {"rental": 0, "sale": 0}
        profile_buckets: dict[str, dict[str, list[Any]]] = defaultdict(lambda: defaultdict(list))
        discovered_comms: dict[str, GeoCommunity] = {}
        interim_records: list[dict[str, Any]] = []
        filtered_fake_plan_count = 0

        def _resolve_community(
            resblock_id: str | None,
            cname: str,
            did: str | None,
            dname: str | None,
            biz_circle: str | None,
        ) -> tuple[str, GeoCommunity | None]:
            rid = str(resblock_id or "").strip()
            if rid and rid in comm_by_key:
                return rid, comm_by_key[rid]
            if did and (cname, did) in comm_by_name_dist:
                c = comm_by_name_dist[(cname, did)]
                return c.community_key, c
            if cname in comm_by_name and comm_by_name[cname].lat is not None:
                c = comm_by_name[cname]
                return c.community_key, c
            ckey = rid or f"name:{did or ''}:{cname}"
            if ckey in comm_by_key:
                existing_c = comm_by_key[ckey]
                if (did and not existing_c.district_id) or (biz_circle and not existing_c.biz_circle):
                    discovered_comms.setdefault(
                        ckey,
                        GeoCommunity(
                            community_key=ckey,
                            resblock_id=rid or existing_c.resblock_id,
                            name=cname,
                            district_id=did or existing_c.district_id,
                            district_name=dname or existing_c.district_name,
                            biz_circle=biz_circle or existing_c.biz_circle,
                            source=existing_c.source or "archive_etl",
                            updated_at=built_at,
                        ),
                    )
                return ckey, existing_c
            discovered_comms.setdefault(
                ckey,
                GeoCommunity(
                    community_key=ckey,
                    resblock_id=rid or None,
                    name=cname,
                    district_id=did,
                    district_name=dname,
                    biz_circle=biz_circle,
                    source="archive_etl",
                    updated_at=built_at,
                ),
            )
            return ckey, None

        # -- parse rental archive rows --------------------------------------
        eligible_pairs: list[tuple[str, str]] = []
        for row in rental_raw:
            raw_id = str(row["listing_id"])
            try:
                payload = json.loads(row["payload_json"])
            except Exception:
                biz_dropped["rental"]["invalid_json"] += 1
                continue
            if not isinstance(payload, dict):
                biz_dropped["rental"]["invalid_json"] += 1
                continue

            lst = payload.get("list") if isinstance(payload.get("list"), dict) else payload
            det = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}
            head = det.get("head") if isinstance(det.get("head"), dict) else {}
            del_status_text = (
                lst.get("del_status_desc")
                or lst.get("status_desc")
                or head.get("del_status_desc")
                or head.get("status_desc")
                or payload.get("del_status_text")
                or payload.get("status_text")
            )
            eligible, drop_reason = check_listing_publish_eligibility(
                "rental", payload, lst, det, head, del_status_text
            )
            if not eligible:
                biz_dropped["rental"][drop_reason or "ineligible_status"] += 1
                continue

            house_info = det.get("house_info") if isinstance(det.get("house_info"), dict) else {}
            prop = house_info.get("property_info") if isinstance(house_info.get("property_info"), dict) else {}
            prospect = det.get("prospect") if isinstance(det.get("prospect"), dict) else {}

            del_type = _as_int(row["del_type"] or lst.get("del_type"))
            is_trusteeship = 1 if del_type == 5 else 0

            price_num = _as_float(
                lst.get("monthly_rent_yuan")
                or head.get("monthly_rent_yuan")
                or head.get("guide_price_yuan")
            )
            if price_num is None or price_num <= 0:
                biz_dropped["rental"]["invalid_price"] += 1
                continue

            eligible_counts["rental"] += 1
            if manifest is not None:
                approved, pub_reason = manifest.check_listing(
                    "rental", raw_id, now=now_dt, active=True
                )
                if not approved:
                    biz_dropped["rental"][pub_reason or "publication_unapproved"] += 1
                    continue

            eligible_pairs.append(("rental", raw_id))
            area_sqm = _as_float(
                lst.get("area_sqm") or head.get("area_sqm") or head.get("area_number")
            )
            unit_price = round(price_num / area_sqm, 2) if (area_sqm and area_sqm > 0) else None

            cname = sanitize_public_text(
                row["community"] or lst.get("community") or lst.get("resblock_name") or head.get("resblock_name")
            ) or "未知小区"
            did = str(row["district_id"] or "").strip() or None
            raw_dname = prop.get("district") or head.get("district_name") or (district_name_by_id.get(did) if did else None)
            if not did and raw_dname:
                did = district_id_by_norm_name.get(_normalize_district_name(raw_dname))
            dname = district_name_by_id.get(did) if did else sanitize_public_text(raw_dname)
            biz_circle = sanitize_public_text(
                lst.get("biz_circle") or prop.get("biz_circle") or head.get("biz_circle")
            )

            ckey, geo_comm = _resolve_community(
                lst.get("resblock_id") or head.get("resblock_id"),
                cname,
                did,
                dname,
                biz_circle,
            )

            if prop:
                pb = profile_buckets[ckey]
                for pf_key, src_val in (
                    ("build_year", _as_int(prop.get("building_year"))),
                    ("build_type", sanitize_public_text(prop.get("building_type"))),
                    ("build_struct", sanitize_public_text(prop.get("building_structure"))),
                    ("tenement_fee", sanitize_public_text(prop.get("tenement_fee"))),
                    ("green_rate", _as_float(prop.get("green_rate"))),
                    ("cubage_rate", _as_float(prop.get("cubage_rate"))),
                    ("car_ratio", sanitize_public_text(prop.get("parking_ratio"))),
                    ("has_lift", sanitize_public_text(prop.get("elevator"))),
                    ("lift_house_ratio", sanitize_public_text(prop.get("ti_hu_ratio"))),
                    ("water_type", sanitize_public_text(prop.get("water_type"))),
                    ("electric_type", sanitize_public_text(prop.get("electric_type"))),
                    ("gas", sanitize_public_text(prop.get("gas"))),
                ):
                    if src_val is not None:
                        pb[pf_key].append(src_val)

            layout_text = sanitize_public_text(
                lst.get("layout") or head.get("layout") or head.get("house_type_desc")
            )
            pb_b, pb_h, pb_bath = _parse_layout_triplet(layout_text)
            bedrooms = _as_int(lst.get("bedroom_amount") or head.get("bedroom_amount"))
            if bedrooms is None:
                bedrooms = pb_b
            halls = _as_int(lst.get("hall_amount") or head.get("hall_amount"))
            if halls is None:
                halls = pb_h
            bathrooms = _as_int(lst.get("bathroom_amount") or head.get("bathroom_amount"))
            if bathrooms is None:
                bathrooms = pb_bath

            floor_band = normalize_floor_band(
                lst.get("floor_desc") or head.get("floor_desc") or head.get("floor_type")
            )
            total_floors = _as_int(
                lst.get("total_floors") or head.get("total_floors") or head.get("total_floor")
            )
            orientation = sanitize_public_text(lst.get("orientation") or head.get("orientation"))
            fitment = sanitize_public_text(
                lst.get("fitment_status_desc") or head.get("fitment_status_desc")
            )
            rent_mode = sanitize_public_text(lst.get("rent_mode_label") or head.get("rent_mode_label"))
            if not rent_mode and del_type == 5:
                tags = head.get("tags") or []
                if "合租" in tags:
                    rent_mode = "合租"
                elif "整租" in tags:
                    rent_mode = "整租"

            elev_str = prop.get("elevator") if prop else None
            has_elevator = 1 if elev_str == "有" else (0 if elev_str == "无" else None)
            build_year = _as_int(prop.get("building_year")) if prop else None
            listed_at = sanitize_public_text(lst.get("create_time") or row["first_seen_at"])

            vis = vision_map.get(("rent", raw_id))
            pvis = photo_vision_map.get(("rent", raw_id))
            obs = None
            if vis and vis.get("source_url"):
                obs_key = normalize_cdn_base_url(vis.get("source_url"))
                if obs_key:
                    obs = obs_map.get(obs_key)
            vfields, highlights, notices = _extract_vision_features(
                vis,
                pvis,
                obs,
                floor_band=floor_band,
                property_purpose=prop.get("property_purpose") if prop else None,
            )

            photo_groups: list[dict[str, str]] = []
            seen_base_urls: set[str] = set()

            def _append_photo(raw_u: Any, group_label: str | None) -> None:
                if not isinstance(raw_u, str) or not raw_u.strip():
                    return
                base = normalize_cdn_base_url(raw_u)
                if base is None:
                    biz_dropped["rental"]["blocked_image_host_count"] += 1
                    return
                if is_placeholder_floor_plan_url(base) or base in seen_base_urls:
                    return
                if manifest is not None and not manifest.is_image_approved(
                    "rental", raw_id, "gallery", base, now=now_dt, active=True
                ):
                    biz_dropped["rental"]["unapproved_image_count"] += 1
                    return
                thumb = format_cdn_url(base, variant="thumb", del_type=del_type)
                large = format_cdn_url(base, variant="large", del_type=del_type)
                if thumb and large:
                    seen_base_urls.add(base)
                    photo_groups.append(
                        {
                            "group": sanitize_room_label(group_label),
                            "thumb_url": thumb,
                            "large_url": large,
                        }
                    )

            raw_cover = lst.get("title_image_url") or head.get("title_image_url")
            if del_type == 5:
                for ph in head.get("prospects") or []:
                    if isinstance(ph, dict):
                        if ph.get("primary_flag") and not raw_cover:
                            raw_cover = ph.get("url")
                        _append_photo(ph.get("url"), ph.get("name"))
            else:
                for ph in prospect.get("photos") or []:
                    if isinstance(ph, dict):
                        _append_photo(ph.get("url"), ph.get("room_name"))

            if raw_cover:
                cover_base = _resolve_approved_image_base(
                    raw_cover,
                    biz_dropped["rental"],
                    biz_type="rental",
                    raw_listing_id=raw_id,
                    kind="cover",
                    manifest=manifest,
                    now=now_dt,
                    active=True,
                    reject_placeholder=True,
                )
            elif photo_groups:
                cand_base = normalize_cdn_base_url(photo_groups[0]["large_url"])
                if cand_base and (
                    manifest is None
                    or manifest.is_image_approved(
                        "rental", raw_id, "cover", cand_base, now=now_dt, active=True
                    )
                ):
                    cover_base = cand_base
                else:
                    cover_base = None
            else:
                cover_base = None

            cover_thumb = (
                format_cdn_url(cover_base, variant="thumb", del_type=del_type)
                if cover_base
                else None
            )
            cover_large = (
                format_cdn_url(cover_base, variant="large", del_type=del_type)
                if cover_base
                else None
            )
            if cover_base and not photo_groups and cover_thumb and cover_large:
                if manifest is None or manifest.is_image_approved(
                    "rental", raw_id, "gallery", cover_base, now=now_dt, active=True
                ):
                    photo_groups.append(
                        {"group": "封面", "thumb_url": cover_thumb, "large_url": cover_large}
                    )

            raw_fp = (
                prospect.get("floor_plan_url")
                or (head.get("house_type_images") or [None])[0]
                or lst.get("floor_plan_image_url")
            )
            floor_plan_url, is_fake_fp = _resolve_floor_plan_url(
                raw_fp,
                vfields,
                biz_dropped["rental"],
                biz_type="rental",
                raw_listing_id=raw_id,
                del_type=del_type,
                manifest=manifest,
                now=now_dt,
                active=True,
            )
            if is_fake_fp:
                filtered_fake_plan_count += 1

            edges = subway_edges_by_comm.get(ckey, [])
            nearest_edge = edges[0] if edges else None

            interim_records.append(
                {
                    "_pair": ("rental", raw_id),
                    "biz_type": "rental",
                    "del_type": del_type,
                    "rent_mode": rent_mode,
                    "is_trusteeship": is_trusteeship,
                    "community_key": ckey,
                    "community_name": cname,
                    "district_id": did,
                    "district_name": dname,
                    "biz_circle": biz_circle,
                    "lat": geo_comm.lat if geo_comm else None,
                    "lng": geo_comm.lng if geo_comm else None,
                    "nearest_subway_line": nearest_edge.line_name if nearest_edge else None,
                    "nearest_subway_station": nearest_edge.station_name if nearest_edge else None,
                    "nearest_subway_distance_m": nearest_edge.distance_m if nearest_edge else None,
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
                    "photos_json": json.dumps(photo_groups, ensure_ascii=False),
                    **vfields,
                    "vision_highlights_json": json.dumps(highlights, ensure_ascii=False),
                    "vision_notices_json": json.dumps(notices, ensure_ascii=False),
                }
            )

        # -- parse sale archive rows ----------------------------------------
        for row in sale_raw:
            raw_id = str(row["listing_id"])
            try:
                payload = json.loads(row["payload_json"])
            except Exception:
                biz_dropped["sale"]["invalid_json"] += 1
                continue
            if not isinstance(payload, dict):
                biz_dropped["sale"]["invalid_json"] += 1
                continue

            lst = payload.get("list") if isinstance(payload.get("list"), dict) else payload
            det = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}
            head = det.get("head") if isinstance(det.get("head"), dict) else {}
            del_status_text = (
                lst.get("del_status_desc")
                or lst.get("status_desc")
                or head.get("del_status_desc")
                or head.get("status_desc")
                or payload.get("del_status_text")
                or payload.get("status_text")
            )
            eligible, drop_reason = check_listing_publish_eligibility(
                "sale", payload, lst, det, head, del_status_text
            )
            if not eligible:
                biz_dropped["sale"][drop_reason or "ineligible_status"] += 1
                continue

            total_yuan = _as_float(lst.get("total_price_yuan") or head.get("latest_price_yuan"))
            price_wan = (
                round(total_yuan / 10000.0, 2)
                if total_yuan and total_yuan > 1000
                else _as_float(head.get("display_price"))
            )
            if price_wan is None or price_wan <= 0:
                biz_dropped["sale"]["invalid_price"] += 1
                continue

            eligible_counts["sale"] += 1
            if manifest is not None:
                approved, pub_reason = manifest.check_listing(
                    "sale", raw_id, now=now_dt, active=True
                )
                if not approved:
                    biz_dropped["sale"][pub_reason or "publication_unapproved"] += 1
                    continue

            eligible_pairs.append(("sale", raw_id))
            area_sqm = _as_float(lst.get("area_sqm") or head.get("area_sqm"))
            unit_price = _as_float(
                lst.get("unit_price_yuan_per_sqm") or head.get("unit_price_text")
            )
            if unit_price is None and area_sqm and area_sqm > 0:
                unit_price = round(price_wan * 10000.0 / area_sqm, 2)

            cname = sanitize_public_text(
                row["community"] or lst.get("community") or head.get("display_name")
            ) or "未知小区"
            did = str(row["district_id"] or "").strip() or None
            raw_dname = head.get("district_name") or (district_name_by_id.get(did) if did else None)
            if not did and raw_dname:
                did = district_id_by_norm_name.get(_normalize_district_name(raw_dname))
            dname = district_name_by_id.get(did) if did else sanitize_public_text(raw_dname)
            biz_circle = sanitize_public_text(lst.get("biz_circle") or head.get("biz_circle"))

            ckey, geo_comm = _resolve_community(
                lst.get("community_id") or head.get("resblock_id"),
                cname,
                did,
                dname,
                biz_circle,
            )

            if head:
                pb = profile_buckets[ckey]
                for pf_key, src_val in (
                    ("build_year", _as_int(head.get("build_year"))),
                    ("build_type", sanitize_public_text(head.get("build_type"))),
                    ("build_struct", sanitize_public_text(head.get("build_struct"))),
                    ("tenement_fee", sanitize_public_text(head.get("tenement_fee"))),
                    ("car_ratio", sanitize_public_text(head.get("car_ratio"))),
                    ("has_lift", sanitize_public_text(head.get("has_lift"))),
                    ("lift_house_ratio", sanitize_public_text(head.get("lift_house_ratio"))),
                    ("water_type", sanitize_public_text(head.get("water_type"))),
                    ("electric_type", sanitize_public_text(head.get("electric_type"))),
                    ("gas", sanitize_public_text(head.get("has_gas"))),
                    ("school_info", sanitize_public_text(head.get("school_info"))),
                ):
                    if src_val is not None:
                        pb[pf_key].append(src_val)

            layout_text = sanitize_public_text(lst.get("layout"))
            pb_b, pb_h, pb_bath = _parse_layout_triplet(layout_text)
            bedrooms = _as_int(head.get("bedroom_amount")) if head.get("bedroom_amount") is not None else pb_b
            halls = _as_int(head.get("parlor_amount")) if head.get("parlor_amount") is not None else pb_h
            bathrooms = _as_int(head.get("toilet_amount")) if head.get("toilet_amount") is not None else pb_bath
            if not layout_text and bedrooms is not None:
                layout_text = f"{bedrooms}室{halls or 0}厅{bathrooms or 0}卫"

            raw_floor = lst.get("floor_desc") or lst.get("floor_type") or head.get("display_floor")
            floor_band = normalize_floor_band(raw_floor)
            total_floors = None
            if isinstance(raw_floor, str) and "/" in raw_floor:
                total_floors = _as_int(raw_floor.split("/")[-1])

            orientation = sanitize_public_text(lst.get("orientation") or head.get("orientation"))
            elev_str = head.get("has_lift")
            has_elevator = 1 if elev_str == "有" else (0 if elev_str == "无" else None)
            build_year = _as_int(head.get("build_year"))
            listed_at = sanitize_public_text(lst.get("create_time") or row["first_seen_at"])

            vis = vision_map.get(("sale", raw_id))
            pvis = photo_vision_map.get(("sale", raw_id))
            obs = None
            if vis and vis.get("source_url"):
                obs_key = normalize_cdn_base_url(vis.get("source_url"))
                if obs_key:
                    obs = obs_map.get(obs_key)
            vfields, highlights, notices = _extract_vision_features(
                vis,
                pvis,
                obs,
                floor_band=floor_band,
                property_purpose=lst.get("stat_function") or head.get("house_usage"),
            )

            raw_cover = lst.get("surface_image_url")
            cover_base = _resolve_approved_image_base(
                raw_cover,
                biz_dropped["sale"],
                biz_type="sale",
                raw_listing_id=raw_id,
                kind="cover",
                manifest=manifest,
                now=now_dt,
                active=True,
                reject_placeholder=True,
            )
            cover_thumb = (
                format_cdn_url(cover_base, variant="thumb", del_type=1)
                if cover_base
                else None
            )
            cover_large = (
                format_cdn_url(cover_base, variant="large", del_type=1)
                if cover_base
                else None
            )
            photo_groups: list[dict[str, str]] = []
            seen_sale_base_urls: set[str] = set()
            if cover_base and cover_thumb and cover_large:
                if manifest is None or manifest.is_image_approved(
                    "sale", raw_id, "gallery", cover_base, now=now_dt, active=True
                ):
                    seen_sale_base_urls.add(cover_base)
                    photo_groups.append(
                        {"group": "封面", "thumb_url": cover_thumb, "large_url": cover_large}
                    )
            owner_rec = det.get("owner_recommend") if isinstance(det.get("owner_recommend"), dict) else {}
            for pu in owner_rec.get("picture_urls") or []:
                g_base = _resolve_approved_image_base(
                    pu,
                    biz_dropped["sale"],
                    biz_type="sale",
                    raw_listing_id=raw_id,
                    kind="gallery",
                    manifest=manifest,
                    now=now_dt,
                    active=True,
                    reject_placeholder=True,
                )
                if not g_base or g_base in seen_sale_base_urls:
                    continue
                t_u = format_cdn_url(g_base, variant="thumb", del_type=1)
                l_u = format_cdn_url(g_base, variant="large", del_type=1)
                if t_u and l_u:
                    seen_sale_base_urls.add(g_base)
                    photo_groups.append({"group": "实勘", "thumb_url": t_u, "large_url": l_u})

            raw_fp = lst.get("floor_plan_image_url")
            floor_plan_url, is_fake_fp = _resolve_floor_plan_url(
                raw_fp,
                vfields,
                biz_dropped["sale"],
                biz_type="sale",
                raw_listing_id=raw_id,
                del_type=1,
                manifest=manifest,
                now=now_dt,
                active=True,
            )
            if is_fake_fp:
                filtered_fake_plan_count += 1

            edges = subway_edges_by_comm.get(ckey, [])
            nearest_edge = edges[0] if edges else None

            interim_records.append(
                {
                    "_pair": ("sale", raw_id),
                    "biz_type": "sale",
                    "del_type": _as_int(row["del_type"] or lst.get("del_type") or 1),
                    "rent_mode": None,
                    "is_trusteeship": 0,
                    "community_key": ckey,
                    "community_name": cname,
                    "district_id": did,
                    "district_name": dname,
                    "biz_circle": biz_circle,
                    "lat": geo_comm.lat if geo_comm else None,
                    "lng": geo_comm.lng if geo_comm else None,
                    "nearest_subway_line": nearest_edge.line_name if nearest_edge else None,
                    "nearest_subway_station": nearest_edge.station_name if nearest_edge else None,
                    "nearest_subway_distance_m": nearest_edge.distance_m if nearest_edge else None,
                    "price_num": price_wan,
                    "unit_price": unit_price,
                    "area_sqm": area_sqm,
                    "bedrooms": bedrooms,
                    "halls": halls,
                    "bathrooms": bathrooms,
                    "layout_text": layout_text,
                    "orientation": orientation,
                    "floor_band": floor_band,
                    "total_floors": total_floors,
                    "fitment": None,
                    "has_elevator": has_elevator,
                    "build_year": build_year,
                    "listed_at": listed_at,
                    "cover_thumb_url": cover_thumb,
                    "cover_large_url": cover_large,
                    "floor_plan_url": floor_plan_url,
                    "photos_json": json.dumps(photo_groups, ensure_ascii=False),
                    **vfields,
                    "vision_highlights_json": json.dumps(highlights, ensure_ascii=False),
                    "vision_notices_json": json.dumps(notices, ensure_ascii=False),
                }
            )

        # 3. Drop-ratio / zero-publish guardrail against previous valid index
        new_counts = {
            "rental": sum(1 for r in interim_records if r["biz_type"] == "rental"),
            "sale": sum(1 for r in interim_records if r["biz_type"] == "sale"),
        }
        prev_counts = _read_existing_index_biz_counts(output_db_path)
        if not allow_drop_override:
            for biz in req_biz:
                prev_cnt = prev_counts.get(biz, 0)
                new_cnt = new_counts.get(biz, 0)
                if prev_cnt < 10:
                    continue
                if manifest is not None:
                    # Authorized revocations/unapprovals in the publication manifest must take
                    # effect in the next snapshot rather than being kept public by the old
                    # inventory drop-ratio guardrail. Abort only when eligible archive rows
                    # themselves drop sharply relative to min(prev_cnt, manifest_approved).
                    eligible_cnt = eligible_counts.get(biz, 0)
                    if biz in manifest.all_active_biz_types:
                        manifest_approved_cnt = new_counts.get(biz, 0)
                        target_baseline = prev_cnt
                    else:
                        manifest_approved_cnt = manifest_approved_counts.get(biz, 0)
                        target_baseline = min(prev_cnt, manifest_approved_cnt)
                    if target_baseline >= 10:
                        min_allowed = target_baseline * (1.0 - max_drop_ratio)
                        if eligible_cnt == 0 or eligible_cnt < min_allowed:
                            raise IndexPublishAbortedError(
                                f"Aborted index publish for required business '{biz}': "
                                f"previous={prev_cnt}, eligible_source={eligible_cnt}, "
                                f"manifest_approved={manifest_approved_cnt}, new={new_cnt}, "
                                f"min_allowed={min_allowed:.1f}"
                            )
                    elif target_baseline > 0 and eligible_cnt == 0:
                        raise IndexPublishAbortedError(
                            f"Aborted index publish for required business '{biz}': "
                            f"previous={prev_cnt}, eligible_source=0, "
                            f"manifest_approved={manifest_approved_cnt}, new={new_cnt}"
                        )
                else:
                    min_allowed = prev_cnt * (1.0 - max_drop_ratio)
                    if new_cnt == 0 or new_cnt < min_allowed:
                        raise IndexPublishAbortedError(
                            f"Aborted index publish for required business '{biz}': "
                            f"previous={prev_cnt}, new={new_cnt}, min_allowed={min_allowed:.1f}"
                        )

        # 4. Allocate/resolve public codes strictly inside InternalCodeMapStore
        code_map = icm_store.ensure_public_codes(eligible_pairs, now=now_dt)

        # Persist discovered communities & aggregated profiles into geo_master
        if discovered_comms:
            geo_master.upsert_communities(list(discovered_comms.values()), now=now_dt)

        profiles_to_save: list[CommunityProfile] = []
        for ckey, pb in profile_buckets.items():
            profiles_to_save.append(
                CommunityProfile(
                    community_key=ckey,
                    build_year=_mode_value(pb["build_year"]),
                    build_type=_mode_value(pb["build_type"]),
                    build_struct=_mode_value(pb["build_struct"]),
                    building_cnt=_mode_value(pb["building_cnt"]),
                    tenement_fee=_mode_value(pb["tenement_fee"]),
                    green_rate=_mode_value(pb["green_rate"]),
                    cubage_rate=_mode_value(pb["cubage_rate"]),
                    car_ratio=_mode_value(pb["car_ratio"]),
                    has_lift=_mode_value(pb["has_lift"]),
                    lift_house_ratio=_mode_value(pb["lift_house_ratio"]),
                    water_type=_mode_value(pb["water_type"]),
                    electric_type=_mode_value(pb["electric_type"]),
                    gas=_mode_value(pb["gas"]),
                    school_info=_mode_value(pb["school_info"]),
                    source="archive_aggregated",
                    updated_at=built_at,
                )
            )
        profiles_updated = geo_master.upsert_community_profiles(profiles_to_save, now=now_dt)

        # Compute community_price_stats (biz_type, community_key, bedrooms)
        price_groups: dict[tuple[str, str, int], list[float]] = defaultdict(list)
        for rec in interim_records:
            if rec["community_key"] and rec["bedrooms"] is not None:
                price_groups[(rec["biz_type"], rec["community_key"], int(rec["bedrooms"]))].append(
                    float(rec["price_num"])
                )

        stats_list: list[CommunityPriceStats] = []
        p50_map: dict[tuple[str, str, int], float] = {}
        for (btype, ckey, beds), vals in price_groups.items():
            svals = sorted(vals)
            p25 = _percentile(svals, 0.25)
            p50 = _percentile(svals, 0.50)
            p75 = _percentile(svals, 0.75)
            stats_list.append(
                CommunityPriceStats(
                    biz_type=btype,
                    community_key=ckey,
                    bedrooms=beds,
                    sample_count=len(svals),
                    p25=p25,
                    p50=p50,
                    p75=p75,
                )
            )
            p50_map[(btype, ckey, beds)] = p50

        listings: list[PublicListingRecord] = []
        comm_agg: dict[str, dict[str, Any]] = {}
        rental_count = 0
        sale_count = 0
        geo_located_count = 0
        biz_geo_located: dict[str, int] = {"rental": 0, "sale": 0}

        for rec in interim_records:
            pair = rec.pop("_pair")
            public_code = code_map[pair]
            btype = rec["biz_type"]
            if btype == "rental":
                rental_count += 1
            else:
                sale_count += 1
            if rec["lat"] is not None and rec["lng"] is not None:
                geo_located_count += 1
                biz_geo_located[btype] = biz_geo_located.get(btype, 0) + 1

            pct_diff: float | None = None
            if rec["community_key"] and rec["bedrooms"] is not None:
                p50 = p50_map.get((btype, rec["community_key"], int(rec["bedrooms"])))
                if p50 and p50 > 0:
                    pct_diff = round((float(rec["price_num"]) - p50) / p50 * 100.0, 2)

            listings.append(
                PublicListingRecord(public_code=public_code, price_vs_community_pct=pct_diff, **rec)
            )

            ckey = rec["community_key"]
            if ckey:
                ca = comm_agg.setdefault(
                    ckey,
                    {
                        "community_key": ckey,
                        "community_name": rec["community_name"],
                        "alias": sanitize_public_text(comm_by_key[ckey].alias) if ckey in comm_by_key else None,
                        "district_id": rec["district_id"],
                        "district_name": rec["district_name"],
                        "biz_circle": rec["biz_circle"],
                        "lat": rec["lat"],
                        "lng": rec["lng"],
                        "rental_prices": [],
                        "sale_prices": [],
                    },
                )
                if btype == "rental":
                    ca["rental_prices"].append(float(rec["price_num"]))
                else:
                    ca["sale_prices"].append(float(rec["price_num"]))

        for ckey, gc in comm_by_key.items():
            if gc.lat is not None and gc.lng is not None and ckey not in comm_agg:
                comm_agg[ckey] = {
                    "community_key": ckey,
                    "community_name": sanitize_public_text(gc.name) or gc.name,
                    "alias": sanitize_public_text(gc.alias),
                    "district_id": gc.district_id,
                    "district_name": sanitize_public_text(gc.district_name),
                    "biz_circle": sanitize_public_text(gc.biz_circle),
                    "lat": gc.lat,
                    "lng": gc.lng,
                    "rental_prices": [],
                    "sale_prices": [],
                }

        community_rows: list[dict[str, Any]] = []
        fts_rows: list[tuple[Any, ...]] = []
        geo_comm_count = 0

        for ckey, ca in comm_agg.items():
            rp = sorted(ca["rental_prices"])
            sp = sorted(ca["sale_prices"])
            if ca["lat"] is not None and ca["lng"] is not None:
                geo_comm_count += 1
            community_rows.append(
                {
                    "community_key": ckey,
                    "community_name": ca["community_name"],
                    "alias": ca["alias"],
                    "district_id": ca["district_id"],
                    "district_name": ca["district_name"],
                    "biz_circle": ca["biz_circle"],
                    "lat": ca["lat"],
                    "lng": ca["lng"],
                    "rental_count": len(rp),
                    "rental_avg_price": round(sum(rp) / len(rp), 2) if rp else None,
                    "rental_median_price": _percentile(rp, 0.50) if rp else None,
                    "sale_count": len(sp),
                    "sale_avg_price": round(sum(sp) / len(sp), 2) if sp else None,
                    "sale_median_price": _percentile(sp, 0.50) if sp else None,
                }
            )
            subtitle = " · ".join(
                p for p in (ca["district_name"], ca["biz_circle"], ca["alias"]) if p
            )
            tokens = make_search_tokens(
                ca["community_name"], ca["alias"], ca["biz_circle"], ca["district_name"]
            )
            if rp or sp or ca["lat"] is not None:
                fts_rows.append(
                    (
                        "community",
                        ckey,
                        "rental" if rp and not sp else ("sale" if sp and not rp else "all"),
                        ca["community_name"],
                        subtitle,
                        tokens,
                        ca["lat"],
                        ca["lng"],
                        ca["district_id"] or "",
                        ca["district_name"] or "",
                        ca["biz_circle"] or "",
                        len(rp) + len(sp),
                    )
                )

        for d in districts:
            fts_rows.append(
                (
                    "district",
                    d.district_id,
                    "all",
                    d.name,
                    "行政区",
                    make_search_tokens(d.name),
                    d.center_lat,
                    d.center_lng,
                    d.district_id,
                    d.name,
                    "",
                    0,
                )
            )
        for b in geo_master.list_bizcircles():
            dname = district_name_by_id.get(b.district_id or "", "")
            fts_rows.append(
                (
                    "bizcircle",
                    b.bizcircle_id,
                    "all",
                    b.name,
                    f"{dname} · 商圈" if dname else "商圈",
                    make_search_tokens(b.name, dname),
                    b.center_lat,
                    b.center_lng,
                    b.district_id or "",
                    dname,
                    b.name,
                    0,
                )
            )
        seen_stations: set[tuple[str, float, float]] = set()
        line_name_map = {l.line_id: l.name for l in geo_master.list_subway_lines()}
        for st in geo_master.list_subway_stations():
            pkey = (st.name, round(st.lat, 4), round(st.lng, 4))
            if pkey in seen_stations:
                continue
            seen_stations.add(pkey)
            lname = line_name_map.get(st.line_id, "")
            fts_rows.append(
                (
                    "subway_station",
                    st.station_id,
                    "all",
                    st.name,
                    f"地铁站 · {lname}" if lname else "地铁站",
                    make_search_tokens(st.name, lname),
                    st.lat,
                    st.lng,
                    "",
                    "",
                    "",
                    0,
                )
            )
        for poi in sh_store.list_positive_pois():
            ptitle = sanitize_public_text(str(poi.get("title") or poi.get("name") or "").strip())
            if not ptitle:
                continue
            psub = sanitize_public_text(str(poi.get("subtitle") or "地标")) or "地标"
            fts_rows.append(
                (
                    "poi",
                    str(poi.get("item_id") or ptitle),
                    "all",
                    ptitle,
                    psub,
                    make_search_tokens(ptitle, psub),
                    poi.get("lat"),
                    poi.get("lng"),
                    poi.get("district_id") or "",
                    sanitize_public_text(poi.get("district_name")) or "",
                    sanitize_public_text(poi.get("biz_circle")) or "",
                    0,
                )
            )

        total_count = rental_count + sale_count
        geo_coverage_pct = round(
            (geo_located_count / total_count * 100.0) if total_count > 0 else 0.0, 2
        )

        effective_approved_counts = (
            {
                "rental": rental_count if "rental" in manifest.all_active_biz_types else manifest_approved_counts["rental"],
                "sale": sale_count if "sale" in manifest.all_active_biz_types else manifest_approved_counts["sale"],
            }
            if manifest is not None
            else {"rental": 0, "sale": 0}
        )
        businesses_stats = {
            "rental": {
                "active_source_count": len(rental_raw),
                "eligible_source_count": eligible_counts["rental"],
                "manifest_approved_count": effective_approved_counts["rental"] if manifest is not None else None,
                "all_active_scope": bool(manifest is not None and "rental" in manifest.all_active_biz_types),
                "published_count": rental_count,
                "geo_located_count": biz_geo_located["rental"],
                "geo_coverage_pct": round(
                    (biz_geo_located["rental"] / rental_count * 100.0) if rental_count > 0 else 0.0,
                    2,
                ),
                "dropped_reasons": dict(sorted(biz_dropped["rental"].items())),
            },
            "sale": {
                "active_source_count": len(sale_raw),
                "eligible_source_count": eligible_counts["sale"],
                "manifest_approved_count": effective_approved_counts["sale"] if manifest is not None else None,
                "all_active_scope": bool(manifest is not None and "sale" in manifest.all_active_biz_types),
                "published_count": sale_count,
                "geo_located_count": biz_geo_located["sale"],
                "geo_coverage_pct": round(
                    (biz_geo_located["sale"] / sale_count * 100.0) if sale_count > 0 else 0.0,
                    2,
                ),
                "dropped_reasons": dict(sorted(biz_dropped["sale"].items())),
            },
        }
        agg_dropped: Counter[str] = Counter()
        for cnt_map in biz_dropped.values():
            agg_dropped.update(cnt_map)
        dropped_reasons = dict(sorted(agg_dropped.items()))

        publishable = manifest is not None
        publication_mode = "manifest_enforced" if manifest is not None else "unapproved_diagnostic"
        manifest_version = manifest.version if manifest is not None else None
        manifest_updated_at = manifest.updated_at if manifest is not None else None

        meta = {
            "built_at": built_at,
            "rental_count": str(rental_count),
            "sale_count": str(sale_count),
            "total_count": str(total_count),
            "rental_active_source_count": str(len(rental_raw)),
            "sale_active_source_count": str(len(sale_raw)),
            "filtered_fake_plan_count": str(filtered_fake_plan_count),
            "geo_located_count": str(geo_located_count),
            "geo_coverage_pct": str(geo_coverage_pct),
            "community_count": str(len(community_rows)),
            "geo_community_count": str(geo_comm_count),
            "required_businesses": ",".join(req_biz),
            "businesses_stats_json": json.dumps(businesses_stats, ensure_ascii=False),
            "dropped_reasons_json": json.dumps(dropped_reasons, ensure_ascii=False),
            "publishable": "true" if publishable else "false",
            "publication_mode": publication_mode,
            "publication_manifest_available": "true" if publishable else "false",
            "publication_manifest_version": str(manifest_version) if manifest_version is not None else "",
            "publication_manifest_updated_at": manifest_updated_at or "",
            "publication_all_active_biz_types": ",".join(sorted(manifest.all_active_biz_types)) if manifest is not None else "",
            "publication_approved_rental_count": str(effective_approved_counts["rental"]) if publishable else "0",
            "publication_approved_sale_count": str(effective_approved_counts["sale"]) if publishable else "0",
            "schema_version": "1.1",
        }

        write_public_map_index_atomic(
            output_db_path,
            listings=listings,
            community_rows=community_rows,
            price_stats=stats_list,
            fts_rows=fts_rows,
            meta=meta,
        )

        return BuildIndexReport(
            rental_count=rental_count,
            sale_count=sale_count,
            total_count=total_count,
            filtered_fake_plan_count=filtered_fake_plan_count,
            geo_located_count=geo_located_count,
            geo_coverage_pct=geo_coverage_pct,
            community_count=len(community_rows),
            geo_community_count=geo_comm_count,
            profiles_updated=profiles_updated,
            built_at=built_at,
            businesses=businesses_stats,
            dropped_reasons=dropped_reasons,
            publishable=publishable,
            publication_mode=publication_mode,
            publication_manifest_version=manifest_version,
            publication_manifest_updated_at=manifest_updated_at,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build public_map_index.sqlite3 from read-only local archives")
    parser.add_argument("--geo-master-db", default=None, help="Override CMF_GEO_MASTER_DB_PATH")
    parser.add_argument("--internal-code-map-db", default=None, help="Override CMF_INTERNAL_CODE_MAP_DB_PATH")
    parser.add_argument("--share-db", default=None, help="Override CMF_SHARE_DB_PATH")
    parser.add_argument("--rental-db", default=None, help="Override CMF_RENTAL_ARCHIVE_DB_PATH")
    parser.add_argument("--sale-db", default=None, help="Override CMF_SALE_ARCHIVE_DB_PATH")
    parser.add_argument("--vision-db", default=None, help="Override CMF_VISION_ARCHIVE_DB_PATH")
    parser.add_argument("--publication-file", default=None, help="Override CMF_PUBLICATION_FILE (fail-closed)")
    parser.add_argument("--output-db", default=None, help="Override CMF_PUBLIC_INDEX_DB_PATH")
    parser.add_argument(
        "--require-businesses",
        default=None,
        help="Comma-separated required businesses (default CMF_REQUIRED_BUSINESSES or 'rental')",
    )
    parser.add_argument(
        "--max-drop-ratio",
        type=float,
        default=0.5,
        help="Max allowed drop ratio vs previous index when previous >= 10",
    )
    parser.add_argument(
        "--allow-drop-override",
        action="store_true",
        help="Allow overwriting existing index even if count drops below 1 - max_drop_ratio",
    )
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    geo_master = GeoMasterStore(args.geo_master_db or settings.geo_master_db_path)
    req_biz = (
        tuple(part.strip().lower() for part in args.require_businesses.split(",") if part.strip())
        if args.require_businesses is not None
        else settings.required_businesses
    )
    pub_file = (
        args.publication_file
        if args.publication_file is not None
        else settings.publication_file_path
    ) or None
    try:
        report = build_public_map_index(
            geo_master,
            rental_db_path=(args.rental_db if args.rental_db is not None else settings.rental_archive_db_path) or None,
            sale_db_path=(args.sale_db if args.sale_db is not None else settings.sale_archive_db_path) or None,
            vision_db_path=(args.vision_db if args.vision_db is not None else settings.vision_archive_db_path) or None,
            output_db_path=args.output_db or settings.public_index_db_path,
            internal_code_map_db_path=args.internal_code_map_db or settings.internal_code_map_db_path,
            share_db_path=args.share_db or settings.share_db_path,
            publication_file_path=pub_file,
            require_publication_manifest=True,
            required_businesses=req_biz,
            max_drop_ratio=args.max_drop_ratio,
            allow_drop_override=args.allow_drop_override,
        )
    except IndexBuildLockedError as exc:
        print(f"[INDEX_BUILD_LOCKED] {exc}", file=sys.stderr)
        return 49
    except (
        IndexSourceError,
        IndexPublishAbortedError,
        SanitizationGateError,
        PublicationManifestError,
    ) as exc:
        print(f"[INDEX_BUILD_ABORTED] {exc}", file=sys.stderr)
        return 2

    print(json.dumps(report.__dict__, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
