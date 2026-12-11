"""Shared SQLite store for commercial (商铺/写字楼) rental & sale archives.

Two separate SQLite files (rental vs sale) instantiate this same store class,
keeping ``listing_id`` (including trade + property + raw housedel_code),
``raw_listing_id``, ``trade_type``, ``property_type``, ``del_type``, and
``source_system`` explicit so commercial channels never collide or overwrite.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.domain.models import COMMERCIAL_SOURCE_SYSTEM, parse_commercial_listing_id
from app.infrastructure.commercial_archive_plan import (
    PROPERTY_TYPES,
    CommercialArchiveCursor,
    CommercialArchiveUnit,
    is_virtual_scope_id,
)
from app.infrastructure.rental_archive_store import (
    DETAIL_STATUS_COMPLETE,
    DETAIL_STATUS_FAILED,
    DETAIL_STATUS_NONE,
    DETAIL_STATUS_SKIPPED,
    LOCALIZED_DETAIL_STATUSES,
    ArchiveRun,
    DailyCounters,
    DistrictStat,
    UpsertOutcome,
)

__all__ = [
    "DETAIL_STATUS_COMPLETE",
    "DETAIL_STATUS_FAILED",
    "DETAIL_STATUS_NONE",
    "DETAIL_STATUS_SKIPPED",
    "LOCALIZED_DETAIL_STATUSES",
    "ArchiveRun",
    "CommercialArchiveListingRow",
    "CommercialArchiveStore",
    "CommercialStoredListing",
    "DailyCounters",
    "DistrictStat",
    "UpsertOutcome",
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS listing_current (
    listing_id TEXT PRIMARY KEY,
    raw_listing_id TEXT NOT NULL,
    trade_type TEXT NOT NULL,
    property_type TEXT,
    source_system TEXT NOT NULL DEFAULT 'listing-de.ke.com',
    district_id TEXT,
    price_band TEXT,
    unit_key TEXT,
    del_type INTEGER,
    community TEXT,
    payload_json TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    detail_status TEXT NOT NULL DEFAULT 'none',
    detail_captured_at TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_seen_run_id INTEGER,
    is_active INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_listing_current_district
    ON listing_current (district_id, is_active);
CREATE INDEX IF NOT EXISTS idx_listing_current_detail_status
    ON listing_current (detail_status);
CREATE INDEX IF NOT EXISTS idx_listing_current_district_detail
    ON listing_current (district_id, detail_status, is_active);
CREATE INDEX IF NOT EXISTS idx_listing_current_freshness
    ON listing_current (district_id, is_active, detail_status, detail_captured_at);
CREATE INDEX IF NOT EXISTS idx_listing_current_id_active
    ON listing_current (listing_id, is_active);
CREATE INDEX IF NOT EXISTS idx_listing_current_property_type
    ON listing_current (property_type, is_active);

CREATE TABLE IF NOT EXISTS listing_snapshot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id TEXT NOT NULL,
    raw_listing_id TEXT NOT NULL,
    trade_type TEXT NOT NULL,
    source_system TEXT NOT NULL DEFAULT 'listing-de.ke.com',
    captured_at TEXT NOT NULL,
    captured_run_id INTEGER,
    content_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_listing_snapshot_listing
    ON listing_snapshot (listing_id, captured_at);

CREATE TABLE IF NOT EXISTS crawl_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_type TEXT NOT NULL,
    source_system TEXT NOT NULL DEFAULT 'listing-de.ke.com',
    status TEXT NOT NULL,
    district_id TEXT,
    price_band TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    pages_done INTEGER NOT NULL DEFAULT 0,
    items_seen INTEGER NOT NULL DEFAULT 0,
    request_count INTEGER NOT NULL DEFAULT 0,
    detail_count INTEGER NOT NULL DEFAULT 0,
    abort_reason TEXT,
    coverage_status TEXT
);

CREATE TABLE IF NOT EXISTS crawl_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    requested_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    listing_id TEXT,
    status TEXT NOT NULL,
    note TEXT
);
CREATE INDEX IF NOT EXISTS idx_crawl_log_listing_id ON crawl_log (listing_id, id);

CREATE TABLE IF NOT EXISTS district_cursor (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    trade_type TEXT NOT NULL,
    district_index INTEGER NOT NULL,
    property_type TEXT,
    price_band TEXT,
    area_band TEXT,
    extra_filters TEXT NOT NULL DEFAULT '[]',
    pending_units TEXT NOT NULL DEFAULT '[]',
    page INTEGER NOT NULL,
    run_id INTEGER,
    seen_ids TEXT NOT NULL DEFAULT '[]',
    pending_detail_ids TEXT NOT NULL DEFAULT '[]',
    detail_run_id INTEGER,
    unit_total INTEGER,
    unit_total_changed INTEGER NOT NULL DEFAULT 0,
    unit_resumed INTEGER NOT NULL DEFAULT 0,
    paused_until TEXT,
    consecutive_errors INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_counters (
    local_date TEXT PRIMARY KEY,
    request_count INTEGER NOT NULL DEFAULT 0,
    detail_count INTEGER NOT NULL DEFAULT 0
);
"""

