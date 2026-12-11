"""Helper builders for synthetic (non-production) archive/vision test fixtures."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any


def create_synthetic_rental_db(db_path: Path, rows: list[dict[str, Any]]) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE listing_current (
            listing_id TEXT PRIMARY KEY,
            district_id TEXT,
            price_band TEXT,
            del_type INTEGER,
            community TEXT,
            payload_json TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            detail_status TEXT NOT NULL DEFAULT 'complete',
            detail_captured_at TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            last_seen_run_id INTEGER,
            is_active INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    for r in rows:
        conn.execute(
            """
            INSERT INTO listing_current (
                listing_id, district_id, price_band, del_type, community,
                payload_json, content_hash, detail_status, detail_captured_at,
                first_seen_at, last_seen_at, last_seen_run_id, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'complete', '2026-12-01T10:00:00Z',
                      '2026-12-01T10:00:00Z', '2026-12-01T10:00:00Z', 1, ?)
            """,
            (
                r["listing_id"],
                r.get("district_id", "510104"),
                r.get("price_band", "2000:3000"),
                r.get("del_type", 2),
                r.get("community", "测试小区"),
                json.dumps(r["payload"], ensure_ascii=False),
                "hash1",
                r.get("is_active", 1),
            ),
        )
    conn.commit()
    conn.close()


def create_synthetic_publication_manifest(
    manifest_path: Path,
    *,
    rental_ids: Iterable[str] = (),
    sale_ids: Iterable[str] = (),
    rental_entries: Mapping[str, Mapping[str, Any]] | None = None,
    sale_entries: Mapping[str, Mapping[str, Any]] | None = None,
    revocations: Any = None,
    default_images: Mapping[str, Any] | None = None,
    updated_at: str = "2026-12-07T06:00:00Z",
    issued_by: str = "synthetic-test-fixture",
    default_decision: str = "deny",
    version: int = 1,
) -> Path:
    """Write a synthetic v1 fail-closed publication manifest JSON for offline tests."""
    default_imgs = (
        dict(default_images)
        if default_images is not None
        else {"cover": True, "floor_plan": True, "gallery": True}
    )

    def _build_bucket(
        ids: Iterable[str], overrides: Mapping[str, Mapping[str, Any]] | None
    ) -> dict[str, dict[str, Any]]:
        bucket: dict[str, dict[str, Any]] = {}
        for rid in ids:
            bucket[str(rid)] = {
                "decision": "approved",
                "issued_by": issued_by,
                "approved_at": updated_at,
                "images": dict(default_imgs),
            }
        if overrides:
            for rid, entry in overrides.items():
                bucket[str(rid)] = dict(entry)
        return bucket

    payload: dict[str, Any] = {
        "version": version,
        "default_decision": default_decision,
        "updated_at": updated_at,
        "issued_by": issued_by,
        "listings": {
            "rental": _build_bucket(rental_ids, rental_entries),
            "sale": _build_bucket(sale_ids, sale_entries),
        },
    }
    if revocations is not None:
        payload["revocations"] = revocations
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest_path


def create_synthetic_sale_db(db_path: Path, rows: list[dict[str, Any]]) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE listing_current (
            listing_id TEXT PRIMARY KEY,
            district_id TEXT,
            price_band TEXT,
            del_type INTEGER,
            community TEXT,
            payload_json TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            detail_status TEXT NOT NULL DEFAULT 'complete',
            detail_captured_at TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            last_seen_run_id INTEGER,
            is_active INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    for r in rows:
        conn.execute(
            """
            INSERT INTO listing_current (
                listing_id, district_id, price_band, del_type, community,
                payload_json, content_hash, detail_status, detail_captured_at,
                first_seen_at, last_seen_at, last_seen_run_id, is_active
            ) VALUES (?, ?, ?, 1, ?, ?, ?, 'complete', '2026-12-01T10:00:00Z',
                      '2026-12-01T10:00:00Z', '2026-12-01T10:00:00Z', 1, ?)
            """,
            (
                r["listing_id"],
                r.get("district_id", "510104"),
                r.get("price_band", "100,150"),
                r.get("community", "测试小区"),
                json.dumps(r["payload"], ensure_ascii=False),
                "hash2",
                r.get("is_active", 1),
            ),
        )
    conn.commit()
    conn.close()


def create_synthetic_publication_manifest(
    manifest_path: Path,
    *,
    rental_ids: Iterable[str] = (),
    sale_ids: Iterable[str] = (),
    rental_entries: Mapping[str, Mapping[str, Any]] | None = None,
    sale_entries: Mapping[str, Mapping[str, Any]] | None = None,
    revocations: Any = None,
    default_images: Mapping[str, Any] | None = None,
    updated_at: str = "2026-12-07T06:00:00Z",
    issued_by: str = "synthetic-test-fixture",
    default_decision: str = "deny",
    version: int = 1,
) -> Path:
    """Write a synthetic v1 fail-closed publication manifest JSON for offline tests."""
    default_imgs = (
        dict(default_images)
        if default_images is not None
        else {"cover": True, "floor_plan": True, "gallery": True}
    )

    def _build_bucket(
        ids: Iterable[str], overrides: Mapping[str, Mapping[str, Any]] | None
    ) -> dict[str, dict[str, Any]]:
        bucket: dict[str, dict[str, Any]] = {}
        for rid in ids:
            bucket[str(rid)] = {
                "decision": "approved",
                "issued_by": issued_by,
                "approved_at": updated_at,
                "images": dict(default_imgs),
            }
        if overrides:
            for rid, entry in overrides.items():
                bucket[str(rid)] = dict(entry)
        return bucket

    payload: dict[str, Any] = {
        "version": version,
        "default_decision": default_decision,
        "updated_at": updated_at,
        "issued_by": issued_by,
        "listings": {
            "rental": _build_bucket(rental_ids, rental_entries),
            "sale": _build_bucket(sale_ids, sale_entries),
        },
    }
    if revocations is not None:
        payload["revocations"] = revocations
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest_path


def create_synthetic_vision_db(
    db_path: Path,
    vision_rows: list[dict[str, Any]],
    *,
    photo_vision_rows: list[dict[str, Any]] | None = None,
) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE listing_vision (
            biz TEXT NOT NULL,
            listing_id TEXT NOT NULL,
            floor_plan_status TEXT NOT NULL DEFAULT 'ok',
            vision_status TEXT NOT NULL DEFAULT 'ready',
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
            rooms_conflict INTEGER,
            use_conflict INTEGER,
            use_kind TEXT,
            is_parking INTEGER,
            is_shop INTEGER,
            is_office INTEGER,
            is_warehouse INTEGER,
            source_url TEXT,
            PRIMARY KEY (biz, listing_id)
        )
        """
    )
    for r in vision_rows:
        conn.execute(
            """
            INSERT INTO listing_vision (
                biz, listing_id, has_balcony, balcony_count, has_garden, garden_position,
                has_terrace, has_study, has_walk_in_closet, has_open_kitchen, is_duplex,
                is_photo_not_plan, rooms_conflict, use_conflict, use_kind, is_parking, source_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                r["biz"],
                r["listing_id"],
                r.get("has_balcony"),
                r.get("balcony_count"),
                r.get("has_garden"),
                r.get("garden_position"),
                r.get("has_terrace"),
                r.get("has_study"),
                r.get("has_walk_in_closet"),
                r.get("has_open_kitchen"),
                r.get("is_duplex"),
                r.get("is_photo_not_plan"),
                r.get("rooms_conflict"),
                r.get("use_conflict"),
                r.get("use_kind"),
                r.get("is_parking"),
                r.get("source_url"),
            ),
        )
    if photo_vision_rows is not None:
        conn.execute(
            """
            CREATE TABLE listing_photo_vision (
                biz TEXT NOT NULL,
                listing_id TEXT NOT NULL,
                photo_status TEXT NOT NULL DEFAULT 'ready',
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
                PRIMARY KEY (biz, listing_id)
            )
            """
        )
        for p in photo_vision_rows:
            conn.execute(
                """
                INSERT INTO listing_photo_vision (
                    biz, listing_id, toilet_type, has_smart_toilet, has_wet_dry_separation,
                    has_bright_bathroom, has_bright_kitchen, decoration_level, lighting,
                    has_washing_machine, has_fridge, has_floor_to_ceiling_window
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p["biz"],
                    p["listing_id"],
                    p.get("toilet_type"),
                    p.get("has_smart_toilet"),
                    p.get("has_wet_dry_separation"),
                    p.get("has_bright_bathroom"),
                    p.get("has_bright_kitchen"),
                    p.get("decoration_level"),
                    p.get("lighting"),
                    p.get("has_washing_machine"),
                    p.get("has_fridge"),
                    p.get("has_floor_to_ceiling_window"),
                ),
            )
    conn.commit()
    conn.close()


