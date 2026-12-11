"""Isolated internal CRM listing ID <-> public_code mapping store.

Stored in `internal_code_map.sqlite3`. Accessible ONLY to offline ETL and
the local 8020 admin dashboard. Public runtime (8030) never imports, opens,
or touches this database.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.domain.sanitize import generate_public_code

_SCHEMA = """
CREATE TABLE IF NOT EXISTS public_code_map (
    public_code TEXT PRIMARY KEY,
    biz_type TEXT NOT NULL,
    raw_listing_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(biz_type, raw_listing_id)
);
CREATE INDEX IF NOT EXISTS idx_pcm_biz_raw ON public_code_map(biz_type, raw_listing_id);
"""


def _iso_now(now: datetime | None = None) -> str:
    dt = now or datetime.now(UTC)
    return dt.astimezone(UTC).isoformat()


class InternalCodeMapStore:
    """Thread-safe store exclusively holding `public_code_map`."""

    def __init__(self, db_path: str) -> None:
        self._path = Path(db_path)
        self._lock = threading.RLock()
        self._initialized = False

    @property
    def db_path(self) -> str:
        return str(self._path)

    def exists(self) -> bool:
        return self._path.is_file()

    @contextmanager
    def _connect(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if readonly:
                if not self._path.is_file():
                    raise FileNotFoundError(f"internal_code_map db not found: {self._path}")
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
        with self._connect():
            pass

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
            (table_name,),
        ).fetchone()
        return row is not None

    def ensure_public_codes(
        self,
        items: Iterable[tuple[str, str]],
        *,
        now: datetime | None = None,
    ) -> dict[tuple[str, str], str]:
        """Resolve or permanently allocate `public_code` for `(biz_type, raw_listing_id)` pairs."""
        stamp = _iso_now(now)
        pairs = list(dict.fromkeys((str(b), str(r)) for b, r in items if b and r))
        mapping: dict[tuple[str, str], str] = {}
        if not pairs:
            return mapping

        with self._connect() as conn:
            for row in conn.execute(
                "SELECT public_code, biz_type, raw_listing_id FROM public_code_map"
            ).fetchall():
                mapping[(row["biz_type"], row["raw_listing_id"])] = row["public_code"]

            used_codes = set(mapping.values())
            if self._table_exists(conn, "code_map"):
                for row in conn.execute(
                    "SELECT public_code, biz_type, internal_listing_id FROM code_map"
                ).fetchall():
                    used_codes.add(row["public_code"])
                    key = (row["biz_type"], row["internal_listing_id"])
                    if key not in mapping:
                        mapping[key] = row["public_code"]

            for biz_type, raw_id in pairs:
                key = (biz_type, raw_id)
                if key in mapping:
                    continue
                attempt = 0
                while True:
                    code = generate_public_code(biz_type, raw_id, attempt=attempt)
                    if code not in used_codes:
                        break
                    attempt += 1
                conn.execute(
                    """
                    INSERT INTO public_code_map (public_code, biz_type, raw_listing_id, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (code, biz_type, raw_id, stamp),
                )
                mapping[key] = code
                used_codes.add(code)
        return mapping

    def count(self) -> int:
        if not self.exists():
            return 0
        with self._connect(readonly=True) as conn:
            has_pcm = self._table_exists(conn, "public_code_map")
            has_cm = self._table_exists(conn, "code_map")
            if has_pcm and has_cm:
                row = conn.execute(
                    "SELECT COUNT(*) FROM ("
                    " SELECT public_code FROM public_code_map"
                    " UNION"
                    " SELECT public_code FROM code_map"
                    ")"
                ).fetchone()
            elif has_pcm:
                row = conn.execute("SELECT COUNT(*) FROM public_code_map").fetchone()
            elif has_cm:
                row = conn.execute("SELECT COUNT(*) FROM code_map").fetchone()
            else:
                return 0
            return int(row[0] or 0) if row else 0

    def get_by_public_code(self, public_code: str) -> dict[str, str] | None:
        if not self.exists():
            return None
        code = str(public_code or "").strip().upper()
        if not code:
            return None
        with self._connect(readonly=True) as conn:
            if self._table_exists(conn, "public_code_map"):
                row = conn.execute(
                    "SELECT public_code, biz_type, raw_listing_id, created_at "
                    "FROM public_code_map WHERE public_code = ?",
                    (code,),
                ).fetchone()
                if row is not None:
                    return dict(row)
            if self._table_exists(conn, "code_map"):
                row = conn.execute(
                    "SELECT public_code, biz_type, internal_listing_id AS raw_listing_id, created_at "
                    "FROM code_map WHERE public_code = ?",
                    (code,),
                ).fetchone()
                if row is not None:
                    return dict(row)
            return None

    def get_by_raw_id(self, biz_type: str, raw_listing_id: str) -> str | None:
        if not self.exists():
            return None
        with self._connect(readonly=True) as conn:
            if self._table_exists(conn, "public_code_map"):
                row = conn.execute(
                    "SELECT public_code FROM public_code_map WHERE biz_type = ? AND raw_listing_id = ?",
                    (biz_type, raw_listing_id),
                ).fetchone()
                if row is not None:
                    return str(row["public_code"])
            if self._table_exists(conn, "code_map"):
                row = conn.execute(
                    "SELECT public_code FROM code_map WHERE biz_type = ? AND internal_listing_id = ?",
                    (biz_type, raw_listing_id),
                ).fetchone()
                if row is not None:
                    return str(row["public_code"])
            return None