_POST_MIGRATION_SCHEMA = """
CREATE INDEX IF NOT EXISTS idx_listing_current_detail_delta ON listing_current (detail_captured_at, listing_id);
CREATE INDEX IF NOT EXISTS idx_listing_current_del_type
    ON listing_current (del_type, is_active);
CREATE INDEX IF NOT EXISTS idx_listing_current_raw_id
    ON listing_current (raw_listing_id);
"""

_MIGRATIONS = (
    ("crawl_runs", "coverage_status", "TEXT"),
    ("district_cursor", "unit_total_changed", "INTEGER NOT NULL DEFAULT 0"),
    ("listing_current", "unit_key", "TEXT"),
    ("listing_current", "del_type", "INTEGER"),
)


@dataclass(frozen=True)
class CommercialArchiveListingRow:
    listing_id: str
    raw_listing_id: str
    trade_type: str
    property_type: str | None
    source_system: str
    district_id: str | None
    price_band: str | None
    unit_key: str | None
    community: str | None
    payload: dict[str, object]
    content_hash: str
    del_type: int | None = None


@dataclass(frozen=True)
class CommercialStoredListing:
    listing_id: str
    raw_listing_id: str
    trade_type: str
    property_type: str | None
    source_system: str
    district_id: str | None
    price_band: str | None
    del_type: int | None
    community: str | None
    payload: dict[str, object]
    content_hash: str
    detail_status: str
    detail_captured_at: datetime | None
    first_seen_at: str
    last_seen_at: str
    last_seen_run_id: int | None
    is_active: bool