def create_synthetic_publication_manifest(
    manifest_path: Path,
    *,
    rental_ids: Iterable[str] = (),
    sale_ids: Iterable[str] = (),
    rental_entries: Mapping[str, Mapping[str, Any]] | None = None,
    sale_entries: Mapping[str, Mapping[str, Any]] | None = None,
    revocations: Any = None,
    default_images: Mapping[str, Any] | None = None,
    updated_at: str = "2026-12-07T06:00:00Z",
    issued_by: str = "synthetic-test-fixture",
    default_decision: str = "deny",
    version: int = 1,
) -> Path:
    """Write a synthetic v1 fail-closed publication manifest JSON for offline tests."""
    default_imgs = (
        dict(default_images)
        if default_images is not None
        else {"cover": True, "floor_plan": True, "gallery": True}
    )

    def _build_bucket(
        ids: Iterable[str], overrides: Mapping[str, Mapping[str, Any]] | None
    ) -> dict[str, dict[str, Any]]:
        bucket: dict[str, dict[str, Any]] = {}
        for rid in ids:
            bucket[str(rid)] = {
                "decision": "approved",
                "issued_by": issued_by,
                "approved_at": updated_at,
                "images": dict(default_imgs),
            }
        if overrides:
            for rid, entry in overrides.items():
                bucket[str(rid)] = dict(entry)
        return bucket

    payload: dict[str, Any] = {
        "version": version,
        "default_decision": default_decision,
        "updated_at": updated_at,
        "issued_by": issued_by,
        "listings": {
            "rental": _build_bucket(rental_ids, rental_entries),
            "sale": _build_bucket(sale_ids, sale_entries),
        },
    }
    if revocations is not None:
        payload["revocations"] = revocations
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest_path
