"""Unit & contract tests for client_map_finder Live Mode (8030 -> 8020 live bridge)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from types import SimpleNamespace
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi.testclient import TestClient

# Allow importing crm_connector bridge in-process for full HTTP adapter contract verification
_REPO_ROOT = Path(__file__).resolve().parents[4]
_CRM_ROOT = _REPO_ROOT / "services" / "crm_connector"

from app.domain.models import (  # noqa: E402
    GeoCommunity,
    GeoDistrict,
    GeoSubwayLine,
    GeoSubwayStation,
)
from app.etl.sync_community_geo import recompute_all_subway_edges  # noqa: E402
from app.infrastructure.geo_master_store import GeoMasterStore  # noqa: E402
from app.infrastructure.live_crm_client import LiveCrmMapClient, LiveMapUpstreamError  # noqa: E402
from app.infrastructure.public_index_store import PublicIndexStore  # noqa: E402
from app.infrastructure.settings import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.fixtures_helper import create_synthetic_rental_db  # noqa: E402

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _sh_dt(hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, 7, hour, minute, second, tzinfo=SHANGHAI)


def _seed_geo(geo_db: Path) -> None:
    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts(
        [
            GeoDistrict("510104", "锦江", 30.6318, 104.1118),
            GeoDistrict("510107", "武侯", 30.6300, 104.0400),
        ]
    )
    gm.upsert_subway_lines([GeoSubwayLine("L2", "2号线", 2)])
    gm.upsert_subway_stations(
        [GeoSubwayStation("L2:S1", "L2", "牛市口", 30.6437, 104.1144, 1)]
    )
    gm.upsert_communities(
        [
            GeoCommunity(
                "id:RES_JJ_1",
                "RES_JJ_1",
                "翡翠城",
                None,
                "510104",
                "锦江",
                "牛市口",
                30.6440,
                104.1135,
                "test",
            )
        ]
    )
    recompute_all_subway_edges(gm)


def _build_live_stack(
    tmp_path: Path,
    *,
    now_holder: list[datetime],
    token: str = "live-tok-2026",
    window_start: str = "09:00",
    window_end: str = "21:00",
):
    """Wire a real client_map_finder app to a real crm_connector live_map_router via MockTransport."""
    # Import crm_connector modules dynamically using its unit test synthetic CRM helpers
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "crm_live_map_bridge_test_helpers",
        str(_CRM_ROOT / "tests" / "unit" / "test_live_map_bridge.py"),
    )
    assert spec and spec.loader
    # Ensure crm_connector `app` package resolves cleanly during import of its modules
    crm_dir = _CRM_ROOT / "app"
    assert crm_dir.is_dir()

    # Use isolated sys.modules namespace swap only if `app` already points to client_map_finder
    saved_app_mods = {k: v for k, v in sys.modules.items() if k == "app" or k.startswith("app.")}
    try:
        for k in list(saved_app_mods):
            sys.modules.pop(k, None)
        sys.path.insert(0, str(_CRM_ROOT))
        from app.api.live_map_router import router as crm_live_router  # type: ignore[import-not-found]
        from app.application.live_map_bridge import LiveMapBridge  # type: ignore[import-not-found]
        from app.application.service import ConnectorService  # type: ignore[import-not-found]
        from app.domain.models import ConnectionState  # type: ignore[import-not-found]
        from app.infrastructure.rental_archive_store import RentalArchiveStore  # type: ignore[import-not-found]
        from app.infrastructure.sale_archive_store import SaleArchiveStore  # type: ignore[import-not-found]
        from app.infrastructure.settings import Settings as CrmSettings  # type: ignore[import-not-found]
        from fastapi import FastAPI

        mod_helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod_helper)

        crm_tmp = tmp_path / "crm_8020"
        crm_tmp.mkdir(parents=True, exist_ok=True)
        geo_db = tmp_path / "geo_master.sqlite3"
        _seed_geo(geo_db)

        icm_8020 = crm_tmp / "internal_code_map.sqlite3"
        rental_db = crm_tmp / "rental_archive.sqlite3"
        sale_db = crm_tmp / "sale_archive.sqlite3"
        crm_cfg = CrmSettings(
            rental_archive_db_path=str(rental_db),
            sale_archive_db_path=str(sale_db),
            client_map_geo_master_db_path=str(geo_db),
            client_map_internal_code_map_db_path=str(icm_8020),
            client_map_publication_file=str(mod_helper._write_publication_manifest(crm_tmp / "publication.json")),
            live_map_enabled=True,
            live_map_internal_token=token,
            live_map_window_start=window_start,
            live_map_window_end=window_end,
        )
        fake_crm = mod_helper._SyntheticCrmClient()
        sess_stub = mod_helper._SessionProviderStub(ConnectionState.READY)
        connector_svc = ConnectorService(crm_cfg, sess_stub, fake_crm)
        bridge = LiveMapBridge(
            settings=crm_cfg,
            service=connector_svc,
            rental_store=RentalArchiveStore(str(rental_db)),
            sale_store=SaleArchiveStore(str(sale_db)),
            now=lambda: now_holder[0],
        )
        crm_app = FastAPI()
        crm_app.state.crm_settings = crm_cfg
        crm_app.state.crm_live_map_bridge = bridge
        crm_app.include_router(crm_live_router)
        crm_test_client = TestClient(crm_app)
    finally:
        for k in list(sys.modules):
            if k == "app" or k.startswith("app."):
                sys.modules.pop(k, None)
        sys.modules.update(saved_app_mods)
        if sys.path and sys.path[0] == str(_CRM_ROOT):
            sys.path.pop(0)

    def _mock_transport(req: httpx.Request) -> httpx.Response:
        target = req.url.raw_path.decode("utf-8")
        resp = crm_test_client.request(
            req.method,
            target,
            headers=dict(req.headers),
            content=req.content,
        )
        return httpx.Response(
            status_code=resp.status_code,
            headers=dict(resp.headers),
            content=resp.content,
        )

    transport = httpx.MockTransport(_mock_transport)
    live_client = LiveCrmMapClient(
        "http://127.0.0.1:8020",
        internal_token=token,
        transport=transport,
    )

    # Decoy public_index & forbidden internal_code_map path under 8030
    cmf_dir = tmp_path / "cmf_8030"
    cmf_dir.mkdir(parents=True, exist_ok=True)
    forbidden_icm_8030 = cmf_dir / "forbidden_internal_code_map.sqlite3"
    decoy_rental = cmf_dir / "decoy_rental.sqlite3"
    create_synthetic_rental_db(
        decoy_rental,
        [
            {
                "listing_id": "DECOY_1",
                "community": "幽灵离线房源",
                "payload": {"list": {"monthly_rent_yuan": 999.0}},
            }
        ],
    )
    missing_idx = cmf_dir / "nonexistent_public_map_index.sqlite3"
    share_db = cmf_dir / "share_collections.sqlite3"
    share_db.touch()

    cmf_cfg = Settings(
        geo_master_db_path=str(geo_db),
        public_index_db_path=str(missing_idx),
        internal_code_map_db_path=str(forbidden_icm_8030),
        share_db_path=str(share_db),
        live_crm_base_url="http://127.0.0.1:8020",
        live_crm_internal_token=token,
        rate_limit_enabled=False,
    )
    cmf_app = create_app(
        settings=cmf_cfg,
        now=lambda: now_holder[0],
        live_crm_client=live_client,
    )
    return {
        "cmf_app": cmf_app,
        "crm_test_client": crm_test_client,
        "bridge": bridge,
        "fake_crm": fake_crm,
        "sess_stub": sess_stub,
        "forbidden_icm_8030": forbidden_icm_8030,
        "missing_idx": missing_idx,
        "geo_db": geo_db,
        "live_client": live_client,
    }


def test_live_mode_zero_icm_touch_passthrough_detail_wishlist_and_health(tmp_path: Path, monkeypatch):
    now_holder = [_sh_dt(14, 0, 0)]
    stack = _build_live_stack(tmp_path, now_holder=now_holder)
    cmf_app = stack["cmf_app"]
    fake_crm = stack["fake_crm"]
    forbidden_icm = stack["forbidden_icm_8030"]
    missing_idx = stack["missing_idx"]

    # Intercept sqlite3.connect to prove 8030 never touches internal_code_map or public_map_index
    orig_connect = sqlite3.connect
    opened_db_paths: list[str] = []

    def _spy_connect(database: Any, *args: Any, **kwargs: Any):
        opened_db_paths.append(str(database))
        return orig_connect(database, *args, **kwargs)

    # Note: crm_8020 bridge ALSO runs in-process on 8020 side and DOES use crm_8020/internal_code_map.sqlite3;
    # 8030's forbidden path `cmf_8030/forbidden_internal_code_map.sqlite3` must NEVER be opened or created!
    monkeypatch.setattr(sqlite3, "connect", _spy_connect)

    with TestClient(cmf_app) as client:
        # 1. Live Health during daytime window
        h_day = client.get("/api/v1/health").json()["data"]
        assert h_day["mode"] == "live_crm"
        assert h_day["status"] == "ok"
        assert h_day["within_window"] is True
        assert h_day["public_index_ready"] is False
        assert h_day["geo_master_ready"] is True
        assert h_day["live_crm"]["mode"] == "live_crm"

        # 2. Live rental & sale bubbles & listings passthrough (no offline archive fallback)
        b_rent = client.post("/api/map/bubbles", json={"biz_type": "rental", "zoom": 12})
        assert b_rent.status_code == 200
        assert b_rent.json()["data"]["source"] == "live_crm"
        assert b_rent.json()["data"]["total_count"] == 3

        b_sale = client.post("/api/map/bubbles", json={"biz_type": "sale", "zoom": 12})
        assert b_sale.status_code == 200
        assert b_sale.json()["data"]["source"] == "live_crm"
        assert b_sale.json()["data"]["total_count"] == 1

        l_rent = client.post("/api/map/listings", json={"biz_type": "rental", "district_id": "510104"})
        assert l_rent.status_code == 200
        rent_data = l_rent.json()["data"]
        assert rent_data["source"] == "live_crm"
        rent_items = rent_data["items"]
        assert len(rent_items) == 2
        assert all("幽灵离线房源" not in it["community_name"] for it in rent_items)
        rental_code = rent_items[0]["public_code"]

        l_sale = client.post("/api/map/listings", json={"biz_type": "sale", "district_id": "510104"})
        assert l_sale.status_code == 200
        sale_data = l_sale.json()["data"]
        assert sale_data["source"] == "live_crm"
        sale_code = sale_data["items"][0]["public_code"]

        # 3. Read-through detail click on rental -> live_archived, second click -> archive_hit
        d1 = client.get(f"/api/map/listings/{rental_code}")
        assert d1.status_code == 200
        assert d1.json()["data"]["detail_source"] == "live_archived"

        calls_after_d1 = fake_crm.detail_call_count()
        d2 = client.get(f"/api/map/listings/{rental_code}")
        assert d2.status_code == 200
        assert d2.json()["data"]["detail_source"] == "archive_hit"
        assert fake_crm.detail_call_count() == calls_after_d1

        # Unknown code returns 404
        assert client.get("/api/map/listings/CD-R-ZZZZ9999").status_code == 404

        # 4. Wishlist share creation & restoration using live codes (rental + sale)
        bad_share = client.post(
            "/api/map/collections",
            json={"title": "坏编号", "pinned_codes": ["CD-R-ZZZZ9999"]},
        )
        assert bad_share.status_code == 400

        ok_share = client.post(
            "/api/map/collections",
            json={
                "kind": "client_wishlist",
                "title": "实时心愿清单",
                "subtitle": "2套精选",
                "default_biz": "rental",
                "config": {"district_id": "510104", "zoom": 14},
                "pinned_codes": [rental_code, sale_code],
            },
        )
        assert ok_share.status_code == 201
        short_id = ok_share.json()["data"]["short_id"]

        restored = client.get(f"/api/map/collections/{short_id}")
        assert restored.status_code == 200
        r_data = restored.json()["data"]
        assert set(r_data["pinned_listings"].keys()) == {rental_code, sale_code}
        assert r_data["view_count"] == 1

        # 5. Live suggest: geo_master local vs upstream fallback + POI cache
        sug_local = client.get("/api/map/suggest?q=牛市口").json()["data"]
        assert sug_local["source"] == "geo_master_local"

        # 6. Nighttime window (22:30 CST): exact HTTP 503 OUTSIDE_CRM_WINDOW passthrough, 0 CRM calls,
        #    while archived detail + wishlist restoration remain readable!
        now_holder[0] = _sh_dt(22, 30, 0)
        crm_calls_at_night_start = fake_crm.count()

        h_night = client.get("/api/v1/health").json()["data"]
        assert h_night["mode"] == "live_crm"
        assert h_night["status"] == "ok"
        assert h_night["within_window"] is False

        r_night_b = client.post("/api/map/bubbles", json={"biz_type": "rental", "zoom": 12})
        assert r_night_b.status_code == 503
        assert r_night_b.json()["detail"]["code"] == "OUTSIDE_CRM_WINDOW"

        r_night_l = client.post("/api/map/listings", json={"biz_type": "sale"})
        assert r_night_l.status_code == 503
        assert r_night_l.json()["detail"]["code"] == "OUTSIDE_CRM_WINDOW"

        # Unarchived sale_code outside window -> HTTP 503 OUTSIDE_CRM_WINDOW
        r_night_unarchived = client.get(f"/api/map/listings/{sale_code}")
        assert r_night_unarchived.status_code == 503
        assert r_night_unarchived.json()["detail"]["code"] == "OUTSIDE_CRM_WINDOW"

        # Already archived rental_code outside window -> 200 archive_hit!
        r_night_archived = client.get(f"/api/map/listings/{rental_code}")
        assert r_night_archived.status_code == 200
        assert r_night_archived.json()["data"]["detail_source"] == "archive_hit"

        # Wishlist collection still restores at 22:30!
        r_night_share = client.get(f"/api/map/collections/{short_id}")
        assert r_night_share.status_code == 200
        assert rental_code in r_night_share.json()["data"]["pinned_listings"]

        assert fake_crm.count() == crm_calls_at_night_start

    # Assert 8030 never touched its own internal_code_map or public_map_index
    assert not forbidden_icm.exists()
    assert not missing_idx.exists()
    assert not any("forbidden_internal_code_map" in p for p in opened_db_paths)
    assert not any("nonexistent_public_map_index" in p for p in opened_db_paths)


def test_live_crm_client_error_mapping_and_degraded_health(tmp_path: Path):
    """Verify 401/403/429/503/timeout mapping in LiveCrmMapClient and degraded health."""
    geo_db = tmp_path / "geo.sqlite3"
    _seed_geo(geo_db)

    def _make_client(handler):
        return LiveCrmMapClient(
            "http://127.0.0.1:8020",
            internal_token="tok",
            transport=httpx.MockTransport(handler),
        )

    # 401/403 internal auth failure -> 503 CRM_UPSTREAM_UNAVAILABLE
    c_401 = _make_client(lambda req: httpx.Response(401, json={"detail": {"code": "INTERNAL_TOKEN_MISSING", "message": "missing"}}))
    try:
        c_401.query_bubbles({"biz_type": "rental"})
        raise AssertionError("Expected LiveMapUpstreamError")
    except LiveMapUpstreamError as exc:
        assert exc.status_code == 503 and exc.code == "CRM_UPSTREAM_UNAVAILABLE"

    # 429 rate limited -> 429 CRM_UPSTREAM_RATE_LIMITED
    c_429 = _make_client(lambda req: httpx.Response(429, json={"detail": {"code": "CRM_UPSTREAM_RATE_LIMITED", "message": "too fast"}}))
    try:
        c_429.query_listings({"biz_type": "rental"})
        raise AssertionError("Expected LiveMapUpstreamError")
    except LiveMapUpstreamError as exc:
        assert exc.status_code == 429 and exc.code == "CRM_UPSTREAM_RATE_LIMITED"

    # 503 OUTSIDE_CRM_WINDOW -> 503 OUTSIDE_CRM_WINDOW
    c_503 = _make_client(lambda req: httpx.Response(503, json={"detail": {"code": "OUTSIDE_CRM_WINDOW", "message": "sleep"}}))
    try:
        c_503.get_listing_detail("CD-R-AAAA2222")
        raise AssertionError("Expected LiveMapUpstreamError")
    except LiveMapUpstreamError as exc:
        assert exc.status_code == 503 and exc.code == "OUTSIDE_CRM_WINDOW"

    # Timeout -> 503 CRM_UPSTREAM_UNAVAILABLE + degraded health
    def _timeout_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=req)

    c_timeout = _make_client(_timeout_handler)
    app_deg = create_app(
        settings=Settings(
            geo_master_db_path=str(geo_db),
            public_index_db_path=str(tmp_path / "missing_idx.sqlite3"),
            share_db_path=str(tmp_path / "share.sqlite3"),
            live_crm_base_url="http://127.0.0.1:8020",
            rate_limit_enabled=False,
        ),
        live_crm_client=c_timeout,
    )
    with TestClient(app_deg) as client:
        h = client.get("/api/v1/health").json()["data"]
        assert h["mode"] == "live_crm"
        assert h["status"] == "degraded"
        assert h["within_window"] is False
        assert "live_crm:CRM_UPSTREAM_UNAVAILABLE" in h["degraded_reasons"]


def test_currency_sort_and_circle_use_the_same_approved_snapshot(tmp_path):
    clock = [_sh_dt(14)]
    stack = _build_live_stack(tmp_path, now_holder=clock)
    crm = stack["fake_crm"]
    template = crm.search_rental_listings(
        SimpleNamespace(resblock_ids=(), condition_filters=(), page=1, page_size=20),
    ).items[0]
    crm.rental_pages = {
        page: [
            replace(template, listing_id=f"sorted-{page}-{i}", monthly_rent_yuan=price)
            for i in range(20)
        ]
        for page, price in ((1, 3900), (2, 2200))
    }
    path = tmp_path / "crm_8020" / "publication.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["listings"]["rental"] = {
        row.listing_id: {"decision": "approved"}
        for rows in crm.rental_pages.values()
        for row in rows
    }
    path.write_text(json.dumps(manifest), encoding="utf-8")
    scope = {"biz_type": "rental", "district_id": "510104",
             "circle": {"lat": 30.644, "lng": 104.1135, "radius_m": 500}}
    with TestClient(stack["cmf_app"]) as client:
        b = client.post("/api/map/bubbles", json={**scope, "zoom": 13})
        assert b.status_code == 200
        assert b.json()["data"]["bubbles"][0]["count"] == 40
        found = []
        for page, expected_price in ((1, 2200), (2, 3900)):
            r = client.post("/api/map/listings", json={**scope, "page": page, "sort": "price_asc"})
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["total"] == b.json()["data"]["total_count"] == 40
            assert len(data["items"]) == 20
            assert {item["price_num"] for item in data["items"]} == {expected_price}
            found += [item["public_code"] for item in data["items"]]
        assert len(set(found)) == 40
        # One fixture lookup and one shared scan of each upstream page.
        assert crm.count("search_rental_listings") == 3


def test_publication_and_readiness_change_while_a_share_is_open(tmp_path):
    clock = [_sh_dt(14)]
    stack = _build_live_stack(tmp_path, now_holder=clock)
    path = tmp_path / "crm_8020" / "publication.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["listings"]["rental"]["105100111222"]["images"] = {}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with TestClient(stack["cmf_app"]) as client:
        assert client.get("/api/v1/ready").json()["status"] == "ready"
        result = client.post("/api/map/listings", json={"biz_type": "rental"})
        card = result.json()["data"]["items"][0]
        code = card["public_code"]
        assert card["cover_thumb_url"] is None
        detail = client.get(f"/api/map/listings/{code}").json()["data"]
        assert detail["photo_groups"] == []
        share = client.post("/api/map/collections", json={"pinned_codes": [code]})
        short_id = share.json()["data"]["short_id"]

        manifest["revocations"] = {"rental": ["105100111222"]}
        pending = path.with_suffix(".pending")
        pending.write_text(json.dumps(manifest), encoding="utf-8")
        pending.replace(path)
        assert client.get(f"/api/map/listings/{code}").status_code == 404
        new_cards = client.post("/api/map/listings", json={"biz_type": "rental"}).json()["data"]["items"]
        assert code not in [item["public_code"] for item in new_cards]
        restored = client.get(f"/api/map/collections/{short_id}").json()["data"]
        assert restored["unavailable_pins"] == 1 and restored["pinned_codes"] == []

        state = stack["sess_stub"].state
        stack["sess_stub"].state = type(state).AUTH_REQUIRED
        assert client.get("/api/v1/ready").status_code == 503
        health = client.get("/api/v1/health").json()["data"]
        assert health["status"] == "degraded"
        assert "crm_connection_state" not in json.dumps(health)
        clock[0] = _sh_dt(22, 30)
        sleep = client.get("/api/v1/ready")
        assert sleep.status_code == 200 and sleep.json()["status"] == "sleeping"


def test_live_mode_unrestricted_browsing_at_night(tmp_path: Path):
    now_holder = [_sh_dt(23, 30, 0)]
    stack = _build_live_stack(tmp_path, now_holder=now_holder, window_start="", window_end="")
    with TestClient(stack["cmf_app"]) as client:
        ready = client.get("/api/v1/ready")
        assert ready.status_code == 200 and ready.json()["status"] == "ready"
        health = client.get("/api/v1/health").json()["data"]
        assert health["within_window"] is True
        assert health["availability"] == "ready"

        b_rent = client.post("/api/map/bubbles", json={"biz_type": "rental", "zoom": 12})
        assert b_rent.status_code == 200 and b_rent.json()["data"]["total_count"] == 3

        l_rent = client.post("/api/map/listings", json={"biz_type": "rental", "district_id": "510104"})
        assert l_rent.status_code == 200
        code = l_rent.json()["data"]["items"][0]["public_code"]

        d = client.get(f"/api/map/listings/{code}")
        assert d.status_code == 200 and d.json()["data"]["detail_source"] == "live_archived"

        sug = client.get("/api/map/suggest?q=翡翠")
        assert sug.status_code == 200 and len(sug.json()["data"]["items"]) >= 1