class CommercialArchiveStore:
    """Serialized SQLite archive store parameterized by trade_type."""

    def __init__(
        self,
        db_path: str,
        *,
        trade_type: str,
        source_system: str = COMMERCIAL_SOURCE_SYSTEM,
    ) -> None:
        self._path = Path(db_path)
        self._trade_type = trade_type
        self._source_system = source_system
        self._lock = threading.RLock()
        self._initialized = False

    @property
    def db_path(self) -> str:
        return str(self._path)

    @property
    def trade_type(self) -> str:
        return self._trade_type

    @property
    def source_system(self) -> str:
        return self._source_system

    def _has_db(self) -> bool:
        return self._initialized or self._path.exists()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if not self._initialized:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(str(self._path), timeout=10.0)
            connection.row_factory = sqlite3.Row
            try:
                if not self._initialized:
                    connection.execute("PRAGMA journal_mode=WAL")
                    connection.executescript(_SCHEMA)
                    for table, col, col_type in _MIGRATIONS:
                        cols = {
                            row["name"]
                            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
                        }
                        if col not in cols:
                            connection.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")
                    connection.executescript(_POST_MIGRATION_SCHEMA)
                    self._initialized = True
                yield connection
                connection.commit()
            finally:
                connection.close()

    # -- listings -----------------------------------------------------------

    def upsert_list_row(
        self, row: CommercialArchiveListingRow, *, run_id: int | None, now: datetime
    ) -> UpsertOutcome:
        if row.trade_type != self._trade_type:
            raise ValueError(
                f"commercial store trade_type mismatch: expected {self._trade_type!r}, got {row.trade_type!r}"
            )
        stamp = _iso(now)
        stored_district = None if is_virtual_scope_id(row.district_id) else row.district_id
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT payload_json, content_hash, detail_status, detail_captured_at"
                " FROM listing_current WHERE listing_id = ?",
                (row.listing_id,),
            ).fetchone()
            if existing is None:
                connection.execute(
                    "INSERT INTO listing_current ("
                    " listing_id, raw_listing_id, trade_type, property_type, source_system,"
                    " district_id, price_band, unit_key, del_type, community,"
                    " payload_json, content_hash, detail_status, detail_captured_at,"
                    " first_seen_at, last_seen_at, last_seen_run_id, is_active"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, 1)",
                    (
                        row.listing_id,
                        row.raw_listing_id,
                        row.trade_type,
                        row.property_type,
                        row.source_system,
                        stored_district,
                        row.price_band,
                        row.unit_key,
                        row.del_type,
                        row.community,
                        _dumps(row.payload),
                        row.content_hash,
                        DETAIL_STATUS_NONE,
                        stamp,
                        stamp,
                        run_id,
                    ),
                )
                _insert_snapshot(connection, row, run_id, stamp, row.payload)
                return UpsertOutcome(
                    content_changed=True,
                    detail_status=DETAIL_STATUS_NONE,
                    detail_captured_at=None,
                )
            merged = _loads(existing["payload_json"])
            merged.update(row.payload)
            changed = existing["content_hash"] != row.content_hash
            connection.execute(
                "UPDATE listing_current SET raw_listing_id = ?, trade_type = ?,"
                " property_type = ?, source_system = ?, district_id = ?, price_band = ?,"
                " unit_key = ?, del_type = ?, community = ?, payload_json = ?, content_hash = ?,"
                " last_seen_at = ?, last_seen_run_id = ?, is_active = 1"
                " WHERE listing_id = ?",
                (
                    row.raw_listing_id,
                    row.trade_type,
                    row.property_type,
                    row.source_system,
                    stored_district,
                    row.price_band,
                    row.unit_key,
                    row.del_type,
                    row.community,
                    _dumps(merged),
                    row.content_hash,
                    stamp,
                    run_id,
                    row.listing_id,
                ),
            )
            if changed:
                _insert_snapshot(connection, row, run_id, stamp, merged)
            return UpsertOutcome(
                content_changed=changed,
                detail_status=str(existing["detail_status"] or DETAIL_STATUS_NONE),
                detail_captured_at=_parse_iso(existing["detail_captured_at"]),
            )

    def mark_detail(
        self,
        listing_id: str,
        *,
        status: str,
        detail: dict[str, object] | None,
        captured_at: datetime,
    ) -> None:
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT payload_json FROM listing_current WHERE listing_id = ?",
                (listing_id,),
            ).fetchone()
            if existing is None:
                return
            payload = _loads(existing["payload_json"])
            if detail is not None:
                payload["detail"] = detail
            connection.execute(
                "UPDATE listing_current SET payload_json = ?, detail_status = ?,"
                " detail_captured_at = ? WHERE listing_id = ?",
                (_dumps(payload), status, _iso(captured_at), listing_id),
            )

    def get_listing(
        self, listing_id: str, *, property_type: str | None = None
    ) -> CommercialStoredListing | None:
        if not self._has_db():
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM listing_current WHERE listing_id = ?", (listing_id,)
            ).fetchone()
            if row is None:
                _, _, raw_id = parse_commercial_listing_id(listing_id)
                if property_type:
                    row = connection.execute(
                        "SELECT * FROM listing_current WHERE raw_listing_id = ? AND property_type = ?",
                        (raw_id, property_type),
                    ).fetchone()
                else:
                    matches = connection.execute(
                        "SELECT * FROM listing_current WHERE raw_listing_id = ? LIMIT 2",
                        (raw_id,),
                    ).fetchall()
                    if len(matches) == 1:
                        row = matches[0]
        return _stored_listing(row) if row is not None else None

    def list_listings(
        self,
        *,
        district_id: str | None = None,
        property_type: str | None = None,
        active: bool | None = True,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[tuple[CommercialStoredListing, ...], int]:
        if not self._has_db():
            return (), 0
        clauses: list[str] = []
        params: list[object] = []
        if district_id:
            clauses.append("district_id = ?")
            params.append(district_id)
        if property_type:
            clauses.append("property_type = ?")
            params.append(property_type)
        if active is not None:
            clauses.append("is_active = ?")
            params.append(1 if active else 0)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        offset = max(page - 1, 0) * max(page_size, 1)
        with self._connect() as connection:
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) AS total FROM listing_current{where}", params
                ).fetchone()["total"]
            )
            rows = connection.execute(
                f"SELECT * FROM listing_current{where}"
                " ORDER BY last_seen_at DESC, listing_id ASC LIMIT ? OFFSET ?",
                (*params, max(page_size, 1), offset),
            ).fetchall()
        return tuple(_stored_listing(row) for row in rows), total

    def counts(self) -> tuple[int, int]:
        if not self._has_db():
            return 0, 0
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total,"
                " COALESCE(SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END), 0) AS active"
                " FROM listing_current"
            ).fetchone()
        return int(row["total"]), int(row["active"])

    def property_type_counts(self) -> dict[str, int]:
        if not self._has_db():
            return {}
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT COALESCE(property_type, 'commercial') AS property_type, COUNT(*) AS n"
                " FROM listing_current WHERE is_active = 1 GROUP BY property_type"
            ).fetchall()
        return {str(r["property_type"]): int(r["n"]) for r in rows}

    def detail_counts(self) -> dict[str, int]:
        empty = {
            DETAIL_STATUS_NONE: 0,
            DETAIL_STATUS_COMPLETE: 0,
            DETAIL_STATUS_SKIPPED: 0,
            DETAIL_STATUS_FAILED: 0,
        }
        if not self._has_db():
            return empty
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT detail_status, COUNT(*) AS n FROM listing_current GROUP BY detail_status"
            ).fetchall()
        out = dict(empty)
        for row in rows:
            out[str(row["detail_status"])] = int(row["n"])
        return out

    def district_stats(self) -> tuple[DistrictStat, ...]:
        if not self._has_db():
            return ()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT district_id,"
                " COUNT(*) AS total,"
                " COALESCE(SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END), 0) AS active,"
                " COALESCE(SUM(CASE WHEN detail_status = ? THEN 1 ELSE 0 END), 0) AS complete,"
                " COALESCE(SUM(CASE WHEN detail_status = ? THEN 1 ELSE 0 END), 0) AS pending,"
                " COALESCE(SUM(CASE WHEN detail_status = ? THEN 1 ELSE 0 END), 0) AS skipped,"
                " COALESCE(SUM(CASE WHEN detail_status = ? THEN 1 ELSE 0 END), 0) AS failed"
                " FROM listing_current GROUP BY district_id ORDER BY district_id",
                (
                    DETAIL_STATUS_COMPLETE,
                    DETAIL_STATUS_NONE,
                    DETAIL_STATUS_SKIPPED,
                    DETAIL_STATUS_FAILED,
                ),
            ).fetchall()
        return tuple(
            DistrictStat(
                district_id=str(row["district_id"] or ""),
                total=int(row["total"]),
                active=int(row["active"]),
                complete=int(row["complete"]),
                pending=int(row["pending"]),
                skipped=int(row["skipped"]),
                failed=int(row["failed"]),
            )
            for row in rows
        )

    def deactivate_unseen(
        self,
        *,
        scope_district_id: str | None = None,
        property_type: str | None = None,
        del_type: int | None = None,
        unit_key: str | None = None,
        run_id: int,
    ) -> int:
        """Mark listings not seen in the completed scan unit as inactive.

        Never matches a virtual citywide scope ID (e.g. ``city:510100``) against
        real row ``district_id`` values. Citywide scans scope strictly by
        ``del_type`` / ``property_type`` (and ``unit_key`` when sub-sliced).
        """
        clauses = ["is_active = 1", "last_seen_run_id IS NOT ?"]
        params: list[object] = [run_id]

        if not is_virtual_scope_id(scope_district_id):
            clauses.append("district_id = ?")
            params.append(scope_district_id)

        if del_type is not None and property_type:
            clauses.append("(del_type = ? OR (del_type IS NULL AND property_type = ?))")
            params.extend([int(del_type), property_type])
        elif del_type is not None:
            clauses.append("del_type = ?")
            params.append(int(del_type))
        elif property_type:
            clauses.append("property_type = ?")
            params.append(property_type)
        elif unit_key is None and is_virtual_scope_id(scope_district_id):
            # Refuse unscoped mass deactivation across mixed commercial types.
            return 0

        if unit_key is not None:
            clauses.append("unit_key = ?")
            params.append(unit_key)

        with self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE listing_current SET is_active = 0 WHERE {' AND '.join(clauses)}",
                params,
            )
        return int(cursor.rowcount or 0)

    # -- runs and logs ------------------------------------------------------

    def start_run(
        self, *, district_id: str, unit_key: str | None, started_at: datetime
    ) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO crawl_runs (trade_type, source_system, status, district_id, price_band, started_at)"
                " VALUES (?, ?, 'RUNNING', ?, ?, ?)",
                (self._trade_type, self._source_system, district_id, unit_key, _iso(started_at)),
            )
            return int(cursor.lastrowid)

    def bump_run(
        self,
        run_id: int | None,
        *,
        pages: int = 0,
        items: int = 0,
        requests: int = 0,
        details: int = 0,
    ) -> None:
        if run_id is None:
            return
        with self._connect() as connection:
            connection.execute(
                "UPDATE crawl_runs SET pages_done = pages_done + ?, items_seen = items_seen + ?,"
                " request_count = request_count + ?, detail_count = detail_count + ?"
                " WHERE id = ?",
                (pages, items, requests, details, run_id),
            )

    def finish_run(
        self,
        run_id: int,
        *,
        status: str,
        finished_at: datetime,
        abort_reason: str | None = None,
        coverage_status: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE crawl_runs SET status = ?, finished_at = ?, abort_reason = ?, coverage_status = ? WHERE id = ?",
                (status, _iso(finished_at), abort_reason, coverage_status, run_id),
            )

    def get_run(self, run_id: int) -> ArchiveRun | None:
        if not self._has_db():
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM crawl_runs WHERE id = ?", (run_id,)
            ).fetchone()
        return _archive_run(row) if row is not None else None

    def latest_run(self) -> ArchiveRun | None:
        if not self._has_db():
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM crawl_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return _archive_run(row) if row is not None else None

    def latest_run_coverage_status(self) -> str | None:
        if not self._has_db():
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT coverage_status FROM crawl_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        val = row["coverage_status"]
        return str(val) if val else None

    def log_call(
        self,
        *,
        run_id: int | None,
        kind: str,
        listing_id: str | None,
        status: str,
        note: str | None,
        requested_at: datetime,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO crawl_log (run_id, requested_at, kind, listing_id, status, note)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, _iso(requested_at), kind, listing_id, status, note),
            )

    # -- cursor and counters ------------------------------------------------

    def load_cursor(self) -> CommercialArchiveCursor | None:
        if not self._has_db():
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM district_cursor WHERE id = 1"
            ).fetchone()
        if row is None:
            return None
        raw_ptype = row["property_type"]
        resolved_ptype = raw_ptype if raw_ptype in PROPERTY_TYPES else PROPERTY_TYPES[0]
        migrated_from_draft = raw_ptype not in PROPERTY_TYPES
        return CommercialArchiveCursor(
            trade_type=str(row["trade_type"] or self._trade_type),
            district_index=PROPERTY_TYPES.index(resolved_ptype) if migrated_from_draft else int(row["district_index"]),
            property_type=resolved_ptype,
            price_band=None if migrated_from_draft else row["price_band"],
            area_band=None if migrated_from_draft else row["area_band"],
            extra_filters=() if migrated_from_draft else _decode_extra_filters(row["extra_filters"]),
            pending_units=() if migrated_from_draft else _decode_pending_units(row["pending_units"]),
            page=1 if migrated_from_draft else int(row["page"]),
            run_id=None if migrated_from_draft else row["run_id"],
            seen_ids=() if migrated_from_draft else tuple(json.loads(row["seen_ids"])),
            pending_detail_ids=tuple(json.loads(row["pending_detail_ids"])),
            detail_run_id=row["detail_run_id"],
            unit_total=None if migrated_from_draft else row["unit_total"],
            unit_total_changed=False if migrated_from_draft else bool(row["unit_total_changed"]),
            unit_resumed=bool(row["unit_resumed"]) or (row["run_id"] is not None),
            paused_until=row["paused_until"],
            consecutive_errors=int(row["consecutive_errors"] or 0),
        )

    def save_cursor(self, cursor: CommercialArchiveCursor, now: datetime) -> None:
        extra = json.dumps([list(pair) for pair in cursor.extra_filters])
        pending = json.dumps(
            [
                {
                    "property_type": unit.property_type,
                    "price_band": unit.price_band,
                    "area_band": unit.area_band,
                    "extra_filters": [list(pair) for pair in unit.extra_filters],
                }
                for unit in cursor.pending_units
            ]
        )
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO district_cursor ("
                " id, trade_type, district_index, property_type, price_band, area_band,"
                " extra_filters, pending_units, page, run_id, seen_ids, pending_detail_ids,"
                " detail_run_id, unit_total, unit_total_changed, unit_resumed, paused_until,"
                " consecutive_errors, updated_at"
                ") VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET"
                " trade_type = excluded.trade_type,"
                " district_index = excluded.district_index,"
                " property_type = excluded.property_type,"
                " price_band = excluded.price_band,"
                " area_band = excluded.area_band,"
                " extra_filters = excluded.extra_filters,"
                " pending_units = excluded.pending_units,"
                " page = excluded.page,"
                " run_id = excluded.run_id,"
                " seen_ids = excluded.seen_ids,"
                " pending_detail_ids = excluded.pending_detail_ids,"
                " detail_run_id = excluded.detail_run_id,"
                " unit_total = excluded.unit_total,"
                " unit_total_changed = excluded.unit_total_changed,"
                " unit_resumed = excluded.unit_resumed,"
                " paused_until = excluded.paused_until,"
                " consecutive_errors = excluded.consecutive_errors,"
                " updated_at = excluded.updated_at",
                (
                    cursor.trade_type,
                    cursor.district_index,
                    cursor.resolved_property_type,
                    cursor.price_band,
                    cursor.area_band,
                    extra,
                    pending,
                    cursor.page,
                    cursor.run_id,
                    json.dumps(list(cursor.seen_ids)),
                    json.dumps(list(cursor.pending_detail_ids)),
                    cursor.detail_run_id,
                    cursor.unit_total,
                    1 if cursor.unit_total_changed else 0,
                    1 if cursor.unit_resumed else 0,
                    cursor.paused_until,
                    cursor.consecutive_errors,
                    _iso(now),
                ),
            )

    def daily_counters(self, local_date: str) -> DailyCounters:
        if not self._has_db():
            return DailyCounters(local_date=local_date, request_count=0, detail_count=0)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM daily_counters WHERE local_date = ?", (local_date,)
            ).fetchone()
        if row is None:
            return DailyCounters(local_date=local_date, request_count=0, detail_count=0)
        return DailyCounters(
            local_date=str(row["local_date"]),
            request_count=int(row["request_count"]),
            detail_count=int(row["detail_count"]),
        )

    def bump_daily(
        self, local_date: str, *, requests: int = 0, details: int = 0
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO daily_counters (local_date, request_count, detail_count)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(local_date) DO UPDATE SET"
                " request_count = request_count + excluded.request_count,"
                " detail_count = detail_count + excluded.detail_count",
                (local_date, requests, details),
            )


