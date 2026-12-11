"""Stage 1 tests: unified public_code contract and dual-alphabet/dual-table compatibility on 8030."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from app.domain.models import GeoCommunity, GeoDistrict
from app.domain.sanitize import PUBLIC_CODE_RE, generate_public_code
from app.etl.build_public_map_index import build_public_map_index
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.internal_code_store import InternalCodeMapStore
from app.infrastructure.live_crm_client import LiveCrmMapClient
from app.infrastructure.settings import Settings
from app.main import create_app
from tests.fixtures_helper import (
    create_synthetic_publication_manifest,
    create_synthetic_rental_db,
    create_synthetic_sale_db,
)


def _seed_geo(geo_db: Path) -> GeoMasterStore:
    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts([GeoDistrict("510104", "锦江区", 30.635, 104.095)])
    gm.upsert_communities(
        [
            GeoCommunity(
                community_key="RES_JJ_1",
                resblock_id="RES_JJ_1",
                name="翡翠城",
                district_id="510104",
                district_name="锦江区",
                biz_circle="牛市口",
                lat=30.640,
                lng=104.100,
                source="synthetic",
            )
        ]
    )
    return gm


def _seed_dual_code_tables(icm_db: Path, *, legacy_live_code: str, legacy_offline_code: str) -> None:
    icm_db.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime(2026, 12, 7, 6, 0, tzinfo=UTC).isoformat()
    conn = sqlite3.connect(str(icm_db))
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS public_code_map (
                public_code TEXT PRIMARY KEY,
                biz_type TEXT NOT NULL,
                raw_listing_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (biz_type, raw_listing_id)
            );
            CREATE TABLE IF NOT EXISTS code_map (
                public_code TEXT PRIMARY KEY,
                biz_type TEXT NOT NULL,
                internal_listing_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (biz_type, internal_listing_id)
            );
            """
        )
        conn.execute(
            "INSERT INTO code_map VALUES (?, 'rental', 'PLAIN_OLD_LIVE_01', ?)",
            (legacy_live_code, stamp),
        )
        conn.execute(
            "INSERT INTO public_code_map VALUES (?, 'rental', 'PLAIN_OLD_OFFLINE_02', ?)",
            (legacy_offline_code, stamp),
        )
        conn.commit()
    finally:
        conn.close()


def test_public_code_regex_and_dual_table_store_compat(tmp_path: Path):
    # Legacy Crockford containing 0/1 and canonical unambiguous codes both validate; I/O/impossible mixes rejected
    assert PUBLIC_CODE_RE.match("CD-R-01ABCD23")
    assert PUBLIC_CODE_RE.match("CD-S-98ZYXWV0")
    assert PUBLIC_CODE_RE.match("CD-R-ABCD2345")
    assert PUBLIC_CODE_RE.match("CD-S-LUKMNPQR")
    assert not PUBLIC_CODE_RE.match("CD-R-I1234567")
    assert not PUBLIC_CODE_RE.match("CD-R-O2345678")
    assert not PUBLIC_CODE_RE.match("CD-R-0000LLLL")  # mixes Crockford 0 with canonical-only L
    assert not PUBLIC_CODE_RE.match("CD-R-INVALID1")

    icm_db = tmp_path / "internal_code_map.sqlite3"
    _seed_dual_code_tables(
        icm_db,
        legacy_live_code="CD-R-01ABCD23",
        legacy_offline_code="CD-R-AAAA2222",
    )

    store = InternalCodeMapStore(str(icm_db))
    mapping = store.ensure_public_codes(
        [
            ("rental", "PLAIN_OLD_LIVE_01"),
            ("rental", "PLAIN_OLD_OFFLINE_02"),
            ("rental", "PLAIN_NEW_003"),
        ],
        now=datetime(2026, 12, 7, 10, 0, tzinfo=UTC),
    )

    assert mapping[("rental", "PLAIN_OLD_LIVE_01")] == "CD-R-01ABCD23"
    assert mapping[("rental", "PLAIN_OLD_OFFLINE_02")] == "CD-R-AAAA2222"
    new_code = mapping[("rental", "PLAIN_NEW_003")]
    assert PUBLIC_CODE_RE.match(new_code)
    assert not any(c in new_code for c in "01IO")
    assert store.count() == 3
    assert store.get_by_raw_id("rental", "PLAIN_OLD_LIVE_01") == "CD-R-01ABCD23"
    assert store.get_by_public_code("CD-R-01ABCD23")["raw_listing_id"] == "PLAIN_OLD_LIVE_01"


