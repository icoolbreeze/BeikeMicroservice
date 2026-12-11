"""Read-only derived map index store (R-Tree + FTS5 + cross-process lock + atomic swap)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.domain.geo import (
    haversine_meters,
    point_in_any_polygon,
    zoom_to_group_level,
)
from app.domain.models import (
    CommunityPriceStats,
    LatLng,
    MapBounds,
    PublicListingRecord,
)
from app.domain.sanitize import assert_publish_payload_clean

_INDEX_SCHEMA = """
CREATE TABLE public_listings (
    public_code TEXT PRIMARY KEY,
    biz_type TEXT NOT NULL,
    del_type INTEGER,
    rent_mode TEXT,
    is_trusteeship INTEGER NOT NULL DEFAULT 0,
    community_key TEXT,
    community_name TEXT NOT NULL,
    district_id TEXT,
    district_name TEXT,
    biz_circle TEXT,
    lat REAL,
    lng REAL,
    nearest_subway_line TEXT,
    nearest_subway_station TEXT,
    nearest_subway_distance_m INTEGER,
    price_num REAL NOT NULL,
    unit_price REAL,
    area_sqm REAL,
    bedrooms INTEGER,
    halls INTEGER,
    bathrooms INTEGER,
    layout_text TEXT,
    orientation TEXT,
    floor_band TEXT,
    total_floors INTEGER,
    fitment TEXT,
    has_elevator INTEGER,
    build_year INTEGER,
    listed_at TEXT,
    cover_thumb_url TEXT,
    cover_large_url TEXT,
    floor_plan_url TEXT,
    photos_json TEXT NOT NULL DEFAULT '[]',
    has_balcony INTEGER,
    balcony_count INTEGER,
    has_garden INTEGER,
    garden_position TEXT,
    has_terrace INTEGER,
    has_study INTEGER,
    has_walk_in_closet INTEGER,
    has_open_kitchen INTEGER,
    is_duplex INTEGER,
    is_photo_not_plan INTEGER,
    toilet_type TEXT,
    has_smart_toilet INTEGER,
    has_wet_dry_separation INTEGER,
    has_bright_bathroom INTEGER,
    has_bright_kitchen INTEGER,
    decoration_level TEXT,
    lighting TEXT,
    has_washing_machine INTEGER,
    has_fridge INTEGER,
    has_floor_to_ceiling_window INTEGER,
    vision_highlights_json TEXT NOT NULL DEFAULT '[]',
    vision_notices_json TEXT NOT NULL DEFAULT '[]',
    price_vs_community_pct REAL
);

CREATE INDEX idx_pl_biz_district_price ON public_listings(biz_type, district_id, price_num);
CREATE INDEX idx_pl_biz_community_price ON public_listings(biz_type, community_key, price_num);
CREATE INDEX idx_pl_biz_bedrooms_price ON public_listings(biz_type, bedrooms, price_num);
CREATE INDEX idx_pl_biz_lat_lng ON public_listings(biz_type, lat, lng);
CREATE INDEX idx_pl_biz_trusteeship ON public_listings(biz_type, is_trusteeship, price_num);
CREATE INDEX idx_pl_biz_vision_flags ON public_listings(
    biz_type, has_balcony, has_terrace, has_garden, has_study, is_photo_not_plan
);
CREATE INDEX idx_pl_biz_value ON public_listings(biz_type, price_vs_community_pct, price_num);

CREATE TABLE community_index_map (
    rtree_id INTEGER PRIMARY KEY,
    community_key TEXT UNIQUE NOT NULL,
    community_name TEXT NOT NULL,
    alias TEXT,
    district_id TEXT,
    district_name TEXT,
    biz_circle TEXT,
    lat REAL,
    lng REAL,
    rental_count INTEGER NOT NULL DEFAULT 0,
    rental_avg_price REAL,
    rental_median_price REAL,
    sale_count INTEGER NOT NULL DEFAULT 0,
    sale_avg_price REAL,
    sale_median_price REAL
);
CREATE INDEX idx_cim_district_biz ON community_index_map(district_id, biz_circle);

CREATE VIRTUAL TABLE geo_communities_rtree USING rtree(
    id, min_lng, max_lng, min_lat, max_lat
);

CREATE VIRTUAL TABLE public_listings_fts USING fts5(
    item_type UNINDEXED,
    item_id UNINDEXED,
    biz_type UNINDEXED,
    title,
    subtitle,
    search_tokens,
    lat UNINDEXED,
    lng UNINDEXED,
    district_id UNINDEXED,
    district_name UNINDEXED,
    biz_circle UNINDEXED,
    listing_count UNINDEXED,
    tokenize='unicode61'
);

CREATE TABLE community_price_stats (
    biz_type TEXT NOT NULL,
    community_key TEXT NOT NULL,
    bedrooms INTEGER NOT NULL,
    sample_count INTEGER NOT NULL,
    p25 REAL NOT NULL,
    p50 REAL NOT NULL,
    p75 REAL NOT NULL,
    PRIMARY KEY (biz_type, community_key, bedrooms)
);