def _insert_snapshot(
    connection: sqlite3.Connection,
    row: CommercialArchiveListingRow,
    run_id: int | None,
    stamp: str,
    payload: dict[str, object],
) -> None:
    connection.execute(
        "INSERT INTO listing_snapshot ("
        " listing_id, raw_listing_id, trade_type, source_system,"
        " captured_at, captured_run_id, content_hash, payload_json"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            row.listing_id,
            row.raw_listing_id,
            row.trade_type,
            row.source_system,
            stamp,
            run_id,
            row.content_hash,
            _dumps(payload),
        ),
    )


def _decode_extra_filters(raw: object) -> tuple[tuple[str, str], ...]:
    if not raw:
        return ()
    try:
        loaded = json.loads(str(raw))
    except (ValueError, TypeError):
        return ()
    if not isinstance(loaded, list):
        return ()
    return tuple((str(pair[0]), str(pair[1])) for pair in loaded if isinstance(pair, (list, tuple)) and len(pair) == 2)


def _decode_pending_units(raw: object) -> tuple[CommercialArchiveUnit, ...]:
    if not raw:
        return ()
    try:
        loaded = json.loads(str(raw))
    except (ValueError, TypeError):
        return ()
    if not isinstance(loaded, list):
        return ()
    out: list[CommercialArchiveUnit] = []
    for item in loaded:
        if not isinstance(item, dict):
            continue
        ptype = item.get("property_type")
        out.append(
            CommercialArchiveUnit(
                property_type=ptype if ptype in PROPERTY_TYPES else PROPERTY_TYPES[0],
                price_band=item.get("price_band"),
                area_band=item.get("area_band"),
                extra_filters=tuple(
                    (str(p[0]), str(p[1]))
                    for p in item.get("extra_filters", [])
                    if isinstance(p, (list, tuple)) and len(p) == 2
                ),
            )
        )
    return tuple(out)


