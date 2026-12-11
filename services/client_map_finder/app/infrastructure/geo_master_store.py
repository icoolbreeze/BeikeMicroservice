"""Permanent master geo store (geo_master.sqlite3, public spatial tables only).

Strictly holds only public spatial master data:
  - geo_districts
  - geo_bizcircles
  - geo_subway_lines
  - geo_subway_stations
  - geo_communities
  - community_profiles
  - community_subway_edges
  - geo_meta

Public runtime (8030) instantiates GeoMasterStore(path, readonly=True) which
connects strictly via `?mode=ro` + `PRAGMA query_only=ON`.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.domain.models import (
    CommunityProfile,
    CommunitySubwayEdge,
    GeoBizcircle,
    GeoCommunity,
    GeoDistrict,
    GeoSubwayLine,
    GeoSubwayStation,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS geo_districts (
    district_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    center_lat REAL,
    center_lng REAL,
    border_text TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS geo_bizcircles (
    bizcircle_id TEXT PRIMARY KEY,
    district_id TEXT,
    name TEXT NOT NULL,
    center_lat REAL,
    center_lng REAL,
    border_text TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_geo_bizcircles_district ON geo_bizcircles(district_id);

CREATE TABLE IF NOT EXISTS geo_subway_lines (
    line_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS geo_subway_stations (
    station_id TEXT PRIMARY KEY,
    line_id TEXT NOT NULL,
    name TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_geo_subway_stations_line ON geo_subway_stations(line_id, seq);

CREATE TABLE IF NOT EXISTS geo_communities (
    community_key TEXT PRIMARY KEY,
    resblock_id TEXT,
    name TEXT NOT NULL,
    alias TEXT,
    district_id TEXT,
    district_name TEXT,
    biz_circle TEXT,
    lat REAL,
    lng REAL,
    source TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_geo_communities_resblock ON geo_communities(resblock_id);
CREATE INDEX IF NOT EXISTS idx_geo_communities_name ON geo_communities(name, district_id);

CREATE TABLE IF NOT EXISTS community_profiles (
    community_key TEXT PRIMARY KEY,
    build_year INTEGER,
    build_type TEXT,
    build_struct TEXT,
    building_cnt INTEGER,
    tenement_fee TEXT,
    green_rate REAL,
    cubage_rate REAL,
    car_ratio TEXT,
    has_lift TEXT,
    lift_house_ratio TEXT,
    water_type TEXT,
    electric_type TEXT,
    gas TEXT,
    school_info TEXT,
    source TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS community_subway_edges (
    community_key TEXT NOT NULL,
    station_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    line_name TEXT NOT NULL,
    station_name TEXT NOT NULL,
    distance_m INTEGER NOT NULL,
    walk_minutes INTEGER NOT NULL,
    PRIMARY KEY (community_key, station_id)
);
CREATE INDEX IF NOT EXISTS idx_cse_line ON community_subway_edges(line_id, distance_m);
CREATE INDEX IF NOT EXISTS idx_cse_station ON community_subway_edges(station_id, distance_m);

CREATE TABLE IF NOT EXISTS geo_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _iso_now(now: datetime | None = None) -> str:
    dt = now or datetime.now(UTC)
    return dt.astimezone(UTC).isoformat()


class GeoMasterStore:
    """Thread-safe store for permanent spatial master data (8 public tables only)."""

    def __init__(self, db_path: str, *, readonly: bool = False) -> None:
        self._path = Path(db_path)
        self._readonly = readonly
        self._lock = threading.RLock()
        self._initialized = False

    @property
    def db_path(self) -> str:
        return str(self._path)

    @property
    def is_readonly(self) -> bool:
        return self._readonly

    def exists(self) -> bool:
        return self._path.is_file()

    @contextmanager
    def _connect(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        if self._readonly and not readonly:
            raise PermissionError("GeoMasterStore is opened in strict read-only mode")
        effective_ro = readonly or self._readonly
        with self._lock:
            if effective_ro:
                if not self._path.is_file():
                    raise FileNotFoundError(f"geo_master db not found: {self._path}")
                conn = sqlite3.connect(
                    self._path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0
                )
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only=ON")
                try:
                    yield conn
                finally:
                    conn.close()
                return

            if not self._initialized:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            try:
                if not self._initialized:
                    conn.execute("PRAGMA journal_mode=DELETE")
                    conn.executescript(_SCHEMA)
                    self._initialized = True
                yield conn
                conn.commit()
            finally:
                conn.close()

    def ensure_schema(self) -> None:
        if self._readonly:
            raise PermissionError("GeoMasterStore is opened in strict read-only mode")
        with self._connect():
            pass

    # -- static geo upserts -------------------------------------------------

    def upsert_districts(self, items: Sequence[GeoDistrict], *, now: datetime | None = None) -> int:
        stamp = _iso_now(now)
        with self._connect() as conn:
            for item in items:
                conn.execute(
                    """
                    INSERT INTO geo_districts (
                        district_id, name, center_lat, center_lng, border_text, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(district_id) DO UPDATE SET
                        name = COALESCE(NULLIF(excluded.name, ''), geo_districts.name),
                        center_lat = COALESCE(excluded.center_lat, geo_districts.center_lat),
                        center_lng = COALESCE(excluded.center_lng, geo_districts.center_lng),
                        border_text = COALESCE(NULLIF(excluded.border_text, ''), geo_districts.border_text),
                        updated_at = excluded.updated_at
                    """,
                    (
                        item.district_id,
                        item.name,
                        item.center_lat,
                        item.center_lng,
                        item.border_text,
                        item.updated_at or stamp,
                    ),
                )
        return len(items)

    def upsert_bizcircles(self, items: Sequence[GeoBizcircle], *, now: datetime | None = None) -> int:
        stamp = _iso_now(now)
        with self._connect() as conn:
            for item in items:
                conn.execute(
                    """
                    INSERT INTO geo_bizcircles (
                        bizcircle_id, district_id, name, center_lat, center_lng, border_text, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(bizcircle_id) DO UPDATE SET
                        district_id = COALESCE(geo_bizcircles.district_id, excluded.district_id),
                        name = COALESCE(NULLIF(excluded.name, ''), geo_bizcircles.name),
                        center_lat = COALESCE(excluded.center_lat, geo_bizcircles.center_lat),
                        center_lng = COALESCE(excluded.center_lng, geo_bizcircles.center_lng),
                        border_text = COALESCE(NULLIF(excluded.border_text, ''), geo_bizcircles.border_text),
                        updated_at = excluded.updated_at
                    """,
                    (
                        item.bizcircle_id,
                        item.district_id,
                        item.name,
                        item.center_lat,
                        item.center_lng,
                        item.border_text,
                        item.updated_at or stamp,
                    ),
                )
        return len(items)

    def upsert_subway_lines(self, items: Sequence[GeoSubwayLine], *, now: datetime | None = None) -> int:
        stamp = _iso_now(now)
        with self._connect() as conn:
            for item in items:
                conn.execute(
                    """
                    INSERT INTO geo_subway_lines (line_id, name, sort_order, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(line_id) DO UPDATE SET
                        name = COALESCE(NULLIF(excluded.name, ''), geo_subway_lines.name),
                        sort_order = excluded.sort_order,
                        updated_at = excluded.updated_at
                    """,
                    (item.line_id, item.name, item.sort_order, item.updated_at or stamp),
                )
        return len(items)

    def upsert_subway_stations(
        self, items: Sequence[GeoSubwayStation], *, now: datetime | None = None
    ) -> int:
        stamp = _iso_now(now)
        with self._connect() as conn:
            for item in items:
                conn.execute(
                    """
                    INSERT INTO geo_subway_stations (
                        station_id, line_id, name, lat, lng, seq, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(station_id) DO UPDATE SET
                        line_id = excluded.line_id,
                        name = COALESCE(NULLIF(excluded.name, ''), geo_subway_stations.name),
                        lat = excluded.lat,
                        lng = excluded.lng,
                        seq = excluded.seq,
                        updated_at = excluded.updated_at
                    """,
                    (
                        item.station_id,
                        item.line_id,
                        item.name,
                        item.lat,
                        item.lng,
                        item.seq,
                        item.updated_at or stamp,
                    ),
                )
        return len(items)

    # -- communities / profiles / subway edges ------------------------------

    def upsert_communities(
        self,
        items: Sequence[GeoCommunity],
        *,
        overwrite_coords: bool = False,
        now: datetime | None = None,
    ) -> int:
        stamp = _iso_now(now)
        with self._connect() as conn:
            for item in items:
                if overwrite_coords:
                    lat_expr = "COALESCE(excluded.lat, geo_communities.lat)"
                    lng_expr = "COALESCE(excluded.lng, geo_communities.lng)"
                else:
                    lat_expr = "COALESCE(geo_communities.lat, excluded.lat)"
                    lng_expr = "COALESCE(geo_communities.lng, excluded.lng)"
                conn.execute(
                    f"""
                    INSERT INTO geo_communities (
                        community_key, resblock_id, name, alias, district_id, district_name,
                        biz_circle, lat, lng, source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(community_key) DO UPDATE SET
                        resblock_id = COALESCE(geo_communities.resblock_id, excluded.resblock_id),
                        name = COALESCE(NULLIF(excluded.name, ''), geo_communities.name),
                        alias = COALESCE(NULLIF(excluded.alias, ''), geo_communities.alias),
                        district_id = COALESCE(NULLIF(excluded.district_id, ''), geo_communities.district_id),
                        district_name = COALESCE(NULLIF(excluded.district_name, ''), geo_communities.district_name),
                        biz_circle = COALESCE(NULLIF(excluded.biz_circle, ''), geo_communities.biz_circle),
                        lat = {lat_expr},
                        lng = {lng_expr},
                        source = COALESCE(excluded.source, geo_communities.source),
                        updated_at = excluded.updated_at
                    """,
                    (
                        item.community_key,
                        item.resblock_id,
                        item.name,
                        item.alias,
                        item.district_id,
                        item.district_name,
                        item.biz_circle,
                        item.lat,
                        item.lng,
                        item.source,
                        item.updated_at or stamp,
                    ),
                )
        return len(items)

    def upsert_community_profiles(
        self, items: Sequence[CommunityProfile], *, now: datetime | None = None
    ) -> int:
        stamp = _iso_now(now)
        with self._connect() as conn:
            for item in items:
                conn.execute(
                    """
                    INSERT INTO community_profiles (
                        community_key, build_year, build_type, build_struct, building_cnt,
                        tenement_fee, green_rate, cubage_rate, car_ratio, has_lift,
                        lift_house_ratio, water_type, electric_type, gas, school_info,
                        source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(community_key) DO UPDATE SET
                        build_year = COALESCE(excluded.build_year, community_profiles.build_year),
                        build_type = COALESCE(NULLIF(excluded.build_type, ''), community_profiles.build_type),
                        build_struct = COALESCE(NULLIF(excluded.build_struct, ''), community_profiles.build_struct),
                        building_cnt = COALESCE(excluded.building_cnt, community_profiles.building_cnt),
                        tenement_fee = COALESCE(NULLIF(excluded.tenement_fee, ''), community_profiles.tenement_fee),
                        green_rate = COALESCE(excluded.green_rate, community_profiles.green_rate),
                        cubage_rate = COALESCE(excluded.cubage_rate, community_profiles.cubage_rate),
                        car_ratio = COALESCE(NULLIF(excluded.car_ratio, ''), community_profiles.car_ratio),
                        has_lift = COALESCE(NULLIF(excluded.has_lift, ''), community_profiles.has_lift),
                        lift_house_ratio = COALESCE(NULLIF(excluded.lift_house_ratio, ''), community_profiles.lift_house_ratio),
                        water_type = COALESCE(NULLIF(excluded.water_type, ''), community_profiles.water_type),
                        electric_type = COALESCE(NULLIF(excluded.electric_type, ''), community_profiles.electric_type),
                        gas = COALESCE(NULLIF(excluded.gas, ''), community_profiles.gas),
                        school_info = COALESCE(NULLIF(excluded.school_info, ''), community_profiles.school_info),
                        source = COALESCE(excluded.source, community_profiles.source),
                        updated_at = excluded.updated_at
                    """,
                    (
                        item.community_key,
                        item.build_year,
                        item.build_type,
                        item.build_struct,
                        item.building_cnt,
                        item.tenement_fee,
                        item.green_rate,
                        item.cubage_rate,
                        item.car_ratio,
                        item.has_lift,
                        item.lift_house_ratio,
                        item.water_type,
                        item.electric_type,
                        item.gas,
                        item.school_info,
                        item.source,
                        item.updated_at or stamp,
                    ),
                )
        return len(items)

    def replace_community_subway_edges(
        self,
        edges_by_community: dict[str, list[CommunitySubwayEdge]],
    ) -> int:
        total = 0
        with self._connect() as conn:
            for ckey, edges in edges_by_community.items():
                conn.execute(
                    "DELETE FROM community_subway_edges WHERE community_key = ?",
                    (ckey,),
                )
                for edge in edges:
                    conn.execute(
                        """
                        INSERT INTO community_subway_edges (
                            community_key, station_id, line_id, line_name,
                            station_name, distance_m, walk_minutes
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            edge.community_key,
                            edge.station_id,
                            edge.line_id,
                            edge.line_name,
                            edge.station_name,
                            edge.distance_m,
                            edge.walk_minutes,
                        ),
                    )
                    total += 1
        return total

    # -- read queries -------------------------------------------------------

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO geo_meta (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def get_meta(self) -> dict[str, str]:
        if not self.exists():
            return {}
        with self._connect(readonly=True) as conn:
            rows = conn.execute("SELECT key, value FROM geo_meta").fetchall()
            return {r["key"]: r["value"] for r in rows}

    def list_districts(self) -> list[GeoDistrict]:
        if not self.exists():
            return []
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                "SELECT district_id, name, center_lat, center_lng, border_text, updated_at "
                "FROM geo_districts ORDER BY district_id"
            ).fetchall()
            return [GeoDistrict(**dict(r)) for r in rows]

    def list_bizcircles(self) -> list[GeoBizcircle]:
        if not self.exists():
            return []
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                "SELECT bizcircle_id, district_id, name, center_lat, center_lng, border_text, updated_at "
                "FROM geo_bizcircles ORDER BY bizcircle_id"
            ).fetchall()
            return [GeoBizcircle(**dict(r)) for r in rows]

    def list_subway_lines(self) -> list[GeoSubwayLine]:
        if not self.exists():
            return []
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                "SELECT line_id, name, sort_order, updated_at "
                "FROM geo_subway_lines ORDER BY sort_order, line_id"
            ).fetchall()
            return [GeoSubwayLine(**dict(r)) for r in rows]

    def list_subway_stations(self, line_id: str | None = None) -> list[GeoSubwayStation]:
        if not self.exists():
            return []
        with self._connect(readonly=True) as conn:
            if line_id:
                rows = conn.execute(
                    "SELECT station_id, line_id, name, lat, lng, seq, updated_at "
                    "FROM geo_subway_stations WHERE line_id = ? ORDER BY seq, station_id",
                    (line_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT station_id, line_id, name, lat, lng, seq, updated_at "
                    "FROM geo_subway_stations ORDER BY line_id, seq, station_id"
                ).fetchall()
            return [GeoSubwayStation(**dict(r)) for r in rows]

    def list_communities(self, *, only_with_coords: bool = False) -> list[GeoCommunity]:
        if not self.exists():
            return []
        with self._connect(readonly=True) as conn:
            sql = (
                "SELECT community_key, resblock_id, name, alias, district_id, district_name, "
                "biz_circle, lat, lng, source, updated_at FROM geo_communities"
            )
            if only_with_coords:
                sql += " WHERE lat IS NOT NULL AND lng IS NOT NULL"
            rows = conn.execute(sql).fetchall()
            return [GeoCommunity(**dict(r)) for r in rows]

    def list_communities_missing_coords(self, *, limit: int | None = None) -> list[GeoCommunity]:
        if not self.exists():
            return []
        with self._connect(readonly=True) as conn:
            sql = (
                "SELECT community_key, resblock_id, name, alias, district_id, district_name, "
                "biz_circle, lat, lng, source, updated_at FROM geo_communities "
                "WHERE lat IS NULL OR lng IS NULL ORDER BY community_key"
            )
            if limit is not None:
                sql += f" LIMIT {int(limit)}"
            rows = conn.execute(sql).fetchall()
            return [GeoCommunity(**dict(r)) for r in rows]

    def get_community_profile(self, community_key: str) -> CommunityProfile | None:
        if not self.exists() or not community_key:
            return None
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM community_profiles WHERE community_key = ?",
                (community_key,),
            ).fetchone()
            return CommunityProfile(**dict(row)) if row else None

    def get_community_subway_edges(
        self, community_key: str
    ) -> list[CommunitySubwayEdge]:
        if not self.exists() or not community_key:
            return []
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM community_subway_edges WHERE community_key = ? ORDER BY distance_m",
                (community_key,),
            ).fetchall()
            return [CommunitySubwayEdge(**dict(r)) for r in rows]

    def get_all_subway_edges_by_community(self) -> dict[str, list[CommunitySubwayEdge]]:
        if not self.exists():
            return {}
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM community_subway_edges ORDER BY community_key, distance_m"
            ).fetchall()
            grouped: dict[str, list[CommunitySubwayEdge]] = {}
            for r in rows:
                edge = CommunitySubwayEdge(**dict(r))
                grouped.setdefault(edge.community_key, []).append(edge)
            return grouped

    def find_community_keys_near_subway(
        self,
        *,
        line_id: str | None = None,
        station_id: str | None = None,
        max_distance_m: int = 1500,
    ) -> set[str]:
        """Resolve matching `community_key`s from `community_subway_edges`, supporting transfer stations."""
        if not self.exists():
            return set()
        with self._connect(readonly=True) as conn:
            if station_id:
                st_row = conn.execute(
                    "SELECT name FROM geo_subway_stations WHERE station_id = ?",
                    (station_id,),
                ).fetchone()
                if st_row:
                    rows = conn.execute(
                        """
                        SELECT DISTINCT community_key FROM community_subway_edges
                        WHERE distance_m <= ? AND (station_id = ? OR station_name = ?)
                        """,
                        (max_distance_m, station_id, st_row["name"]),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT DISTINCT community_key FROM community_subway_edges "
                        "WHERE distance_m <= ? AND station_id = ?",
                        (max_distance_m, station_id),
                    ).fetchall()
                return {r["community_key"] for r in rows}

            if line_id:
                st_names = [
                    r["name"]
                    for r in conn.execute(
                        "SELECT DISTINCT name FROM geo_subway_stations WHERE line_id = ?",
                        (line_id,),
                    ).fetchall()
                ]
                if st_names:
                    placeholders = ",".join("?" for _ in st_names)
                    rows = conn.execute(
                        f"""
                        SELECT DISTINCT community_key FROM community_subway_edges
                        WHERE distance_m <= ? AND (line_id = ? OR station_name IN ({placeholders}))
                        """,
                        (max_distance_m, line_id, *st_names),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT DISTINCT community_key FROM community_subway_edges "
                        "WHERE distance_m <= ? AND line_id = ?",
                        (max_distance_m, line_id),
                    ).fetchall()
                return {r["community_key"] for r in rows}
            return set()

    def stats(self) -> dict[str, int]:
        if not self.exists():
            return {
                "districts": 0,
                "bizcircles": 0,
                "subway_lines": 0,
                "subway_stations": 0,
                "communities": 0,
                "communities_with_coords": 0,
                "community_profiles": 0,
                "subway_edges": 0,
            }
        with self._connect(readonly=True) as conn:
            def _cnt(sql: str) -> int:
                return int(conn.execute(sql).fetchone()[0])

            return {
                "districts": _cnt("SELECT COUNT(*) FROM geo_districts"),
                "bizcircles": _cnt("SELECT COUNT(*) FROM geo_bizcircles"),
                "subway_lines": _cnt("SELECT COUNT(*) FROM geo_subway_lines"),
                "subway_stations": _cnt("SELECT COUNT(*) FROM geo_subway_stations"),
                "communities": _cnt("SELECT COUNT(*) FROM geo_communities"),
                "communities_with_coords": _cnt(
                    "SELECT COUNT(*) FROM geo_communities WHERE lat IS NOT NULL AND lng IS NOT NULL"
                ),
                "community_profiles": _cnt("SELECT COUNT(*) FROM community_profiles"),
                "subway_edges": _cnt("SELECT COUNT(*) FROM community_subway_edges"),
            }