CREATE TABLE index_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ALNUM_RUN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)


class IndexBuildLockedError(RuntimeError):
    """Raised when `<output>.build.lock` is already held by another builder process."""


_INPROC_LOCKS_GUARD = threading.Lock()
_INPROC_LOCKS: dict[str, threading.Lock] = {}


def _get_inproc_lock(lock_key: str) -> threading.Lock:
    with _INPROC_LOCKS_GUARD:
        lk = _INPROC_LOCKS.get(lock_key)
        if lk is None:
            lk = threading.Lock()
            _INPROC_LOCKS[lock_key] = lk
        return lk


@contextmanager
def build_process_lock(output_db_path: str | Path) -> Iterator[Path]:
    """Acquire non-blocking cross-process exclusive lock at `<output_db_path>.build.lock`."""
    target = Path(output_db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = Path(f"{target}.build.lock")
    thread_lock = _get_inproc_lock(str(lock_path.resolve()))
    if not thread_lock.acquire(blocking=False):
        raise IndexBuildLockedError(f"Index build lock already held in-process: {lock_path}")

    fd: int | None = None
    locked_os = False
    try:
        flags = os.O_CREAT | os.O_RDWR
        fd = os.open(str(lock_path), flags, 0o644)
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise IndexBuildLockedError(
                    f"Index build lock already held: {lock_path}"
                ) from exc
            locked_os = True
        else:
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise IndexBuildLockedError(
                    f"Index build lock already held: {lock_path}"
                ) from exc
            locked_os = True

        yield lock_path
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
        thread_lock.release()


def make_search_tokens(*texts: str | None) -> str:
    """Build space-separated CJK bigrams/trigrams + alphanumeric tokens for FTS5."""
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        tok = tok.strip().lower()
        if tok and tok not in seen:
            seen.add(tok)
            tokens.append(tok)

    for text in texts:
        if not text:
            continue
        cleaned = str(text).strip().lower()
        _add(cleaned)
        for run in _CJK_RUN_RE.findall(cleaned):
            _add(run)
            n = len(run)
            if n == 1:
                _add(run)
            else:
                for i in range(n - 1):
                    _add(run[i : i + 2])
                for i in range(n - 2):
                    _add(run[i : i + 3])
        for run in _ALNUM_RUN_RE.findall(cleaned):
            _add(run)
    return " ".join(tokens)


def build_fts_match_expr(query: str) -> str | None:
    """Build a safe FTS5 MATCH expression for mixed CJK/alphanumeric queries."""
    cleaned = query.strip().lower()
    if not cleaned:
        return None
    parts: list[str] = []
    for run in _CJK_RUN_RE.findall(cleaned):
        if len(run) == 1:
            return None  # single CJK char falls back to fast LIKE scan
        if len(run) == 2:
            parts.append(f'"{run}"')
        else:
            for i in range(len(run) - 1):
                parts.append(f'"{run[i : i + 2]}"')
    for run in _ALNUM_RUN_RE.findall(cleaned):
        safe = run.replace('"', "")
        if safe:
            parts.append(f'"{safe}"*')
    if not parts:
        return None
    dedup = list(dict.fromkeys(parts))
    return " AND ".join(dedup)


def write_public_map_index_atomic(
    target_path: str | Path,
    *,
    listings: Sequence[PublicListingRecord],
    community_rows: Sequence[dict[str, Any]],
    price_stats: Sequence[CommunityPriceStats],
    fts_rows: Sequence[tuple[Any, ...]],
    meta: Mapping[str, str],
) -> None:
    """Build public_map_index.sqlite3 into unique `.tmp`, run redline gate, verify, and `os.replace`."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    for leftover in (tmp_path, Path(str(tmp_path) + "-wal"), Path(str(tmp_path) + "-shm")):
        if leftover.exists():
            leftover.unlink()

    conn = sqlite3.connect(str(tmp_path), timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_INDEX_SCHEMA)

        # Blocking pre-publish sanitization gate before finalizing temp DB
        assert_publish_payload_clean(listings, community_rows, fts_rows)

        conn.executemany(
            """
            INSERT INTO public_listings (
                public_code, biz_type, del_type, rent_mode, is_trusteeship,
                community_key, community_name, district_id, district_name, biz_circle,
                lat, lng, nearest_subway_line, nearest_subway_station, nearest_subway_distance_m,
                price_num, unit_price, area_sqm, bedrooms, halls, bathrooms, layout_text,
                orientation, floor_band, total_floors, fitment, has_elevator, build_year, listed_at,
                cover_thumb_url, cover_large_url, floor_plan_url, photos_json,
                has_balcony, balcony_count, has_garden, garden_position, has_terrace,
                has_study, has_walk_in_closet, has_open_kitchen, is_duplex, is_photo_not_plan,
                toilet_type, has_smart_toilet, has_wet_dry_separation, has_bright_bathroom,
                has_bright_kitchen, decoration_level, lighting, has_washing_machine,
                has_fridge, has_floor_to_ceiling_window, vision_highlights_json,
                vision_notices_json, price_vs_community_pct
            ) VALUES (
                ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
            )
            """,
            [
                (
                    r.public_code, r.biz_type, r.del_type, r.rent_mode, r.is_trusteeship,
                    r.community_key, r.community_name, r.district_id, r.district_name, r.biz_circle,
                    r.lat, r.lng, r.nearest_subway_line, r.nearest_subway_station, r.nearest_subway_distance_m,
                    r.price_num, r.unit_price, r.area_sqm, r.bedrooms, r.halls, r.bathrooms, r.layout_text,
                    r.orientation, r.floor_band, r.total_floors, r.fitment, r.has_elevator, r.build_year, r.listed_at,
                    r.cover_thumb_url, r.cover_large_url, r.floor_plan_url, r.photos_json,
                    r.has_balcony, r.balcony_count, r.has_garden, r.garden_position, r.has_terrace,
                    r.has_study, r.has_walk_in_closet, r.has_open_kitchen, r.is_duplex, r.is_photo_not_plan,
                    r.toilet_type, r.has_smart_toilet, r.has_wet_dry_separation, r.has_bright_bathroom,
                    r.has_bright_kitchen, r.decoration_level, r.lighting, r.has_washing_machine,
                    r.has_fridge, r.has_floor_to_ceiling_window, r.vision_highlights_json,
                    r.vision_notices_json, r.price_vs_community_pct,
                )
                for r in listings
            ],
        )

        for idx, cr in enumerate(community_rows, start=1):
            conn.execute(
                """
                INSERT INTO community_index_map (
                    rtree_id, community_key, community_name, alias,
                    district_id, district_name, biz_circle, lat, lng,
                    rental_count, rental_avg_price, rental_median_price,
                    sale_count, sale_avg_price, sale_median_price
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    idx,
                    cr["community_key"],
                    cr["community_name"],
                    cr.get("alias"),
                    cr.get("district_id"),
                    cr.get("district_name"),
                    cr.get("biz_circle"),
                    cr.get("lat"),
                    cr.get("lng"),
                    cr.get("rental_count", 0),
                    cr.get("rental_avg_price"),
                    cr.get("rental_median_price"),
                    cr.get("sale_count", 0),
                    cr.get("sale_avg_price"),
                    cr.get("sale_median_price"),
                ),
            )
            if cr.get("lat") is not None and cr.get("lng") is not None:
                lat_f = float(cr["lat"])
                lng_f = float(cr["lng"])
                conn.execute(
                    "INSERT INTO geo_communities_rtree (id, min_lng, max_lng, min_lat, max_lat) VALUES (?, ?, ?, ?, ?)",
                    (idx, lng_f, lng_f, lat_f, lat_f),
                )

        conn.executemany(
            """
            INSERT INTO community_price_stats (
                biz_type, community_key, bedrooms, sample_count, p25, p50, p75
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (s.biz_type, s.community_key, s.bedrooms, s.sample_count, s.p25, s.p50, s.p75)
                for s in price_stats
            ],
        )

        conn.executemany(
            """
            INSERT INTO public_listings_fts (
                item_type, item_id, biz_type, title, subtitle, search_tokens,
                lat, lng, district_id, district_name, biz_circle, listing_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            fts_rows,
        )

        conn.executemany(
            "INSERT INTO index_meta (key, value) VALUES (?, ?)",
            list(meta.items()),
        )

        conn.commit()
        check = conn.execute("PRAGMA integrity_check").fetchone()
        if not check or str(check[0]).lower() != "ok":
            raise RuntimeError(f"integrity_check failed: {check[0] if check else None}")
    except Exception:
        conn.close()
        for leftover in (tmp_path, Path(str(tmp_path) + "-wal"), Path(str(tmp_path) + "-shm")):
            if leftover.exists():
                leftover.unlink()
        raise
    conn.close()
    os.replace(tmp_path, target)


def _median(sorted_vals: list[float]) -> float | None:
    if not sorted_vals:
        return None
    n = len(sorted_vals)
    mid = n // 2
    if n % 2 == 1:
        return round(sorted_vals[mid], 2)
    return round((sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0, 2)


def _polygon_bounds(polygon: Sequence[LatLng]) -> MapBounds:
    lats = [p.lat for p in polygon]
    lngs = [p.lng for p in polygon]
    return MapBounds(
        min_lat=min(lats) - 1e-6,
        max_lat=max(lats) + 1e-6,
        min_lng=min(lngs) - 1e-6,
        max_lng=max(lngs) + 1e-6,
    )


def _intersect_bounds(a: MapBounds | None, b: MapBounds | None) -> tuple[bool, MapBounds | None]:
    """Return `(non_empty, intersected_bounds)`."""
    if a is None:
        return True, b
    if b is None:
        return True, a
    min_lat = max(a.min_lat, b.min_lat)
    max_lat = min(a.max_lat, b.max_lat)
    min_lng = max(a.min_lng, b.min_lng)
    max_lng = min(a.max_lng, b.max_lng)
    if min_lat > max_lat or min_lng > max_lng:
        return False, None
    return True, MapBounds(min_lat=min_lat, max_lat=max_lat, min_lng=min_lng, max_lng=max_lng)


_VISION_BOOL_COLS = (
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
)


class PublicIndexStore:
    """Read-only SQLite query store for public_map_index.sqlite3."""

    def __init__(self, db_path: str, *, require_publishable: bool = False) -> None:
        self._path = Path(db_path)
        self._require_publishable = require_publishable

    @property
    def db_path(self) -> str:
        return str(self._path)

    def is_ready(self) -> bool:
        if not self._require_publishable:
            return self._path.is_file()
        try:
            with self._connect_ro():
                return True
        except (FileNotFoundError, sqlite3.Error):
            return False

    @contextmanager
    def _connect_ro(self) -> Iterator[sqlite3.Connection]:
        if not self._path.is_file():
            raise FileNotFoundError(f"public index db not found: {self._path}")
        conn = sqlite3.connect(
            self._path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        try:
            if self._require_publishable:
                row = conn.execute("SELECT value FROM index_meta WHERE key = ?", ("publishable",)).fetchone()
                if row is None or row[0] != "true":
                    raise FileNotFoundError("The public index has no publication approval")
            yield conn
        finally:
            conn.close()

    def get_meta(self) -> dict[str, str]:
        if not self.is_ready():
            return {}
        with self._connect_ro() as conn:
            rows = conn.execute("SELECT key, value FROM index_meta").fetchall()
            return {r["key"]: r["value"] for r in rows}

    def count_by_biz(self) -> dict[str, int]:
        if not self.is_ready():
            return {}
        with self._connect_ro() as conn:
            rows = conn.execute(
                "SELECT biz_type, COUNT(*) AS cnt FROM public_listings GROUP BY biz_type"
            ).fetchall()
            return {str(r["biz_type"]): int(r["cnt"] or 0) for r in rows}

    def existing_public_codes(self, codes: Iterable[str]) -> set[str]:
        unique = [c for c in dict.fromkeys(codes) if c]
        if not unique or not self.is_ready():
            return set()
        with self._connect_ro() as conn:
            placeholders = ",".join("?" for _ in unique)
            rows = conn.execute(
                f"SELECT public_code FROM public_listings WHERE public_code IN ({placeholders})",
                unique,
            ).fetchall()
            return {r["public_code"] for r in rows}

    def rtree_community_keys_in_bounds(self, bounds: MapBounds) -> list[str]:
        if not self.is_ready():
            return []
        with self._connect_ro() as conn:
            rows = conn.execute(
                """
                SELECT m.community_key
                FROM geo_communities_rtree r
                JOIN community_index_map m ON m.rtree_id = r.id
                WHERE r.min_lng <= ? AND r.max_lng >= ?
                  AND r.min_lat <= ? AND r.max_lat >= ?
                """,
                (bounds.max_lng, bounds.min_lng, bounds.max_lat, bounds.min_lat),
            ).fetchall()
            return [r["community_key"] for r in rows]

    def _build_where(
        self,
        *,
        biz_type: str,
        bounds: MapBounds | None = None,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        community_keys_in: Sequence[str] | None = None,
        filters: Mapping[str, Any] | None = None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = ["biz_type = ?"]
        params: list[Any] = [biz_type]
        f = filters or {}

        if bounds is not None:
            clauses.append("lat IS NOT NULL AND lng IS NOT NULL")
            clauses.append("lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?")
            params.extend([bounds.min_lat, bounds.max_lat, bounds.min_lng, bounds.max_lng])

        if district_id:
            clauses.append("district_id = ?")
            params.append(district_id)
        if biz_circle:
            clauses.append("biz_circle = ?")
            params.append(biz_circle)
        if community_key:
            clauses.append("community_key = ?")
            params.append(community_key)
        if community_keys_in is not None:
            if not community_keys_in:
                clauses.append("1 = 0")
            else:
                placeholders = ",".join("?" for _ in community_keys_in)
                clauses.append(f"community_key IN ({placeholders})")
                params.extend(community_keys_in)

        if f.get("price_min") is not None:
            clauses.append("price_num >= ?")
            params.append(float(f["price_min"]))
        if f.get("price_max") is not None:
            clauses.append("price_num <= ?")
            params.append(float(f["price_max"]))
        if f.get("area_min") is not None:
            clauses.append("area_sqm >= ?")
            params.append(float(f["area_min"]))
        if f.get("area_max") is not None:
            clauses.append("area_sqm <= ?")
            params.append(float(f["area_max"]))

        bedrooms = f.get("bedrooms")
        if bedrooms:
            if isinstance(bedrooms, (list, tuple, set)):
                bvals = [int(b) for b in bedrooms]
                if bvals:
                    sub = []
                    exact = [b for b in bvals if b < 4]
                    if exact:
                        sub.append(f"bedrooms IN ({','.join('?' for _ in exact)})")
                        params.extend(exact)
                    if any(b >= 4 for b in bvals):
                        sub.append("bedrooms >= 4")
                    clauses.append("(" + " OR ".join(sub) + ")")
            else:
                b_int = int(bedrooms)
                if b_int >= 4:
                    clauses.append("bedrooms >= 4")
                else:
                    clauses.append("bedrooms = ?")
                    params.append(b_int)

        if f.get("rent_mode"):
            clauses.append("rent_mode = ?")
            params.append(str(f["rent_mode"]))
        if f.get("is_trusteeship") is not None:
            clauses.append("is_trusteeship = ?")
            params.append(1 if f["is_trusteeship"] else 0)
        if f.get("orientation"):
            clauses.append("orientation LIKE ?")
            params.append(f"%{str(f['orientation']).strip()}%")
        if f.get("floor_band"):
            clauses.append("floor_band = ?")
            params.append(str(f["floor_band"]))
        if f.get("fitment"):
            clauses.append("fitment = ?")
            params.append(str(f["fitment"]))
        if f.get("has_elevator") is not None:
            clauses.append("has_elevator = ?")
            params.append(1 if f["has_elevator"] else 0)
        if f.get("decoration_level"):
            clauses.append("decoration_level = ?")
            params.append(str(f["decoration_level"]))
        if f.get("lighting"):
            clauses.append("lighting = ?")
            params.append(str(f["lighting"]))
        if f.get("toilet_type"):
            tt = str(f["toilet_type"]).strip().lower()
            if tt == "sitting":
                clauses.append("toilet_type IN ('sitting', 'both')")
            elif tt == "squat":
                clauses.append("toilet_type IN ('squat', 'both')")
            else:
                clauses.append("toilet_type = ?")
                params.append(tt)
        ex_floors = f.get("exclude_floor_bands")
        if ex_floors:
            cleaned_ex = [str(b).strip() for b in ex_floors if b and str(b).strip()]
            if cleaned_ex:
                placeholders = ",".join("?" for _ in cleaned_ex)
                clauses.append(
                    f"(floor_band IS NULL OR floor_band NOT IN ({placeholders}))"
                )
                params.extend(cleaned_ex)
        if f.get("exclude_fake_plan"):
            clauses.append("COALESCE(is_photo_not_plan, 0) = 0")

        for col in _VISION_BOOL_COLS:
            val = f.get(col)
            if val is True:
                clauses.append(f"{col} = 1")
            elif val is False:
                clauses.append(f"{col} = 0")

        return " AND ".join(clauses), params

    def _spatial_filter_rows(
        self,
        rows: Sequence[sqlite3.Row],
        *,
        circle: tuple[float, float, float] | None = None,
        polygon: Sequence[LatLng] | None = None,
    ) -> list[sqlite3.Row]:
        if circle is None and not polygon:
            return list(rows)
        poly_pts = [[(p.lat, p.lng) for p in polygon]] if polygon else None
        out: list[sqlite3.Row] = []
        for r in rows:
            lat = r["lat"]
            lng = r["lng"]
            if lat is None or lng is None:
                continue
            if circle is not None:
                clat, clng, radius_m = circle
                if haversine_meters(clat, clng, float(lat), float(lng)) > radius_m:
                    continue
            if poly_pts is not None:
                if not point_in_any_polygon(float(lat), float(lng), poly_pts):
                    continue
            out.append(r)
        return out

    def _resolve_spatial_bounds_and_keys(
        self,
        *,
        bounds: MapBounds | None,
        circle: tuple[float, float, float] | None,
        polygon: Sequence[LatLng] | None,
        community_keys_in: Sequence[str] | None,
        use_rtree_on_bounds: bool,
    ) -> tuple[bool, MapBounds | None, Sequence[str] | None]:
        """Compute effective bounding box and pre-clip community keys via R-Tree."""
        effective_bounds = bounds
        if circle is not None:
            clat, clng, rad = circle
            dlat = rad / 111000.0 + 0.002
            dlng = rad / 95000.0 + 0.002
            c_bounds = MapBounds(clat - dlat, clat + dlat, clng - dlng, clng + dlng)
            ok, effective_bounds = _intersect_bounds(effective_bounds, c_bounds)
            if not ok:
                return False, None, []

        if polygon:
            p_bounds = _polygon_bounds(polygon)
            ok, effective_bounds = _intersect_bounds(effective_bounds, p_bounds)
            if not ok:
                return False, None, []

        target_keys: Sequence[str] | None = community_keys_in
        if effective_bounds is not None and (polygon or use_rtree_on_bounds):
            rtree_keys = self.rtree_community_keys_in_bounds(effective_bounds)
            if community_keys_in is not None:
                allowed = set(community_keys_in)
                rtree_keys = [k for k in rtree_keys if k in allowed]
            if not rtree_keys:
                return False, effective_bounds, []
            target_keys = rtree_keys

        return True, effective_bounds, target_keys

    def query_bubbles(
        self,
        *,
        biz_type: str,
        bounds: MapBounds | None,
        zoom: int,
        circle: tuple[float, float, float] | None = None,
        polygon: Sequence[LatLng] | None = None,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        community_keys_in: Sequence[str] | None = None,
        filters: Mapping[str, Any] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Aggregate bubbles by zoom level (Z11-13 district, Z14-15 bizcircle, Z16+ community)."""
        level = zoom_to_group_level(zoom)
        if not self.is_ready():
            return level, []

        non_empty, effective_bounds, target_keys = self._resolve_spatial_bounds_and_keys(
            bounds=bounds,
            circle=circle,
            polygon=polygon,
            community_keys_in=community_keys_in,
            use_rtree_on_bounds=(level == "community"),
        )
        if not non_empty:
            return level, []

        where_sql, params = self._build_where(
            biz_type=biz_type,
            bounds=effective_bounds,
            district_id=district_id,
            biz_circle=biz_circle,
            community_key=community_key,
            community_keys_in=target_keys,
            filters=filters,
        )

        with self._connect_ro() as conn:
            if circle is None and not polygon:
                if level == "district":
                    sql = f"""
                        SELECT district_id AS bid, COALESCE(district_name, district_id) AS name,
                               COUNT(*) AS cnt, ROUND(AVG(price_num), 2) AS avg_price,
                               AVG(lat) AS avg_lat, AVG(lng) AS avg_lng
                        FROM public_listings
                        WHERE {where_sql} AND district_id IS NOT NULL
                        GROUP BY district_id
                        ORDER BY cnt DESC, bid ASC
                    """
                elif level == "bizcircle":
                    sql = f"""
                        SELECT COALESCE(biz_circle, '未知商圈') AS bid,
                               COALESCE(biz_circle, '未知商圈') AS name,
                               district_id, district_name,
                               COUNT(*) AS cnt, ROUND(AVG(price_num), 2) AS avg_price,
                               AVG(lat) AS avg_lat, AVG(lng) AS avg_lng
                        FROM public_listings
                        WHERE {where_sql} AND biz_circle IS NOT NULL AND biz_circle != ''
                        GROUP BY district_id, biz_circle
                        ORDER BY cnt DESC, bid ASC
                    """
                else:
                    sql = f"""
                        SELECT community_key AS bid, community_name AS name,
                               district_id, district_name, biz_circle,
                               COUNT(*) AS cnt, ROUND(AVG(price_num), 2) AS avg_price,
                               AVG(lat) AS avg_lat, AVG(lng) AS avg_lng
                        FROM public_listings
                        WHERE {where_sql} AND community_key IS NOT NULL
                        GROUP BY community_key
                        ORDER BY cnt DESC, bid ASC
                    """
                rows = conn.execute(sql, params).fetchall()
                bubbles = [
                    {
                        "id": str(r["bid"]),
                        "name": str(r["name"]),
                        "level": level,
                        "count": int(r["cnt"]),
                        "avg_price": float(r["avg_price"]) if r["avg_price"] is not None else None,
                        "lat": float(r["avg_lat"]) if r["avg_lat"] is not None else None,
                        "lng": float(r["avg_lng"]) if r["avg_lng"] is not None else None,
                        "district_id": r["district_id"] if "district_id" in r.keys() else str(r["bid"]),
                        "district_name": r["district_name"] if "district_name" in r.keys() else str(r["name"]),
                        "biz_circle": r["biz_circle"] if "biz_circle" in r.keys() else None,
                    }
                    for r in rows
                ]
                return level, bubbles

            raw_rows = conn.execute(
                f"""
                SELECT district_id, district_name, biz_circle, community_key,
                       community_name, lat, lng, price_num
                FROM public_listings
                WHERE {where_sql}
                """,
                params,
            ).fetchall()
            filtered = self._spatial_filter_rows(raw_rows, circle=circle, polygon=polygon)
            groups: dict[str, dict[str, Any]] = {}
            for r in filtered:
                if level == "district":
                    key = str(r["district_id"] or "")
                    name = str(r["district_name"] or key)
                elif level == "bizcircle":
                    bc = str(r["biz_circle"] or "")
                    if not bc:
                        continue
                    key = f"{r['district_id'] or ''}:{bc}"
                    name = bc
                else:
                    key = str(r["community_key"] or "")
                    name = str(r["community_name"] or key)
                if not key:
                    continue
                bucket = groups.setdefault(
                    key,
                    {
                        "id": r["biz_circle"] if level == "bizcircle" else key,
                        "name": name,
                        "level": level,
                        "prices": [],
                        "lats": [],
                        "lngs": [],
                        "district_id": r["district_id"],
                        "district_name": r["district_name"],
                        "biz_circle": r["biz_circle"],
                    },
                )
                bucket["prices"].append(float(r["price_num"]))
                if r["lat"] is not None and r["lng"] is not None:
                    bucket["lats"].append(float(r["lat"]))
                    bucket["lngs"].append(float(r["lng"]))

            bubbles_out = []
            for bucket in groups.values():
                prices = sorted(bucket["prices"])
                lats = bucket["lats"]
                lngs = bucket["lngs"]
                bubbles_out.append(
                    {
                        "id": str(bucket["id"]),
                        "name": str(bucket["name"]),
                        "level": level,
                        "count": len(prices),
                        "avg_price": round(sum(prices) / len(prices), 2),
                        "median_price": _median(prices),
                        "lat": round(sum(lats) / len(lats), 6) if lats else None,
                        "lng": round(sum(lngs) / len(lngs), 6) if lngs else None,
                        "district_id": bucket["district_id"],
                        "district_name": bucket["district_name"],
                        "biz_circle": bucket["biz_circle"],
                    }
                )
            bubbles_out.sort(key=lambda b: (-b["count"], b["id"]))
            return level, bubbles_out

    def query_listings(
        self,
        *,
        biz_type: str,
        bounds: MapBounds | None = None,
        circle: tuple[float, float, float] | None = None,
        polygon: Sequence[LatLng] | None = None,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        community_keys_in: Sequence[str] | None = None,
        filters: Mapping[str, Any] | None = None,
        sort: str = "value_asc",
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[int, list[dict[str, Any]]]:
        if not self.is_ready():
            return 0, []

        non_empty, effective_bounds, target_keys = self._resolve_spatial_bounds_and_keys(
            bounds=bounds,
            circle=circle,
            polygon=polygon,
            community_keys_in=community_keys_in,
            use_rtree_on_bounds=False,
        )
        if not non_empty:
            return 0, []

        where_sql, params = self._build_where(
            biz_type=biz_type,
            bounds=effective_bounds,
            district_id=district_id,
            biz_circle=biz_circle,
            community_key=community_key,
            community_keys_in=target_keys,
            filters=filters,
        )

        order_map = {
            "value_asc": "CASE WHEN price_vs_community_pct IS NULL THEN 1 ELSE 0 END, price_vs_community_pct ASC, price_num ASC, public_code ASC",
            "price_asc": "price_num ASC, area_sqm DESC, public_code ASC",
            "price_desc": "price_num DESC, area_sqm DESC, public_code ASC",
            "area_desc": "COALESCE(area_sqm, 0) DESC, price_num ASC, public_code ASC",
            "latest": "COALESCE(listed_at, '') DESC, price_num ASC, public_code ASC",
        }
        order_sql = order_map.get(sort, order_map["value_asc"])

        with self._connect_ro() as conn:
            if circle is None and not polygon:
                total = int(
                    conn.execute(
                        f"SELECT COUNT(*) FROM public_listings WHERE {where_sql}", params
                    ).fetchone()[0]
                )
                offset = (page - 1) * page_size
                rows = conn.execute(
                    f"""
                    SELECT * FROM public_listings
                    WHERE {where_sql}
                    ORDER BY {order_sql}
                    LIMIT ? OFFSET ?
                    """,
                    (*params, page_size, offset),
                ).fetchall()
                return total, [self._row_to_card(r) for r in rows]

            rows = conn.execute(
                f"SELECT * FROM public_listings WHERE {where_sql} ORDER BY {order_sql}",
                params,
            ).fetchall()
            filtered = self._spatial_filter_rows(rows, circle=circle, polygon=polygon)
            total = len(filtered)
            offset = (page - 1) * page_size
            sliced = filtered[offset : offset + page_size]
            return total, [self._row_to_card(r) for r in sliced]

    def get_listing_row(self, public_code: str) -> dict[str, Any] | None:
        if not self.is_ready():
            return None
        with self._connect_ro() as conn:
            row = conn.execute(
                "SELECT * FROM public_listings WHERE public_code = ?", (public_code,)
            ).fetchone()
            return dict(row) if row else None

    def get_community_summary(self, community_key: str) -> dict[str, Any] | None:
        if not self.is_ready() or not community_key:
            return None
        with self._connect_ro() as conn:
            row = conn.execute(
                """
                SELECT community_key, community_name, alias, district_id, district_name,
                       biz_circle, lat, lng,
                       rental_count, rental_avg_price, rental_median_price,
                       sale_count, sale_avg_price, sale_median_price
                FROM community_index_map
                WHERE community_key = ?
                """,
                (community_key,),
            ).fetchone()
            return dict(row) if row else None

    def get_listings_by_codes(self, codes: Sequence[str]) -> list[dict[str, Any]]:
        if not codes or not self.is_ready():
            return []
        with self._connect_ro() as conn:
            placeholders = ",".join("?" for _ in codes)
            rows = conn.execute(
                f"SELECT * FROM public_listings WHERE public_code IN ({placeholders})",
                list(codes),
            ).fetchall()
            by_code = {r["public_code"]: self._row_to_card(r) for r in rows}
            return [by_code[c] for c in codes if c in by_code]

    def get_price_stats(
        self, biz_type: str, community_key: str | None, bedrooms: int | None
    ) -> dict[str, Any] | None:
        if not self.is_ready() or not community_key or bedrooms is None:
            return None
        with self._connect_ro() as conn:
            row = conn.execute(
                """
                SELECT sample_count, p25, p50, p75
                FROM community_price_stats
                WHERE biz_type = ? AND community_key = ? AND bedrooms = ?
                """,
                (biz_type, community_key, int(bedrooms)),
            ).fetchone()
            return dict(row) if row else None

    def get_comparable_listings(
        self,
        *,
        biz_type: str,
        community_key: str | None,
        bedrooms: int | None,
        price_num: float,
        exclude_public_code: str,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        if not self.is_ready() or not community_key:
            return []
        with self._connect_ro() as conn:
            rows = conn.execute(
                """
                SELECT * FROM public_listings
                WHERE biz_type = ? AND community_key = ? AND public_code != ?
                ORDER BY
                    CASE WHEN bedrooms = ? THEN 0 ELSE 1 END,
                    ABS(price_num - ?) ASC,
                    public_code ASC
                LIMIT ?
                """,
                (biz_type, community_key, exclude_public_code, bedrooms, price_num, limit),
            ).fetchall()
            return [self._row_to_card(r) for r in rows]

    def suggest_local(
        self, query: str, *, biz_type: str | None = None, limit: int = 10
    ) -> list[dict[str, Any]]:
        if not self.is_ready():
            return []
        q = query.strip()
        if not q:
            return []
        match_expr = build_fts_match_expr(q)
        with self._connect_ro() as conn:
            rows: list[sqlite3.Row] = []
            if match_expr:
                sql = (
                    "SELECT item_type, item_id, biz_type, title, subtitle, lat, lng, "
                    "district_id, district_name, biz_circle, listing_count "
                    "FROM public_listings_fts WHERE public_listings_fts MATCH ?"
                )
                params: list[Any] = [match_expr]
                if biz_type:
                    sql += " AND (biz_type = ? OR biz_type = 'all')"
                    params.append(biz_type)
                sql += " ORDER BY rank LIMIT ?"
                params.append(limit)
                rows = conn.execute(sql, params).fetchall()
            if not rows:
                like_pat = f"%{q}%"
                sql = (
                    "SELECT item_type, item_id, biz_type, title, subtitle, lat, lng, "
                    "district_id, district_name, biz_circle, listing_count "
                    "FROM public_listings_fts WHERE (title LIKE ? OR subtitle LIKE ?)"
                )
                params = [like_pat, like_pat]
                if biz_type:
                    sql += " AND (biz_type = ? OR biz_type = 'all')"
                    params.append(biz_type)
                sql += " LIMIT ?"
                params.append(limit)
                rows = conn.execute(sql, params).fetchall()

            return [
                {
                    "item_type": r["item_type"],
                    "item_id": r["item_id"],
                    "biz_type": r["biz_type"],
                    "title": r["title"],
                    "subtitle": r["subtitle"],
                    "lat": float(r["lat"]) if r["lat"] not in (None, "") else None,
                    "lng": float(r["lng"]) if r["lng"] not in (None, "") else None,
                    "district_id": r["district_id"] or None,
                    "district_name": r["district_name"] or None,
                    "biz_circle": r["biz_circle"] or None,
                    "listing_count": int(r["listing_count"] or 0),
                }
                for r in rows
            ]

    @staticmethod
    def _row_to_card(r: sqlite3.Row) -> dict[str, Any]:
        is_fake_plan = bool(r["is_photo_not_plan"])
        return {
            "public_code": r["public_code"],
            "biz_type": r["biz_type"],
            "del_type": r["del_type"],
            "rent_mode": r["rent_mode"],
            "is_trusteeship": bool(r["is_trusteeship"]),
            "community_key": r["community_key"],
            "community_name": r["community_name"],
            "district_id": r["district_id"],
            "district_name": r["district_name"],
            "biz_circle": r["biz_circle"],
            "lat": r["lat"],
            "lng": r["lng"],
            "nearest_subway_line": r["nearest_subway_line"],
            "nearest_subway_station": r["nearest_subway_station"],
            "nearest_subway_distance_m": r["nearest_subway_distance_m"],
            "price_num": r["price_num"],
            "unit_price": r["unit_price"],
            "area_sqm": r["area_sqm"],
            "bedrooms": r["bedrooms"],
            "halls": r["halls"],
            "bathrooms": r["bathrooms"],
            "layout_text": r["layout_text"],
            "orientation": r["orientation"],
            "floor_band": r["floor_band"],
            "total_floors": r["total_floors"],
            "fitment": r["fitment"],
            "has_elevator": bool(r["has_elevator"]) if r["has_elevator"] is not None else None,
            "build_year": r["build_year"],
            "listed_at": r["listed_at"],
            "cover_thumb_url": r["cover_thumb_url"],
            "floor_plan_url": None if is_fake_plan else r["floor_plan_url"],
            "is_photo_not_plan": is_fake_plan,
            "vision_highlights": json.loads(r["vision_highlights_json"] or "[]"),
            "vision_notices": json.loads(r["vision_notices_json"] or "[]"),
            "price_vs_community_pct": r["price_vs_community_pct"],
        }