def test_offline_and_live_plain_list_cards_detail_share_wishlist_with_old_and_new_codes(
    tmp_path: Path,
):
    legacy_live_code = "CD-R-01ABCD23"
    legacy_offline_code = "CD-R-AAAA2222"
    new_code = generate_public_code("rental", "PLAIN_NEW_003")
    assert not any(c in new_code for c in "01IO")

    # Part A: Offline ETL index preserving legacy 0/1 code_map + legacy public_code_map + new code
    off_dir = tmp_path / "offline"
    geo_off = off_dir / "geo_master.sqlite3"
    idx_off = off_dir / "public_map_index.sqlite3"
    icm_off = off_dir / "internal_code_map.sqlite3"
    rental_off = off_dir / "rental.sqlite3"
    sale_off = off_dir / "sale.sqlite3"
    gm_off = _seed_geo(geo_off)
    _seed_dual_code_tables(
        icm_off,
        legacy_live_code=legacy_live_code,
        legacy_offline_code=legacy_offline_code,
    )
    create_synthetic_rental_db(
        rental_off,
        [
            {
                "listing_id": rid,
                "del_type": 2,  # 普租 plain listing
                "community": "翡翠城",
                "payload": {
                    "list": {
                        "resblock_id": "RES_JJ_1",
                        "community": "翡翠城",
                        "biz_circle": "牛市口",
                        "monthly_rent_yuan": rent,
                        "area_sqm": 70.0,
                        "bedroom_amount": 2,
                        "hall_amount": 1,
                        "bathroom_amount": 1,
                        "floor_desc": "中楼层",
                        "rent_mode_label": "整租",
                    }
                },
            }
            for rid, rent in (
                ("PLAIN_OLD_LIVE_01", 2800.0),
                ("PLAIN_OLD_OFFLINE_02", 3000.0),
                ("PLAIN_NEW_003", 3200.0),
            )
        ],
    )
    create_synthetic_sale_db(sale_off, [])
    pub_off = create_synthetic_publication_manifest(
        off_dir / "publication_manifest.json",
        rental_ids=["PLAIN_OLD_LIVE_01", "PLAIN_OLD_OFFLINE_02", "PLAIN_NEW_003"],
    )
    build_public_map_index(
        gm_off,
        rental_db_path=str(rental_off),
        sale_db_path=str(sale_off),
        vision_db_path=None,
        publication_file_path=pub_off,
        output_db_path=str(idx_off),
        internal_code_map_db_path=str(icm_off),
        now=datetime(2026, 12, 7, 6, 0, tzinfo=UTC),
    )
    app_off = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_off),
            public_index_db_path=str(idx_off),
            share_db_path=str(off_dir / "share.sqlite3"),
            rate_limit_enabled=False,
        ),
        now=lambda: datetime(2026, 12, 7, 6, 5, tzinfo=UTC),
    )

    with TestClient(app_off) as client_off:
        lst = client_off.post("/api/map/listings", json={"biz_type": "rental"})
        assert lst.status_code == 200
        got_codes = {it["public_code"] for it in lst.json()["data"]["items"]}
        assert got_codes == {legacy_live_code, legacy_offline_code, new_code}

        for code in (legacy_live_code, legacy_live_code.lower(), legacy_offline_code, new_code):
            det = client_off.get(f"/api/map/listings/{code}")
            assert det.status_code == 200, f"Offline detail failed for {code}: {det.text}"
            assert det.json()["data"]["public_code"] == code.upper()

        assert client_off.get("/api/map/listings/CD-R-I1234567").status_code == 404

        share_res = client_off.post(
            "/api/map/collections",
            json={
                "kind": "client_wishlist",
                "title": "普通列表混合码心愿单",
                "default_biz": "rental",
                "pinned_codes": [legacy_live_code, legacy_offline_code, new_code],
            },
        )
        assert share_res.status_code == 201, share_res.text
        short_id = share_res.json()["data"]["short_id"]

        restored = client_off.get(f"/api/map/collections/{short_id}")
        assert restored.status_code == 200
        pinned = restored.json()["data"]["pinned_listings"]
        assert {it["public_code"] for it in pinned} == {
            legacy_live_code,
            legacy_offline_code,
            new_code,
        }

        bad_share = client_off.post(
            "/api/map/collections",
            json={"kind": "client_wishlist", "pinned_codes": ["CD-R-I1234567"]},
        )
        assert bad_share.status_code == 400

    # Part B: Live 8030 <-> 8020 contract with synthetic plain list cards
    live_dir = tmp_path / "live"
    geo_live = live_dir / "geo_master.sqlite3"
    _seed_geo(geo_live)

    plain_cards: dict[str, dict[str, Any]] = {
        c: {
            "public_code": c,
            "biz_type": "rental",
            "del_type": 2,
            "rent_mode": "整租",
            "is_trusteeship": False,
            "community_key": "RES_JJ_1",
            "community_name": "翡翠城",
            "district_id": "510104",
            "district_name": "锦江区",
            "biz_circle": "牛市口",
            "lat": 30.640,
            "lng": 104.100,
            "price_num": price,
            "unit_price": None,
            "area_sqm": 70.0,
            "bedrooms": 2,
            "halls": 1,
            "bathrooms": 1,
            "layout_text": "2室1厅1卫",
            "orientation": "南",
            "floor_band": "中楼层",
            "total_floors": 20,
            "fitment": "精装",
            "has_elevator": True,
            "build_year": 2020,
            "listed_at": "2026-12-01",
            "cover_thumb_url": None,
            "floor_plan_url": None,
            "is_photo_not_plan": False,
            "vision_highlights": [],
            "vision_notices": [],
            "price_vs_community_pct": None,
        }
        for c, price in (
            (legacy_live_code, 2800.0),
            (legacy_offline_code, 3000.0),
            (new_code, 3200.0),
        )
    }

    def _live_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/internal/live-map/health":
            return httpx.Response(200, json={"status": "ok", "within_window": True, "live_map_enabled": True, "crm_connection_state": "ready"})
        if path == "/api/v1/internal/live-map/listings":
            return httpx.Response(
                200,
                json={"total": 3, "page": 1, "page_size": 20, "has_more": False, "items": list(plain_cards.values())},
            )
        if path == "/api/v1/internal/live-map/detail":
            body = json.loads(request.content.decode("utf-8"))
            code = str(body.get("public_code") or "").strip().upper()
            if code not in plain_cards:
                return httpx.Response(404, json={"detail": {"code": "NOT_FOUND", "message": "not found"}})
            detail = dict(plain_cards[code])
            detail.update(
                {
                    "cover_large_url": None,
                    "photo_groups": [],
                    "vision": {"highlights": [], "notices": [], "is_photo_not_plan": False},
                    "community_profile": None,
                    "nearest_subways": [],
                    "price_context": None,
                    "comparable_listings": [],
                    "detail_source": "live_archived",
                }
            )
            return httpx.Response(200, json=detail)
        if path == "/api/v1/internal/live-map/listings-by-codes":
            body = json.loads(request.content.decode("utf-8"))
            req_codes = [str(c).strip().upper() for c in (body.get("public_codes") or [])]
            return httpx.Response(
                200,
                json={"items": {c: plain_cards[c] for c in req_codes if c in plain_cards}},
            )
        return httpx.Response(404, json={"detail": "unexpected route"})

    live_client = LiveCrmMapClient(
        "http://127.0.0.1:8020",
        transport=httpx.MockTransport(_live_handler),
    )
    app_live = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_live),
            public_index_db_path=str(live_dir / "missing_idx.sqlite3"),
            share_db_path=str(live_dir / "share.sqlite3"),
            live_crm_base_url="http://127.0.0.1:8020",
            rate_limit_enabled=False,
        ),
        live_crm_client=live_client,
        now=lambda: datetime(2026, 12, 7, 6, 5, tzinfo=UTC),
    )

    with TestClient(app_live) as client_live:
        lst = client_live.post("/api/map/listings", json={"biz_type": "rental"})
        assert lst.status_code == 200
        assert {it["public_code"] for it in lst.json()["data"]["items"]} == {
            legacy_live_code,
            legacy_offline_code,
            new_code,
        }

        for code in (legacy_live_code, legacy_offline_code, new_code):
            det = client_live.get(f"/api/map/listings/{code}")
            assert det.status_code == 200, f"Live detail failed for {code}: {det.text}"
            assert det.json()["data"]["public_code"] == code

        assert client_live.get("/api/map/listings/CD-R-0000LLLL").status_code == 404

        share_live = client_live.post(
            "/api/map/collections",
            json={
                "kind": "client_wishlist",
                "title": "实时普通列表心愿单",
                "default_biz": "rental",
                "pinned_codes": [legacy_live_code, legacy_offline_code, new_code],
            },
        )
        assert share_live.status_code == 201, share_live.text
        sid_live = share_live.json()["data"]["short_id"]

        restored_live = client_live.get(f"/api/map/collections/{sid_live}")
        assert restored_live.status_code == 200
        assert set(restored_live.json()["data"]["pinned_listings"].keys()) == {
            legacy_live_code,
            legacy_offline_code,
            new_code,
        }
