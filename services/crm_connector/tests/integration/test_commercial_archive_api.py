from __future__ import annotations

import json
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from app.application.commercial_archive import CommercialArchiveRunner
from app.domain.models import (
    ConnectionState,
    Principal,
    ProviderStatus,
)
from app.domain.providers.session_provider import AuthorizedRequest, UpstreamResponse
from app.infrastructure.archive_vision_store import ArchiveVisionStore
from app.infrastructure.commercial_archive_store import CommercialArchiveStore
from app.infrastructure.settings import Settings
from app.main import create_app


NOW = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)  # 14:00 Asia/Shanghai


class _StubSession:
    def __init__(self) -> None:
        self.calls: list[AuthorizedRequest] = []
        self.responses: list[tuple[str, int, object]] = []

    def enqueue(self, route: str, status: int, body: object) -> None:
        self.responses.append((route, status, body))

    def status(self) -> ProviderStatus:
        return ProviderStatus(ConnectionState.READY, "stub ready")

    def bound_principal(self) -> Principal | None:
        return None

    def authorized_fetch(self, request: AuthorizedRequest) -> UpstreamResponse:
        self.calls.append(request)
        route, status, body = self.responses.pop(0)
        assert request.route == route
        return UpstreamResponse(status_code=status, body=body)


def _commercial_settings(tmp_path, **overrides: object) -> Settings:
    base: dict[str, object] = {
        "upstream_profile": "kecom-prod",
        "credential_store_path": str(tmp_path / "cred.bin"),
        "bound_employee_principal": "100000003",
        "qr_login_auto_start": False,
        "rental_archive_enabled": False,
        "sale_archive_enabled": False,
        "commercial_rental_archive_enabled": True,
        "commercial_sale_archive_enabled": True,
        "rental_archive_db_path": str(tmp_path / "rental.sqlite3"),
        "sale_archive_db_path": str(tmp_path / "sale.sqlite3"),
        "commercial_rental_archive_db_path": str(tmp_path / "commercial_rental.sqlite3"),
        "commercial_sale_archive_db_path": str(tmp_path / "commercial_sale.sqlite3"),
        "commercial_rental_archive_list_delay_min_seconds": 0.0,
        "commercial_rental_archive_list_delay_max_seconds": 0.0,
        "commercial_rental_archive_detail_delay_min_seconds": 0.0,
        "commercial_rental_archive_detail_delay_max_seconds": 0.0,
        "commercial_rental_archive_pause_seconds_min": 0.0,
        "commercial_rental_archive_pause_seconds_max": 0.0,
        "commercial_sale_archive_list_delay_min_seconds": 0.0,
        "commercial_sale_archive_list_delay_max_seconds": 0.0,
        "commercial_sale_archive_detail_delay_min_seconds": 0.0,
        "commercial_sale_archive_detail_delay_max_seconds": 0.0,
        "commercial_sale_archive_pause_seconds_min": 0.0,
        "commercial_sale_archive_pause_seconds_max": 0.0,
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _wired_commercial_app(session: _StubSession, tmp_path, **overrides: object):
    from unittest.mock import patch
    settings = _commercial_settings(tmp_path, **overrides)
    # The test drives each tick explicitly. Factory threads must not depend on wall-clock work hours.
    with patch.object(CommercialArchiveRunner, "start", lambda self: None):
        app = create_app(settings)
    app.state.crm_commercial_rental_archive_runner.stop()
    app.state.crm_commercial_sale_archive_runner.stop()
    app.state.crm_session_provider = session
    svc = app.state.crm_connector_service
    svc._session_provider = session  # type: ignore[attr-defined]
    svc._crm_client._session = session  # type: ignore[attr-defined]
    # Note: NO manual CommercialContractConfig override — default verified contract runs directly!
    app.state.crm_commercial_rental_archive_runner = CommercialArchiveRunner(
        settings,
        svc,
        CommercialArchiveStore(settings.commercial_rental_archive_db_path, trade_type="rental"),
        trade_type="rental",
        sleep=lambda _: None,
        now=lambda: NOW,
        uniform=lambda lo, _: lo,
    )
    app.state.crm_commercial_sale_archive_runner = CommercialArchiveRunner(
        settings,
        svc,
        CommercialArchiveStore(settings.commercial_sale_archive_db_path, trade_type="sale"),
        trade_type="sale",
        sleep=lambda _: None,
        now=lambda: NOW,
        uniform=lambda lo, _: lo,
    )
    return app, TestClient(app)


def test_default_disabled_commercial_endpoints_and_modules(tmp_path) -> None:
    app = create_app(
        _commercial_settings(
            tmp_path,
            commercial_rental_archive_enabled=False,
            commercial_sale_archive_enabled=False,
        )
    )
    assert app.state.crm_commercial_rental_archive_runner.running is False
    assert app.state.crm_commercial_sale_archive_runner.running is False
    client = TestClient(app)

    mods = client.get("/api/v1/modules").json()
    by_id = {m["module_id"]: m for m in mods}
    assert by_id["property.commercial"]["status"] == "implemented"
    assert by_id["property.commercial.rental_archive"]["status"] == "implemented"
    assert by_id["property.commercial.sale_archive"]["status"] == "implemented"

    for biz in ("commercial_rental", "commercial_sale"):
        resp = client.get(f"/api/v1/archive/{biz}/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["enabled"] is False
        assert body["source_system"] == "listing-de.ke.com"
        assert body["source_alias"] == "zhenzhu.ke.com"
        assert body["districts"] == []


def test_commercial_api_real_contract_list_detail_photos_dashboard_and_vision(tmp_path, monkeypatch) -> None:
    session = _StubSession()
    app, client = _wired_commercial_app(session, tmp_path)

    # Filter options endpoint blocks Beijing regions while preserving non-region filters
    session.enqueue(
        "commercial.dict_index",
        200,
        {
            "code": 100000,
            "data": {
                "rent": {
                    "region": [{"value": 23008614, "label": "东城区"}],
                    "area": {"label": "面积", "options": [{"value": "0-100", "label": "100㎡以下"}]},
                }
            },
        },
    )
    f_resp = client.get("/api/v1/listings/commercial/filter-options")
    assert f_resp.status_code == 200
    f_json = f_resp.json()
    assert "东城区" not in json.dumps(f_json, ensure_ascii=False)
    children_by_key = {c["key"]: c for c in f_json[0]["children"]}
    assert children_by_key["region"]["blocked"] is True
    assert children_by_key["region"]["children"] == []
    assert children_by_key["area"]["children"][0]["name"] == "100㎡以下"

    # Commercial rental list tick (del_type=13 office rental, real snake_case schema, same raw code 13800138000!)
    session.enqueue(
        "commercial.house_list",
        200,
        {
            "code": 100000,
            "data": {
                "kemis_code": 0,
                "total": 1,
                "list": [
                    {
                        "house_id": 90001,
                        "housedel_code": 13800138000,
                        "del_type": 13,
                        "city_id": 510100,
                        "district_id": 23009111,
                        "resblock_name": "金融城广场",
                        "area": 2000,
                        "unit_price": 2.3,
                        "month_price": 70,
                        "total_price": 140000,
                        "price_unit": 2,
                        "status": 1,
                        "floor": 18,
                        "floor_type": "中层",
                        "total_floor": 32,
                        "house_name": "1804",
                        "user_info": [{"name": "TEST_STAFF", "ucid": 1000999}],
                    }
                ],
            },
        },
    )
    r_tick_list = client.post("/api/v1/archive/commercial_rental/tick")
    assert r_tick_list.status_code == 200
    assert r_tick_list.json()["did_work"] is True
    assert session.calls[-1].query == {
        "city_id": "510100",
        "del_type[0]": 13,
        "page": 1,
        "page_count": 50,
        "status": 1,
    }

    # Detail tick hits /api/pc/delegate/basic/info + /api/pc/prospect/detail/info
    session.enqueue(
        "commercial.basic_info",
        200,
        {
            "code": 100000,
            "data": {
                "housedel_code": 13800138000,
                "del_type": 13,
                "kemis_code": 0,
                "house_info": {
                    "resblock_name": "金融城广场",
                    "room_size": 2000,
                    "direction": "南",
                    "fixtures_desc": "精装",
                    "floor_type": "中层",
                    "total_floor": 32,
                    "price_info": {
                        "total_price": 140000,
                        "total_price_unit_desc": "元/月",
                        "rent_price": 70,
                        "rent_price_unit_desc": "元/㎡/月",
                    },
                    "floor": [{"physical_floor": 18, "floor_name": "18"}],
                    "house": [{"house_name": "1804"}],
                },
                "holder_info": {"ucid": 123, "user_name": "HOLDER_EMP"},
            },
        },
    )
    session.enqueue(
        "commercial.prospect_detail",
        200,
        {
            "code": 100000,
            "data": {
                "errno": 0,
                "errmsg": "",
                "data": {
                    "image_list": [
                        {
                            "type": 1,
                            "desc": "户型图",
                            "src": "https://img.ljcdn.com/comm_rent/13800138000_fp.jpg",
                            "flag": 1,
                            "is_main": 0,
                        },
                        {
                            "type": 2,
                            "desc": "办公区",
                            "src": "https://img.ljcdn.com/comm_rent/13800138000.jpg",
                            "flag": 1,
                            "is_main": 1,
                        },
                    ],
                    "upload_info": {"uploader_name": "PHOTO_EMP"},
                },
            },
        },
    )
    r_tick_detail = client.post("/api/v1/archive/commercial_rental/tick")
    assert r_tick_detail.status_code == 200
    assert r_tick_detail.json()["detail_listing_id"] == "rental:office:13800138000"

    # Commercial sale tick returns office sale under the exact same raw housedel_code 13800138000
    session.enqueue(
        "commercial.house_list",
        200,
        {
            "code": 100000,
            "data": {
                "kemis_code": 0,
                "total": 1,
                "list": [
                    {
                        "house_id": 91001,
                        "housedel_code": 13800138000,
                        "del_type": 14,
                        "city_id": 510100,
                        "district_id": 23009111,
                        "resblock_name": "天府五街中心",
                        "area": 210.0,
                        "unit_price": 20000,
                        "month_price": 0,
                        "total_price": 4200000,
                        "price_unit": 1,
                        "floor_type": "高层",
                        "total_floor": 30,
                    }
                ],
            },
        },
    )
    s_tick = client.post("/api/v1/archive/commercial_sale/tick")
    assert s_tick.status_code == 200
    assert s_tick.json()["did_work"] is True
    assert session.calls[-1].query["del_type[0]"] == 14

    # Listings & detail endpoints preserve trade/property isolation, phone-like ID/URL, and strip PII
    rent_page = client.get("/api/v1/archive/commercial_rental/listings?property_type=office").json()
    assert rent_page["total"] == 1
    assert rent_page["items"][0]["listing_id"] == "rental:office:13800138000"
    assert rent_page["items"][0]["raw_listing_id"] == "13800138000"
    assert rent_page["items"][0]["del_type"] == 13
    assert rent_page["items"][0]["source_system"] == "listing-de.ke.com"

    # Lookup works by both composite ID and raw housedel_code
    rent_detail = client.get("/api/v1/archive/commercial_rental/listings/13800138000").json()
    assert rent_detail["listing_id"] == "rental:office:13800138000"
    assert rent_detail["payload"]["list"]["monthly_rent_yuan"] == 140000.0
    assert rent_detail["payload"]["detail"]["floor_plan_image_url"] == "https://img.ljcdn.com/comm_rent/13800138000_fp.jpg"
    assert rent_detail["payload"]["detail"]["title_image_url"] == "https://img.ljcdn.com/comm_rent/13800138000.jpg"
    serialized = json.dumps(rent_detail, ensure_ascii=False)
    for forbidden in ("1804", "TEST_STAFF", "HOLDER_EMP", "PHOTO_EMP", "1000999", "physical_floor"):
        assert forbidden not in serialized

    sale_detail = client.get("/api/v1/archive/commercial_sale/listings/sale:office:13800138000").json()
    assert sale_detail["trade_type"] == "sale"
    assert sale_detail["property_type"] == "office"
    assert sale_detail["payload"]["list"]["total_price_yuan"] == 4200000.0

    # Dashboard & issues & legacy compatibility
    r_dash = client.get("/api/v1/archive/commercial_rental/dashboard").json()
    s_dash = client.get("/api/v1/archive/commercial_sale/dashboard").json()
    assert r_dash["trade_type"] == "rental"
    assert r_dash["last_run_coverage_status"] == "full"
    assert s_dash["trade_type"] == "sale"
    assert r_dash["dashboard"]["totals"]["active"] == 1
    assert s_dash["dashboard"]["totals"]["active"] == 1
    assert client.get("/api/v1/archive/commercial_rental/issues").status_code == 200
    assert client.get("/api/v1/archive/rental/status").status_code == 200
    assert client.get("/api/v1/archive/sale/status").status_code == 200

    html = client.get("/archive").text
    assert 'id="tab-commercial_rental"' in html
    assert 'id="tab-commercial_sale"' in html

    vision_db = tmp_path / "vision.sqlite3"
    v_store = ArchiveVisionStore(vision_db)
    v_store.upsert_listing_vision(
        "commercial_rental",
        "rental:office:13800138000",
        {
            "floor_plan_status": "ok",
            "vision_status": "ready",
            "use_kind": "写字楼",
            "model_id": "m",
            "prompt_version": "p",
            "schema_version": "1",
            "rules_version": "1",
            "labeled_at": "2026-11-30T00:00:00Z",
        },
    )
    monkeypatch.setenv("CC_ARCHIVE_VISION_DB_PATH", str(vision_db))
    v_resp = client.get("/api/v1/archive/vision/status")
    assert v_resp.status_code == 200
    businesses = v_resp.json()["businesses"]
    assert businesses["commercial_rental"]["source_active"] == 1
    assert businesses["commercial_rental"]["stored_listing_results"] == 1
    assert businesses["commercial_sale"]["source_active"] == 1
