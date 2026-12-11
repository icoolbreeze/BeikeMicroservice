"""SQLite store for offline floor-plan label pipeline (stdlib sqlite3 only)."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS image_observation (
    image_url TEXT PRIMARY KEY,
    image_sha256 TEXT,
    image_kind TEXT,
    readability TEXT,
    status TEXT,
    labels_json TEXT,
    derived_json TEXT,
    model_id TEXT,
    prompt_version TEXT,
    labeled_at TEXT,
    error TEXT,
    schema_version TEXT,
    rules_version TEXT
);

CREATE INDEX IF NOT EXISTS idx_observation_sha ON image_observation(image_sha256, model_id, prompt_version);
CREATE INDEX IF NOT EXISTS idx_observation_model_status_error ON image_observation(model_id, status, error);
CREATE INDEX IF NOT EXISTS idx_observation_url_status ON image_observation(image_url, status);

CREATE TABLE IF NOT EXISTS image_link (
    biz TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    image_url TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (biz, listing_id, image_url)
);
CREATE INDEX IF NOT EXISTS idx_image_link_url ON image_link (image_url);
CREATE INDEX IF NOT EXISTS idx_image_link_biz_url ON image_link (biz, image_url);

CREATE TABLE IF NOT EXISTS listing_vision (
    biz TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    floor_plan_status TEXT NOT NULL,
    vision_status TEXT NOT NULL,
    has_balcony INTEGER,
    has_garden INTEGER,
    has_terrace INTEGER,
    has_study INTEGER,
    has_walk_in_closet INTEGER,
    has_storage_room INTEGER,
    has_dining_room INTEGER,
    has_open_kitchen INTEGER,
    is_duplex INTEGER,
    has_basement INTEGER,
    has_rooftop INTEGER,
    is_street_facing INTEGER,
    has_garage INTEGER,
    has_multipurpose_room INTEGER,
    is_shop INTEGER,
    is_office INTEGER,
    is_warehouse INTEGER,
    is_residential INTEGER,
    is_parking INTEGER,
    is_ground_shop INTEGER,
    is_photo_not_plan INTEGER,
    rooms_conflict INTEGER,
    use_conflict INTEGER,
    use_kind TEXT,
    balcony_count INTEGER,
    balcony_kinds TEXT,
    garden_kind TEXT,
    garden_position TEXT,
    shop_level TEXT,
    source_url TEXT,
    image_set_sha256 TEXT,
    model_id TEXT,
    prompt_version TEXT,
    labeled_at TEXT,
    schema_version TEXT,
    rules_version TEXT,
    PRIMARY KEY (biz, listing_id)
);
CREATE INDEX IF NOT EXISTS idx_listing_vision_status ON listing_vision (biz, vision_status);

CREATE TABLE IF NOT EXISTS photo_observation (
    image_url TEXT PRIMARY KEY,
    image_sha256 TEXT,
    room_hint TEXT,
    scene TEXT,
    status TEXT,
    raw_json TEXT,
    derived_json TEXT,
    model_id TEXT,
    prompt_version TEXT,
    labeled_at TEXT,
    error TEXT,
    schema_version TEXT,
    rules_version TEXT
);
CREATE INDEX IF NOT EXISTS idx_photo_observation_sha ON photo_observation(image_sha256, model_id, prompt_version);
CREATE INDEX IF NOT EXISTS idx_photo_observation_model_status_error ON photo_observation(model_id, status, error);

CREATE TABLE IF NOT EXISTS photo_link (
    biz TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    image_url TEXT NOT NULL,
    room_name TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (biz, listing_id, image_url)
);
CREATE INDEX IF NOT EXISTS idx_photo_link_url ON photo_link (image_url);

CREATE TABLE IF NOT EXISTS listing_photo_vision (
    biz TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    photo_status TEXT NOT NULL,
    photo_count INTEGER,
    analyzed_photo_count INTEGER,
    property_type TEXT,
    shop_is_street_level INTEGER,
    shop_has_glass_or_shutter INTEGER,
    shop_has_signboard_space INTEGER,
    shop_suitable_catering INTEGER,
    office_layout TEXT,
    office_has_workstations INTEGER,
    office_has_meeting_room INTEGER,
    office_has_ceiling_grid INTEGER,
    warehouse_high_ceiling INTEGER,
    warehouse_has_shelving INTEGER,
    warehouse_has_roll_door INTEGER,
    warehouse_has_heavy_floor INTEGER,
    toilet_type TEXT,
    has_smart_toilet INTEGER,
    has_wet_dry_separation INTEGER,
    has_bathtub INTEGER,
    has_bright_bathroom INTEGER,
    has_bright_kitchen INTEGER,
    kitchen_open INTEGER,
    stove_type TEXT,
    balcony_enclosed TEXT,
    decoration_level TEXT,
    decoration_style TEXT,
    condition TEXT,
    lighting TEXT,
    floor_material TEXT,
    ac_type TEXT,
    is_unfurnished INTEGER,
    has_washing_machine INTEGER,
    has_fridge INTEGER,
    has_range_hood INTEGER,
    has_water_heater INTEGER,
    has_wall_boiler INTEGER,
    has_floor_to_ceiling_window INTEGER,
    has_bay_window INTEGER,
    has_photo_garden INTEGER,
    has_photo_terrace INTEGER,
    has_laundry_setup INTEGER,
    has_sofa INTEGER,
    has_tv INTEGER,
    has_bed INTEGER,
    has_wardrobe INTEGER,
    has_desk INTEGER,
    features_json TEXT,
    image_set_sha256 TEXT,
    model_id TEXT,
    prompt_version TEXT,
    labeled_at TEXT,
    schema_version TEXT,
    rules_version TEXT,
    PRIMARY KEY (biz, listing_id)
);
CREATE INDEX IF NOT EXISTS idx_listing_photo_vision_status ON listing_photo_vision (biz, photo_status);

CREATE TABLE IF NOT EXISTS archive_vision_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


class ArchiveVisionStore:
    """Store for vision observations, links, and listing rollup results."""

    def __init__(self, db_path: str) -> None:
        self._path = Path(db_path)
        self._lock = threading.RLock()
        self._initialized = False

    @property
    def db_path(self) -> str:
        return str(self._path)

    @contextmanager
    def _connect(self):
        with self._lock:
            if not self._initialized:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self._path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA cache_size=-16000")
            try:
                if not self._initialized:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_SCHEMA)
                    for table, col, col_type in [
                        ("image_observation", "schema_version", "TEXT"),
                        ("image_observation", "rules_version", "TEXT"),
                        ("listing_vision", "schema_version", "TEXT"),
                        ("listing_vision", "rules_version", "TEXT"),
                        ("listing_vision", "has_walk_in_closet", "INTEGER"),
                        ("listing_vision", "has_storage_room", "INTEGER"),
                        ("listing_vision", "has_dining_room", "INTEGER"),
                        ("listing_vision", "has_open_kitchen", "INTEGER"),
                        ("listing_vision", "is_duplex", "INTEGER"),
                        ("listing_vision", "has_basement", "INTEGER"),
                        ("listing_vision", "has_rooftop", "INTEGER"),
                        ("listing_vision", "is_street_facing", "INTEGER"),
                        ("listing_vision", "has_garage", "INTEGER"),
                        ("listing_vision", "has_multipurpose_room", "INTEGER"),
                        ("listing_vision", "is_warehouse", "INTEGER"),
                        ("listing_photo_vision", "property_type", "TEXT"),
                        ("listing_photo_vision", "shop_is_street_level", "INTEGER"),
                        ("listing_photo_vision", "shop_has_glass_or_shutter", "INTEGER"),
                        ("listing_photo_vision", "shop_has_signboard_space", "INTEGER"),
                        ("listing_photo_vision", "shop_suitable_catering", "INTEGER"),
                        ("listing_photo_vision", "office_layout", "TEXT"),
                        ("listing_photo_vision", "office_has_workstations", "INTEGER"),
                        ("listing_photo_vision", "office_has_meeting_room", "INTEGER"),
                        ("listing_photo_vision", "office_has_ceiling_grid", "INTEGER"),
                        ("listing_photo_vision", "warehouse_high_ceiling", "INTEGER"),
                        ("listing_photo_vision", "warehouse_has_shelving", "INTEGER"),
                        ("listing_photo_vision", "warehouse_has_roll_door", "INTEGER"),
                        ("listing_photo_vision", "warehouse_has_heavy_floor", "INTEGER"),
                    ]:
                        cursor = conn.execute(f"PRAGMA table_info({table})")
                        cols = [row["name"] for row in cursor.fetchall()]
                        if col not in cols:
                            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")
                    self._initialized = True
                yield conn
                conn.commit()
            finally:
                conn.close()

    def get_observation(self, image_url: str, *, conn: sqlite3.Connection | None = None) -> dict | None:
        if conn is not None:
            row = conn.execute(
                "SELECT * FROM image_observation WHERE image_url = ?", (image_url,)
            ).fetchone()
            return dict(row) if row else None
        if not self._path.exists():
            return None
        with self._lock:
            try:
                resolved = self._path.resolve().as_posix()
                ro_conn = sqlite3.connect(f"file:{resolved}?mode=ro&query_only=true", uri=True, timeout=10.0)
                ro_conn.row_factory = sqlite3.Row
                try:
                    row = ro_conn.execute(
                        "SELECT * FROM image_observation WHERE image_url = ?", (image_url,)
                    ).fetchone()
                    return dict(row) if row else None
                finally:
                    ro_conn.close()
            except Exception:
                return None

    def upsert_observation(self, image_url: str, **kwargs) -> None:
        with self._connect() as conn:
            cols = ["image_url"] + list(kwargs.keys())
            vals = [image_url] + list(kwargs.values())
            placeholders = ", ".join(["?"] * len(vals))
            col_str = ", ".join(cols)
            updates = ", ".join([f"{k} = ?" for k in kwargs.keys()])
            sql = f"INSERT INTO image_observation ({col_str}) VALUES ({placeholders}) ON CONFLICT(image_url) DO UPDATE SET {updates}"
            conn.execute(sql, vals + list(kwargs.values()))

    def _update_image_links_conn(
        self, conn: sqlite3.Connection, biz: str, listing_id: str, links: list[tuple[str, str]]
    ) -> None:
        existing = conn.execute(
            "SELECT image_url FROM image_link WHERE biz = ? AND listing_id = ?",
            (biz, listing_id),
        ).fetchall()
        existing_urls = {r["image_url"] for r in existing}
        new_urls = {url for url, _ in links}
        to_remove = existing_urls - new_urls
        if to_remove:
            conn.executemany(
                "DELETE FROM image_link WHERE biz = ? AND listing_id = ? AND image_url = ?",
                [(biz, listing_id, url) for url in to_remove],
            )
        for url, source in links:
            conn.execute(
                "INSERT INTO image_link (biz, listing_id, image_url, source) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(biz, listing_id, image_url) DO UPDATE SET source = ?",
                (biz, listing_id, url, source, source),
            )
        if existing_urls != new_urls:
            # Atomically invalidate listing_vision if ready
            conn.execute(
                "UPDATE listing_vision SET vision_status = 'stale' WHERE biz = ? AND listing_id = ? AND vision_status = 'ready'",
                (biz, listing_id),
            )

    def update_image_links(
        self, biz: str, listing_id: str, links: list[tuple[str, str]], *, conn: sqlite3.Connection | None = None
    ) -> None:
        if conn is not None:
            self._update_image_links_conn(conn, biz, listing_id, links)
            return
        with self._connect() as local_conn:
            self._update_image_links_conn(local_conn, biz, listing_id, links)

    def _upsert_listing_vision_conn(
        self, conn: sqlite3.Connection, biz: str, listing_id: str, data: dict
    ) -> None:
        keys = ["biz", "listing_id"] + list(data.keys())
        vals = [biz, listing_id] + list(data.values())
        placeholders = ", ".join(["?"] * len(vals))
        col_str = ", ".join(keys)
        updates = ", ".join([f"{k} = ?" for k in data.keys()])
        sql = f"INSERT INTO listing_vision ({col_str}) VALUES ({placeholders}) ON CONFLICT(biz, listing_id) DO UPDATE SET {updates}"
        conn.execute(sql, vals + list(data.values()))

    def upsert_listing_vision(
        self, biz: str, listing_id: str, data: dict, *, conn: sqlite3.Connection | None = None
    ) -> None:
        if conn is not None:
            self._upsert_listing_vision_conn(conn, biz, listing_id, data)
            return
        with self._connect() as local_conn:
            self._upsert_listing_vision_conn(local_conn, biz, listing_id, data)

    def get_listing_vision(self, biz: str, listing_id: str) -> dict | None:
        if not self._path.exists():
            return None
        with self._lock:
            try:
                resolved = self._path.resolve().as_posix()
                conn = sqlite3.connect(f"file:{resolved}?mode=ro&query_only=true", uri=True, timeout=10.0)
                conn.row_factory = sqlite3.Row
                try:
                    row = conn.execute(
                        "SELECT * FROM listing_vision WHERE biz = ? AND listing_id = ?",
                        (biz, listing_id),
                    ).fetchone()
                    return dict(row) if row else None
                finally:
                    conn.close()
            except Exception:
                return None

    def filter_listing_ids(
        self,
        biz: str,
        *,
        has_balcony: int | None = None,
        has_garden: int | None = None,
        garden_position: str | None = None,
        has_terrace: int | None = None,
        has_study: int | None = None,
        has_walk_in_closet: int | None = None,
        has_storage_room: int | None = None,
        has_dining_room: int | None = None,
        has_open_kitchen: int | None = None,
        is_duplex: int | None = None,
        has_basement: int | None = None,
        has_rooftop: int | None = None,
        is_street_facing: int | None = None,
        has_garage: int | None = None,
        has_multipurpose_room: int | None = None,
        min_balcony_count: int | None = None,
        is_shop: int | None = None,
        is_office: int | None = None,
        is_warehouse: int | None = None,
        is_residential: int | None = None,
        is_parking: int | None = None,
        is_ground_shop: int | None = None,
        shop_level: str | None = None,
        use_kind: str | None = None,
        photo_property_type: str | None = None,
        shop_is_street_level: int | None = None,
        shop_has_glass_or_shutter: int | None = None,
        shop_has_signboard_space: int | None = None,
        shop_suitable_catering: int | None = None,
        office_layout: str | None = None,
        office_has_workstations: int | None = None,
        office_has_meeting_room: int | None = None,
        warehouse_high_ceiling: int | None = None,
        warehouse_has_shelving: int | None = None,
        warehouse_has_roll_door: int | None = None,
        warehouse_has_heavy_floor: int | None = None,
        toilet_type: str | None = None,
        has_smart_toilet: int | None = None,
        has_wet_dry_separation: int | None = None,
        has_bathtub: int | None = None,
        has_bright_bathroom: int | None = None,
        has_bright_kitchen: int | None = None,
        kitchen_open: int | None = None,
        stove_type: str | None = None,
        balcony_enclosed: str | None = None,
        decoration_level: str | None = None,
        decoration_style: str | None = None,
        condition: str | None = None,
        lighting: str | None = None,
        floor_material: str | None = None,
        ac_type: str | None = None,
        is_unfurnished: int | None = None,
        has_washing_machine: int | None = None,
        has_fridge: int | None = None,
        has_range_hood: int | None = None,
        has_water_heater: int | None = None,
        has_wall_boiler: int | None = None,
        has_floor_to_ceiling_window: int | None = None,
        has_bay_window: int | None = None,
        has_photo_garden: int | None = None,
        has_photo_terrace: int | None = None,
    ) -> list[str]:
        if not self._path.exists():
            return []
        floor_plan_filters = {
            "has_balcony": has_balcony,
            "has_garden": has_garden,
            "garden_position": garden_position,
            "has_terrace": has_terrace,
            "has_study": has_study,
            "has_walk_in_closet": has_walk_in_closet,
            "has_storage_room": has_storage_room,
            "has_dining_room": has_dining_room,
            "has_open_kitchen": has_open_kitchen,
            "is_duplex": is_duplex,
            "has_basement": has_basement,
            "has_rooftop": has_rooftop,
            "is_street_facing": is_street_facing,
            "has_garage": has_garage,
            "has_multipurpose_room": has_multipurpose_room,
            "is_shop": is_shop,
            "is_office": is_office,
            "is_warehouse": is_warehouse,
            "is_residential": is_residential,
            "is_parking": is_parking,
            "is_ground_shop": is_ground_shop,
            "shop_level": shop_level,
            "use_kind": use_kind,
        }
        photo_filters = {
            "property_type": photo_property_type,
            "shop_is_street_level": shop_is_street_level,
            "shop_has_glass_or_shutter": shop_has_glass_or_shutter,
            "shop_has_signboard_space": shop_has_signboard_space,
            "shop_suitable_catering": shop_suitable_catering,
            "office_layout": office_layout,
            "office_has_workstations": office_has_workstations,
            "office_has_meeting_room": office_has_meeting_room,
            "warehouse_high_ceiling": warehouse_high_ceiling,
            "warehouse_has_shelving": warehouse_has_shelving,
            "warehouse_has_roll_door": warehouse_has_roll_door,
            "warehouse_has_heavy_floor": warehouse_has_heavy_floor,
            "toilet_type": toilet_type,
            "has_smart_toilet": has_smart_toilet,
            "has_wet_dry_separation": has_wet_dry_separation,
            "has_bathtub": has_bathtub,
            "has_bright_bathroom": has_bright_bathroom,
            "has_bright_kitchen": has_bright_kitchen,
            "kitchen_open": kitchen_open,
            "stove_type": stove_type,
            "balcony_enclosed": balcony_enclosed,
            "decoration_level": decoration_level,
            "decoration_style": decoration_style,
            "condition": condition,
            "lighting": lighting,
            "floor_material": floor_material,
            "ac_type": ac_type,
            "is_unfurnished": is_unfurnished,
            "has_washing_machine": has_washing_machine,
            "has_fridge": has_fridge,
            "has_range_hood": has_range_hood,
            "has_water_heater": has_water_heater,
            "has_wall_boiler": has_wall_boiler,
            "has_floor_to_ceiling_window": has_floor_to_ceiling_window,
            "has_bay_window": has_bay_window,
            "has_photo_garden": has_photo_garden,
            "has_photo_terrace": has_photo_terrace,
        }
        has_fp_filter = any(v is not None for v in floor_plan_filters.values()) or min_balcony_count is not None
        has_photo_filter = any(v is not None for v in photo_filters.values())
        with self._lock:
            try:
                resolved = self._path.resolve().as_posix()
                conn = sqlite3.connect(f"file:{resolved}?mode=ro&query_only=true", uri=True, timeout=10.0)
                conn.row_factory = sqlite3.Row
                try:
                    if has_photo_filter and not has_fp_filter:
                        clauses = ["p.biz = ?", "p.photo_status IN ('ready', 'partial')"]
                        params: list[object] = [biz]
                        for col, val in photo_filters.items():
                            if val is not None:
                                clauses.append(f"p.{col} = ?")
                                params.append(val)
                        sql = f"SELECT p.listing_id FROM listing_photo_vision p WHERE {' AND '.join(clauses)}"
                    elif has_photo_filter and has_fp_filter:
                        clauses = ["lv.biz = ?", "lv.vision_status = 'ready'", "p.photo_status IN ('ready', 'partial')"]
                        params = [biz]
                        for col, val in floor_plan_filters.items():
                            if val is not None:
                                clauses.append(f"lv.{col} = ?")
                                params.append(val)
                        if min_balcony_count is not None:
                            clauses.append("lv.balcony_count >= ?")
                            params.append(min_balcony_count)
                        for col, val in photo_filters.items():
                            if val is not None:
                                clauses.append(f"p.{col} = ?")
                                params.append(val)
                        sql = (
                            "SELECT lv.listing_id FROM listing_vision lv "
                            "JOIN listing_photo_vision p ON p.biz = lv.biz AND p.listing_id = lv.listing_id "
                            f"WHERE {' AND '.join(clauses)}"
                        )
                    else:
                        clauses = ["biz = ?", "vision_status = 'ready'"]
                        params = [biz]
                        for col, val in floor_plan_filters.items():
                            if val is not None:
                                clauses.append(f"{col} = ?")
                                params.append(val)
                        if min_balcony_count is not None:
                            clauses.append("balcony_count >= ?")
                            params.append(min_balcony_count)
                        sql = f"SELECT listing_id FROM listing_vision WHERE {' AND '.join(clauses)}"
                    rows = conn.execute(sql, params).fetchall()
                    return [r["listing_id"] for r in rows]
                finally:
                    conn.close()
            except Exception:
                return []

    def get_photo_observation(self, image_url: str, *, conn: sqlite3.Connection | None = None) -> dict | None:
        if conn is not None:
            row = conn.execute(
                "SELECT * FROM photo_observation WHERE image_url = ?", (image_url,)
            ).fetchone()
            return dict(row) if row else None
        if not self._path.exists():
            return None
        with self._lock:
            try:
                resolved = self._path.resolve().as_posix()
                ro_conn = sqlite3.connect(f"file:{resolved}?mode=ro&query_only=true", uri=True, timeout=10.0)
                ro_conn.row_factory = sqlite3.Row
                try:
                    row = ro_conn.execute(
                        "SELECT * FROM photo_observation WHERE image_url = ?", (image_url,)
                    ).fetchone()
                    return dict(row) if row else None
                finally:
                    ro_conn.close()
            except Exception:
                return None

    def upsert_photo_observation(self, image_url: str, **kwargs) -> None:
        with self._connect() as conn:
            cols = ["image_url"] + list(kwargs.keys())
            vals = [image_url] + list(kwargs.values())
            placeholders = ", ".join(["?"] * len(vals))
            col_str = ", ".join(cols)
            updates = ", ".join([f"{k} = ?" for k in kwargs.keys()])
            sql = f"INSERT INTO photo_observation ({col_str}) VALUES ({placeholders}) ON CONFLICT(image_url) DO UPDATE SET {updates}"
            conn.execute(sql, vals + list(kwargs.values()))

    def _update_photo_links_conn(
        self, conn: sqlite3.Connection, biz: str, listing_id: str, links: list[tuple[str, str, str]]
    ) -> None:
        existing = conn.execute(
            "SELECT image_url FROM photo_link WHERE biz = ? AND listing_id = ?",
            (biz, listing_id),
        ).fetchall()
        existing_urls = {r["image_url"] for r in existing}
        new_urls = {url for url, _, _ in links}
        to_remove = existing_urls - new_urls
        if to_remove:
            conn.executemany(
                "DELETE FROM photo_link WHERE biz = ? AND listing_id = ? AND image_url = ?",
                [(biz, listing_id, url) for url in to_remove],
            )
        for url, room_name, source in links:
            conn.execute(
                "INSERT INTO photo_link (biz, listing_id, image_url, room_name, source) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(biz, listing_id, image_url) DO UPDATE SET room_name = ?, source = ?",
                (biz, listing_id, url, room_name, source, room_name, source),
            )
        if existing_urls != new_urls:
            conn.execute(
                "UPDATE listing_photo_vision SET photo_status = 'stale' WHERE biz = ? AND listing_id = ? AND photo_status = 'ready'",
                (biz, listing_id),
            )

    def update_photo_links(
        self, biz: str, listing_id: str, links: list[tuple[str, str, str]], *, conn: sqlite3.Connection | None = None
    ) -> None:
        if conn is not None:
            self._update_photo_links_conn(conn, biz, listing_id, links)
            return
        with self._connect() as local_conn:
            self._update_photo_links_conn(local_conn, biz, listing_id, links)

    def _upsert_listing_photo_vision_conn(
        self, conn: sqlite3.Connection, biz: str, listing_id: str, data: dict
    ) -> None:
        keys = ["biz", "listing_id"] + list(data.keys())
        vals = [biz, listing_id] + list(data.values())
        placeholders = ", ".join(["?"] * len(vals))
        col_str = ", ".join(keys)
        updates = ", ".join([f"{k} = ?" for k in data.keys()])
        sql = f"INSERT INTO listing_photo_vision ({col_str}) VALUES ({placeholders}) ON CONFLICT(biz, listing_id) DO UPDATE SET {updates}"
        conn.execute(sql, vals + list(data.values()))

    def upsert_listing_photo_vision(
        self, biz: str, listing_id: str, data: dict, *, conn: sqlite3.Connection | None = None
    ) -> None:
        if conn is not None:
            self._upsert_listing_photo_vision_conn(conn, biz, listing_id, data)
            return
        with self._connect() as local_conn:
            self._upsert_listing_photo_vision_conn(local_conn, biz, listing_id, data)

    def get_listing_photo_vision(self, biz: str, listing_id: str) -> dict | None:
        if not self._path.exists():
            return None
        with self._lock:
            try:
                resolved = self._path.resolve().as_posix()
                conn = sqlite3.connect(f"file:{resolved}?mode=ro&query_only=true", uri=True, timeout=10.0)
                conn.row_factory = sqlite3.Row
                try:
                    row = conn.execute(
                        "SELECT * FROM listing_photo_vision WHERE biz = ? AND listing_id = ?",
                        (biz, listing_id),
                    ).fetchone()
                    return dict(row) if row else None
                finally:
                    conn.close()
            except Exception:
                return None

    def get_meta(self, key: str) -> str | None:
        if not self._path.exists():
            return None
        with self._lock:
            try:
                resolved = self._path.resolve().as_posix()
                conn = sqlite3.connect(f"file:{resolved}?mode=ro&query_only=true", uri=True, timeout=10.0)
                conn.row_factory = sqlite3.Row
                try:
                    row = conn.execute("SELECT value FROM archive_vision_meta WHERE key = ?", (key,)).fetchone()
                    return row["value"] if row else None
                finally:
                    conn.close()
            except Exception:
                return None

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO archive_vision_meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = ?",
                (key, value, value),
            )