def _stored_listing(row: sqlite3.Row) -> CommercialStoredListing:
    return CommercialStoredListing(
        listing_id=str(row["listing_id"]),
        raw_listing_id=str(row["raw_listing_id"]),
        trade_type=str(row["trade_type"]),
        property_type=row["property_type"],
        source_system=str(row["source_system"]),
        district_id=row["district_id"],
        price_band=row["price_band"],
        del_type=row["del_type"],
        community=row["community"],
        payload=_loads(row["payload_json"]),
        content_hash=str(row["content_hash"]),
        detail_status=str(row["detail_status"]),
        detail_captured_at=_parse_iso(row["detail_captured_at"]),
        first_seen_at=str(row["first_seen_at"]),
        last_seen_at=str(row["last_seen_at"]),
        last_seen_run_id=row["last_seen_run_id"],
        is_active=bool(row["is_active"]),
    )


def _archive_run(row: sqlite3.Row) -> ArchiveRun:
    return ArchiveRun(
        id=int(row["id"]),
        status=str(row["status"]),
        district_id=row["district_id"],
        price_band=row["price_band"],
        started_at=str(row["started_at"]),
        finished_at=row["finished_at"],
        pages_done=int(row["pages_done"]),
        items_seen=int(row["items_seen"]),
        request_count=int(row["request_count"]),
        detail_count=int(row["detail_count"]),
        abort_reason=row["abort_reason"],
    )


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def _dumps(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _loads(raw: str | None) -> dict[str, object]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}
