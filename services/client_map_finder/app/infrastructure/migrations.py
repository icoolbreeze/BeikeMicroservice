"""Idempotent migration from legacy monolithic geo_master.sqlite3 into 3 isolated DBs.

Migrates:
  - `public_code_map` -> `internal_code_map.sqlite3`
  - `share_collections`, `poi_geo_cache` -> `share_collections.sqlite3`
Then drops the legacy tables from `geo_master.sqlite3` and resets its journal
mode cleanly so 8030 can open `geo_master.sqlite3` in strict `?mode=ro`.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from app.infrastructure.internal_code_store import InternalCodeMapStore
from app.infrastructure.settings import Settings
from app.infrastructure.share_store import ShareRuntimeStore


@dataclass(frozen=True)
class MigrationReport:
    geo_master_exists: bool
    migrated_public_codes: int
    migrated_share_collections: int
    migrated_poi_cache_entries: int
    dropped_tables: tuple[str, ...]
    already_clean: bool


def migrate_legacy_geo_master(
    geo_master_path: str | Path,
    *,
    internal_code_map_path: str | Path | None = None,
    share_db_path: str | Path | None = None,
) -> MigrationReport:
    """Safely & idempotently move legacy internal/share tables out of geo_master.sqlite3."""
    gm_path = Path(geo_master_path)
    if not gm_path.is_file():
        return MigrationReport(
            geo_master_exists=False,
            migrated_public_codes=0,
            migrated_share_collections=0,
            migrated_poi_cache_entries=0,
            dropped_tables=(),
            already_clean=True,
        )

    icm_path = (
        Path(internal_code_map_path)
        if internal_code_map_path
        else gm_path.with_name("internal_code_map.sqlite3")
    )
    sh_path = (
        Path(share_db_path)
        if share_db_path
        else gm_path.with_name("share_collections.sqlite3")
    )

    conn = sqlite3.connect(str(gm_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    migrated_codes = 0
    migrated_shares = 0
    migrated_pois = 0
    dropped: list[str] = []

    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }

        if "public_code_map" in tables:
            icm_store = InternalCodeMapStore(str(icm_path))
            icm_store.ensure_schema()
            rows = conn.execute(
                "SELECT public_code, biz_type, raw_listing_id, created_at FROM public_code_map"
            ).fetchall()
            if rows:
                with icm_store._connect() as icm_conn:
                    icm_conn.executemany(
                        """
                        INSERT OR IGNORE INTO public_code_map (
                            public_code, biz_type, raw_listing_id, created_at
                        ) VALUES (?, ?, ?, ?)
                        """,
                        [
                            (
                                r["public_code"],
                                r["biz_type"],
                                r["raw_listing_id"],
                                r["created_at"],
                            )
                            for r in rows
                        ],
                    )
                migrated_codes = len(rows)
            conn.execute("DROP INDEX IF EXISTS idx_pcm_biz_raw")
            conn.execute("DROP TABLE IF EXISTS public_code_map")
            dropped.append("public_code_map")

        if "share_collections" in tables or "poi_geo_cache" in tables:
            share_store = ShareRuntimeStore(str(sh_path))
            share_store.ensure_schema()

            if "share_collections" in tables:
                sc_cols = {
                    r[1]
                    for r in conn.execute("PRAGMA table_info(share_collections)").fetchall()
                }
                has_exp = "expires_at" in sc_cols
                rows = conn.execute("SELECT * FROM share_collections").fetchall()
                if rows:
                    with share_store._connect() as sh_conn:
                        sh_conn.executemany(
                            """
                            INSERT OR IGNORE INTO share_collections (
                                short_id, kind, title, subtitle, default_biz,
                                config_json, pinned_codes_json, view_count, is_active,
                                created_at, updated_at, expires_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            [
                                (
                                    r["short_id"],
                                    r["kind"],
                                    r["title"],
                                    r["subtitle"],
                                    r["default_biz"],
                                    r["config_json"],
                                    r["pinned_codes_json"],
                                    r["view_count"],
                                    r["is_active"],
                                    r["created_at"],
                                    r["updated_at"],
                                    r["expires_at"] if has_exp else None,
                                )
                                for r in rows
                            ],
                        )
                    migrated_shares = len(rows)
                conn.execute("DROP TABLE IF EXISTS share_collections")
                dropped.append("share_collections")

            if "poi_geo_cache" in tables:
                rows = conn.execute(
                    "SELECT query_norm, raw_query, is_negative, results_json, "
                    "hit_count, created_at, expires_at FROM poi_geo_cache"
                ).fetchall()
                if rows:
                    with share_store._connect() as sh_conn:
                        sh_conn.executemany(
                            """
                            INSERT OR IGNORE INTO poi_geo_cache (
                                query_norm, raw_query, is_negative, results_json,
                                hit_count, created_at, expires_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            [
                                (
                                    r["query_norm"],
                                    r["raw_query"],
                                    r["is_negative"],
                                    r["results_json"],
                                    r["hit_count"],
                                    r["created_at"],
                                    r["expires_at"],
                                )
                                for r in rows
                            ],
                        )
                    migrated_pois = len(rows)
                conn.execute("DROP TABLE IF EXISTS poi_geo_cache")
                dropped.append("poi_geo_cache")

        conn.commit()
        # Ensure geo_master has no lingering WAL/SHM locks so 8030 ?mode=ro works reliably.
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.commit()
    finally:
        conn.close()

    return MigrationReport(
        geo_master_exists=True,
        migrated_public_codes=migrated_codes,
        migrated_share_collections=migrated_shares,
        migrated_poi_cache_entries=migrated_pois,
        dropped_tables=tuple(dropped),
        already_clean=len(dropped) == 0,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Idempotently split legacy geo_master.sqlite3 into 3 isolated DBs"
    )
    parser.add_argument("--geo-master-db", default=None)
    parser.add_argument("--internal-code-map-db", default=None)
    parser.add_argument("--share-db", default=None)
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    rep = migrate_legacy_geo_master(
        args.geo_master_db or settings.geo_master_db_path,
        internal_code_map_path=args.internal_code_map_db or settings.internal_code_map_db_path,
        share_db_path=args.share_db or settings.share_db_path,
    )
    print(
        json.dumps(
            {
                "geo_master_exists": rep.geo_master_exists,
                "migrated_public_codes": rep.migrated_public_codes,
                "migrated_share_collections": rep.migrated_share_collections,
                "migrated_poi_cache_entries": rep.migrated_poi_cache_entries,
                "dropped_tables": list(rep.dropped_tables),
                "already_clean": rep.already_clean,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
