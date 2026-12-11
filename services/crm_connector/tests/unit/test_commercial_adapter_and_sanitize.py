from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.domain.errors import (
    AuthenticationRequiredError,
    UpstreamInvalidInputError,
    UpstreamNotConfiguredError,
    UpstreamRateLimitedError,
)
from app.domain.models import (
    COMMERCIAL_SOURCE_ALIAS,
    COMMERCIAL_SOURCE_SYSTEM,
    CommercialContractConfig,
    CommercialListingFilters,
    ConnectionState,
)
from app.domain.providers.credential_store import ActiveCredential
from app.domain.providers.session_provider import AuthorizedRequest, UpstreamResponse
from app.infrastructure.commercial_adapter import (
    build_commercial_detail_request,
    build_commercial_filter_index_request,
    build_commercial_prospect_request,
    build_commercial_search_request,
    parse_commercial_filter_index,
    parse_commercial_house_detail,
    parse_commercial_house_page,
    raise_for_commercial_response,
)
from app.infrastructure.commercial_archive_sanitize import sanitize_commercial_archive_payload
from app.infrastructure.kecom_crm_client import KecomCrmClient
from app.infrastructure.kecom_qr_bootstrap import (
    _BUSINESS_COOKIE_NAMES,
    KeComQrBootstrapProvider,
)
from app.infrastructure.kecom_session_provider import (
    _COMPAT_COOKIES,
    KecomSessionProvider,
)
from app.infrastructure.settings import Settings


class _StubSession:
    def __init__(self) -> None:
        self.calls: list[AuthorizedRequest] = []
        self.responses: list[tuple[str, UpstreamResponse]] = []

    def enqueue(self, route: str, response: UpstreamResponse) -> None:
        self.responses.append((route, response))

    def status(self):  # pragma: no cover - not invoked directly here
        raise NotImplementedError

    def bound_principal(self):  # pragma: no cover
        return None

    def authorized_fetch(self, request: AuthorizedRequest) -> UpstreamResponse:
        self.calls.append(request)
        route, response = self.responses.pop(0)
        assert request.route == route
        return response


class _MemoryCredentialStore:
    def __init__(self, active: ActiveCredential) -> None:
        self.active: ActiveCredential | None = active
        self.saved: list[ActiveCredential] = []
        self.invalidated: list[tuple[str, str]] = []

    def load_active(self) -> ActiveCredential | None:
        return self.active

    def save(self, credential: ActiveCredential) -> None:
        self.saved.append(credential)
        self.active = credential

    def invalidate(self, session_id: str, reason: str) -> None:
        self.invalidated.append((session_id, reason))
        if self.active and self.active.session_id == session_id:
            self.active = None


class _StubBootstrapWithCommercial:
    def __init__(self, *, succeed_after: int = 0) -> None:
        self.commercial_exchange_calls = 0
        self.succeed_after = succeed_after
        self.fail_exchange = False

    def exchange_commercial_cookies(self, active: ActiveCredential) -> dict[str, str]:
        self.commercial_exchange_calls += 1
        if self.fail_exchange:
            return {}
        return {
            "crep-listing-token": f"REDACTED_COMMERCIAL_TOKEN_MEM_{self.commercial_exchange_calls}",
            "de_city_id": "510100",
            "de_role_id": "321",
        }


def test_default_commercial_contract_works_for_all_four_del_types() -> None:
    expected = [
        ("rental", "office", 13),
        ("sale", "office", 14),
        ("rental", "shop", 15),
        ("sale", "shop", 16),
    ]
    for trade_type, property_type, del_type in expected:
        req = build_commercial_search_request(
            CommercialListingFilters(trade_type=trade_type, property_type=property_type),
            CommercialContractConfig(),
        )
        assert req.route == "commercial.house_list"
        assert req.method == "GET"
        assert req.query == {
            "city_id": "510100",
            "del_type[0]": del_type,
            "page": 1,
            "page_count": 20,
            "status": 1,
        }

    # Explicit page_count=50 is allowed (verified against live API)
    req_50 = build_commercial_search_request(
        CommercialListingFilters(
            trade_type="rental",
            property_type="office",
            district_id="city:510100",
            page=51,
            page_size=50,
        ),
        None,
    )
    assert req_50.query["page"] == 51
    assert req_50.query["page_count"] == 50
    assert "district_id" not in req_50.query

    # Missing property_type fails cleanly instead of mixing office & shop
    with pytest.raises(UpstreamInvalidInputError):
        build_commercial_search_request(
            CommercialListingFilters(trade_type="rental", property_type=None),
            CommercialContractConfig(),
        )

    # Unverified real district_id fails closed unless explicitly configured
    with pytest.raises(UpstreamNotConfiguredError):
        build_commercial_search_request(
            CommercialListingFilters(
                trade_type="rental", property_type="office", district_id="23009111"
            ),
            CommercialContractConfig(),
        )


def test_parse_real_commercial_house_page_repro_and_all_four_types() -> None:
    # Lead reviewer repro #2: housedel_code != house_id, total_price is whole monthly rent
    sample_13 = {
        "list": [
            {
                "house_id": 90001,
                "housedel_code": 90002,
                "del_type": 13,
                "city_id": 510100,
                "area": 2000,
                "unit_price": 2.3,
                "month_price": 70,
                "total_price": 140000,
                "price_unit": 2,
                "status": 1,
                "rent_type": 2,
                "resblock_name": "SAMPLE",
                "district_id": 23009111,
                "floor": 12,
                "floor_type": "中层",
                "total_floor": 28,
                "house_name": "1208",
                "direction": ["南"],
                "tags": ["地铁旁"],
                "user_info": [{"name": "STAFF_A", "ucid": 999999}],
            }
        ],
        "total": 1,
        "kemis_code": 0,
    }
    page_13 = parse_commercial_house_page(
        sample_13,
        CommercialListingFilters(trade_type="rental", property_type="office"),
        "review",
    )
    row_13 = page_13.items[0]
    assert row_13.raw_listing_id == "90002"
    assert isinstance(row_13.raw_listing_id, str)
    assert row_13.listing_id == "rental:office:90002"
    assert row_13.trade_type == "rental"
    assert row_13.property_type == "office"
    assert row_13.del_type == 13
    assert row_13.city_code == "510100"
    assert row_13.district_id == "23009111"
    assert row_13.community == "SAMPLE"
    assert row_13.area_sqm == 2000.0
    assert row_13.monthly_rent_yuan == 140000.0
    assert row_13.total_price_yuan is None
    assert row_13.unit_price_yuan == 2.3
    assert row_13.month_price_yuan_per_sqm == 70.0
    assert row_13.floor_desc == "中层"
    assert row_13.total_floors == 28
    assert row_13.orientation == "南"
    assert row_13.source_system == COMMERCIAL_SOURCE_SYSTEM
    assert row_13.source_alias == COMMERCIAL_SOURCE_ALIAS

    # Other 3 verified types: 14 office sale, 15 shop rental, 16 shop sale
    for raw_row, exp_trade, exp_ptype, exp_rent, exp_sale in (
        (
            {
                "house_id": 91001,
                "housedel_code": 91002,
                "del_type": 14,
                "city_id": 510100,
                "area": 82.48,
                "unit_price": 9457,
                "month_price": 0,
                "total_price": 780000,
                "price_unit": 1,
                "status": 1,
                "resblock_name": "OFFICE_SALE_SAMPLE",
                "district_id": 23009111,
            },
            "sale",
            "office",
            None,
            780000.0,
        ),
        (
            {
                "house_id": 92001,
                "housedel_code": 92002,
                "del_type": 15,
                "city_id": 510100,
                "area": 48.38,
                "unit_price": 7.14,
                "month_price": 217.03,
                "total_price": 10500,
                "price_unit": 2,
                "status": 1,
                "resblock_name": "SHOP_RENT_SAMPLE",
                "district_id": 23009112,
            },
            "rental",
            "shop",
            10500.0,
            None,
        ),
        (
            {
                "house_id": 93001,
                "housedel_code": 93002,
                "del_type": 16,
                "city_id": 510100,
                "area": 75.69,
                "unit_price": 26424,
                "month_price": 0,
                "total_price": 2000000,
                "price_unit": 1,
                "status": 1,
                "resblock_name": "SHOP_SALE_SAMPLE",
                "district_id": 23009113,
            },
            "sale",
            "shop",
            None,
            2000000.0,
        ),
    ):
        page = parse_commercial_house_page(
            {"list": [raw_row], "total": 1, "kemis_code": 0},
            CommercialListingFilters(trade_type=exp_trade, property_type=exp_ptype),
            "r-1",
        )
        item = page.items[0]
        assert item.raw_listing_id == str(raw_row["housedel_code"])
        assert item.listing_id == f"{exp_trade}:{exp_ptype}:{raw_row['housedel_code']}"
        assert item.trade_type == exp_trade
        assert item.property_type == exp_ptype
        assert item.monthly_rent_yuan == exp_rent
        assert item.total_price_yuan == exp_sale


def test_commercial_detail_prospect_whitelist_and_dict_beijing_blocking() -> None:
    session = _StubSession()
    client = KecomCrmClient(session)

    # Real /api/user + /api/pc/permission/role/list
    session.enqueue(
        "commercial.user",
        UpstreamResponse(
            status_code=200,
            body={
                "code": 100000,
                "data": {
                    "city_id": "110000",
                    "city_name": "北京",
                    "env": "prod",
                    "token": "SECRET_CREP_TOKEN",
                },
            },
        ),
    )
    session.enqueue(
        "commercial.role_list",
        UpstreamResponse(
            status_code=200,
            body={"code": 100000, "data": {"role_list": [{"id": "10"}]}},
        ),
    )
    ctx = client.get_commercial_user_context()
    assert ctx.city_id == "110000"
    assert ctx.has_token is True
    assert ctx.role_count == 1
    assert "SECRET_CREP_TOKEN" not in str(ctx)

    # dict/listForIndex returns Beijing regions even for city 510100 -> regions blocked, non-regions kept
    req_dict = build_commercial_filter_index_request()
    assert req_dict.route == "commercial.dict_index"
    assert req_dict.query["del_type[0]"] == 13
    options = parse_commercial_filter_index(
        {
            "rent": {
                "region": [
                    {"value": "", "label": "不限"},
                    {"value": 23008614, "label": "东城区"},
                    {"value": 23008613, "label": "朝阳区"},
                ],
                "area": {
                    "label": "面积",
                    "options": [{"value": "0-100", "label": "100㎡以下"}],
                },
                "direction": [{"value": "南", "label": "朝南"}],
            }
        }
    )
    assert len(options) == 1
    rent_children = {c.key: c for c in options[0].children}
    assert rent_children["region"].blocked is True
    assert rent_children["region"].children == ()
    assert "东城区" not in str(options)
    assert rent_children["area"].blocked is False
    assert [c.name for c in rent_children["area"].children] == ["100㎡以下"]
    assert rent_children["direction"].blocked is False

    # Detail + Prospect real routes and whitelist extraction
    session.enqueue(
        "commercial.basic_info",
        UpstreamResponse(
            status_code=200,
            body={
                "code": 100000,
                "data": {
                    "housedel_code": 90002,
                    "del_type": 13,
                    "online_status": 1,
                    "rent_type": 2,
                    "kemis_code": 0,
                    "house_info": {
                        "resblock_name": "天府国际大厦",
                        "room_size": 2000,
                        "direction": "南",
                        "fixtures_desc": "精装",
                        "floor_type": "中层",
                        "total_floor": 28,
                        "price_info": {
                            "total_price": 140000,
                            "total_price_unit": 2,
                            "total_price_unit_desc": "元/月",
                            "rent_price": 70,
                            "rent_price_unit": 2,
                            "rent_price_unit_desc": "元/㎡/月",
                        },
                        "floor": [{"floor_id": 1, "floor_name": "12", "physical_floor": 12, "signal_floor": "12"}],
                        "house": [{"house_id": 90001, "house_name": "1208"}],
                        "unit": {"unit_id": 7, "unit_name": "1单元", "total_floor": 28},
                    },
                    "delegate_info": {"del_status_desc": "有效", "del_source_desc": "门店"},
                    "division_info": {"division_type": 1, "division_type_desc": "不可分割"},
                    "creator_info": {"ucid": 123456, "user_name": "CREATOR_SENSITIVE"},
                    "holder_info": {"ucid": 654321, "user_name": "HOLDER_SENSITIVE"},
                    "show_info": {
                        "is_show": True,
                        "show_data": {
                            "tags": ["可注册", "近地铁"],
                            "district_name": "高新区",
                            "bizcircle_name": "金融城",
                        },
                    },
                },
            },
        ),
    )
    session.enqueue(
        "commercial.prospect_detail",
        UpstreamResponse(
            status_code=200,
            body={
                "code": 100000,
                "data": {
                    "errno": 0,
                    "errmsg": "",
                    "data": {
                        "image_list": [
                            {
                                "type": 1,
                                "desc": "户型图",
                                "src": "https://img.ljcdn.com/comm/90002_fp.jpg",
                                "flag": 1,
                                "is_main": 0,
                            },
                            {
                                "type": 2,
                                "desc": "办公区",
                                "src": "https://img.ljcdn.com/comm/90002_office.jpg",
                                "flag": 1,
                                "is_main": 1,
                            },
                        ],
                        "upload_info": {"uploader_name": "PHOTO_STAFF", "upload_time": "2026-11-30"},
                    },
                },
            },
        ),
    )
    detail = client.get_commercial_listing_detail(
        "rental:office:90002", trade_type="rental", property_type="office", del_type=13
    )
    assert session.calls[-2].route == "commercial.basic_info"
    assert session.calls[-2].query == {"housedel_code": "90002", "del_type": 13}
    assert session.calls[-1].route == "commercial.prospect_detail"
    assert session.calls[-1].query == {"housedel_code": "90002"}
    assert detail.raw_listing_id == "90002"
    assert detail.listing_id == "rental:office:90002"
    assert detail.del_type == 13
    assert detail.community == "天府国际大厦"
    assert detail.area_sqm == 2000.0
    assert detail.monthly_rent_yuan == 140000.0
    assert detail.unit_price_yuan == 70.0
    assert detail.floor_desc == "中层"
    assert detail.total_floors == 28
    assert detail.fitment_desc == "精装"
    assert detail.floor_plan_images == ("https://img.ljcdn.com/comm/90002_fp.jpg",)
    assert detail.title_image_url == "https://img.ljcdn.com/comm/90002_office.jpg"
    assert [(p.kind, p.room_name) for p in detail.photos] == [
        ("floor_plan", "户型图"),
        ("real_photo", "办公区"),
    ]
    serialized_detail = json.dumps(detail.__dict__, default=str, ensure_ascii=False)
    for forbidden in (
        "CREATOR_SENSITIVE",
        "HOLDER_SENSITIVE",
        "PHOTO_STAFF",
        "1208",
        "1单元",
        "physical_floor",
        "floor_name",
        "house_name",
        "unit_name",
    ):
        assert forbidden not in serialized_detail

    # Non-yuan / unit-price protection: unit price never overwrites monthly_rent_yuan, no guessed conversion
    unit_mismatch_detail = parse_commercial_house_detail(
        {
            "housedel_code": 90003,
            "del_type": 15,
            "house_info": {
                "room_size": 50,
                "price_info": {
                    "total_price": 1.2,
                    "total_price_unit_desc": "万元/月",
                    "rent_price": 8.0,
                    "rent_price_unit_desc": "元/㎡/天",
                },
            },
        },
        listing_id="90003",
        trade_type="rental",
        property_type="shop",
    )
    assert unit_mismatch_detail.monthly_rent_yuan is None
    assert unit_mismatch_detail.unit_price_yuan == 8.0

    # Error mapping including 100302 & 429 & 100001
    with pytest.raises(AuthenticationRequiredError):
        raise_for_commercial_response(
            UpstreamResponse(
                status_code=200,
                body={"code": 100302, "errno": 10030201, "data": "https://login.ke.com/"},
            ),
            route="commercial.house_list",
        )
    with pytest.raises(UpstreamRateLimitedError) as exc_429:
        raise_for_commercial_response(
            UpstreamResponse(status_code=429, body=None, retry_after_seconds=45.0),
            route="commercial.house_list",
        )
    assert exc_429.value.retry_after_seconds == 45.0
    with pytest.raises(UpstreamInvalidInputError):
        raise_for_commercial_response(
            UpstreamResponse(status_code=200, body={"code": 100001, "msg": "bad filter"}),
            route="commercial.house_list",
        )


def test_commercial_sanitizer_preserves_ids_urls_and_strips_sensitive_fields() -> None:
    # Lead reviewer repro #3: phone-like ID and URL must stay intact while PII/floor/house drop
    repro = {
        "listing_id": "13800138000",
        "raw_listing_id": "13800138000",
        "photos": [{"url": "https://img.ljcdn.com/13800138000.jpg"}],
        "holder_info": {"ucid": 123, "user_name": "TEST_EMPLOYEE"},
        "creator_info": {"ucid": 456, "user_name": "CREATOR_EMP"},
        "upload_info": {"uploader_name": "UPLOADER_EMP"},
        "user_info": [{"name": "LIST_EMP", "ucid": 789}],
        "house_info": {
            "floor": [{"physical_floor": 2, "floor_name": "2"}],
            "house": [{"house_name": "101"}],
            "unit": {"unit_id": 9, "unit_name": "2单元"},
            "floor_type": "中层",
            "total_floor": 20,
        },
        "attributes": [
            ["room_size", "2000"],
            ["physical_floor", "2"],
            ["house_name", "101"],
            ["user_name", "TEST_EMPLOYEE"],
            ["floor_type", "中层"],
        ],
        "remark": "联系13800138999带Bearer eyJsecret 查看",
    }
    cleaned = sanitize_commercial_archive_payload(repro)
    assert cleaned["listing_id"] == "13800138000"
    assert cleaned["raw_listing_id"] == "13800138000"
    assert cleaned["photos"] == [{"url": "https://img.ljcdn.com/13800138000.jpg"}]
    assert cleaned["house_info"] == {"floor_type": "中层", "total_floor": 20}
    assert cleaned["attributes"] == [["room_size", "2000"], ["floor_type", "中层"]]
    assert "13800138999" not in cleaned["remark"]
    assert "eyJsecret" not in cleaned["remark"]

    serialized = json.dumps(cleaned, ensure_ascii=False)
    for forbidden in (
        "holder_info",
        "creator_info",
        "upload_info",
        "user_info",
        "TEST_EMPLOYEE",
        "CREATOR_EMP",
        "UPLOADER_EMP",
        "LIST_EMP",
        "physical_floor",
        "floor_name",
        "house_name",
        "unit_name",
        "101",
        "2单元",
    ):
        assert forbidden not in serialized


def test_commercial_cookie_isolation_lazy_cas_and_100302_without_revoking_crm_session() -> None:
    # Ensure commercial cookies are NOT in shared compat/bootstrap sets
    for cookie_name in ("crep-listing-token", "de_city_id", "de_role_id", "de_role_id_list", "de_uc_id"):
        assert cookie_name not in _COMPAT_COOKIES
        assert cookie_name not in _BUSINESS_COOKIE_NAMES

    now = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)
    active = ActiveCredential(
        session_id="sess-1",
        employee_principal="emp-masked",
        credential_material=json.dumps(
            {
                "TGC": "TGT-MEM-ONLY",
                "puzu_lease_token": "pz-tok",
                "UCID": "100000003",
                "saas_token": "saas-tok",
                "HOUSEJSESSIONID": "house-tok",
                "lianjia_trusteeship_token": "tg-tok",
                "lianjia_ssid": "ssid-1",
            }
        ).encode("utf-8"),
        expires_at=now + timedelta(hours=2),
        credential_version=1,
        refresh_material=json.dumps({"TGC": "TGT-MEM-ONLY"}).encode("utf-8"),
    )
    store = _MemoryCredentialStore(active)
    bootstrap = _StubBootstrapWithCommercial()
    seen_requests: list[tuple[str, str, str]] = []
    commercial_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.url.host, request.url.path, request.headers.get("cookie", "")))
        if request.url.host == "listing-de.ke.com":
            commercial_calls["n"] += 1
            if commercial_calls["n"] == 2:
                # Simulate commercial session expiry (100302) -> triggers clear + single re-exchange
                return httpx.Response(
                    200,
                    json={"code": 100302, "errno": 10030201, "data": "https://login.ke.com/"},
                )
            if request.url.path == "/api/pc/kemis/pc/house/list" and commercial_calls["n"] >= 4:
                # Persistent commercial auth failure on a subsequent call
                return httpx.Response(
                    200,
                    json={"code": 100302, "errno": 10030201, "data": "https://login.ke.com/"},
                )
            return httpx.Response(200, json={"code": 100000, "data": {"list": [], "total": 0}})
        return httpx.Response(200, json={"code": 100000, "data": {"list": [], "totalCount": 0}})

    settings = Settings(
        upstream_profile="kecom-prod",
        crm_commercial_origin="https://listing-de.ke.com",
    )
    provider = KecomSessionProvider(
        settings,
        store,
        bootstrap,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=lambda: now,
    )

    # 1) Commercial request lazily exchanges commercial cookies; residential cookies stay off listing-de
    r1 = provider.authorized_fetch(
        AuthorizedRequest(route="commercial.dict_index", method="GET", query={}, body=None, request_id="r-1")
    )
    assert r1.status_code == 200
    assert bootstrap.commercial_exchange_calls == 1
    assert store.saved == []
    assert "crep-listing-token=REDACTED_COMMERCIAL_TOKEN_MEM_1" in seen_requests[-1][2]
    assert "puzu_lease_token" not in seen_requests[-1][2]

    # 2) Non-commercial routes NEVER receive crep-listing-token or de_*
    for route in ("rental_listing.search", "sale_listing.search", "trusteeship.get_detail"):
        provider.authorized_fetch(
            AuthorizedRequest(route=route, method="GET", query={}, body=None, request_id=f"r-{route}")
        )
        cookie_hdr = seen_requests[-1][2]
        assert "crep-listing-token" not in cookie_hdr
        assert "de_city_id" not in cookie_hdr
        assert "de_role_id" not in cookie_hdr

    # 3) 100302 on commercial clears stale cache and re-exchanges once, then succeeds
    r2 = provider.authorized_fetch(
        AuthorizedRequest(route="commercial.house_list", method="GET", query={}, body=None, request_id="r-2")
    )
    assert r2.status_code == 200
    assert bootstrap.commercial_exchange_calls == 2
    assert "REDACTED_COMMERCIAL_TOKEN_MEM_2" in seen_requests[-1][2]

    # 4) Persistent commercial 100302 raises AuthenticationRequiredError WITHOUT revoking healthy CRM session
    with pytest.raises(AuthenticationRequiredError):
        provider.authorized_fetch(
            AuthorizedRequest(route="commercial.house_list", method="GET", query={}, body=None, request_id="r-3")
        )
    assert store.active is active
    assert store.invalidated == []
    assert provider.status().state == ConnectionState.READY

    # Healthy residential route still succeeds immediately afterwards
    r_rent = provider.authorized_fetch(
        AuthorizedRequest(route="rental_listing.search", method="GET", query={}, body=None, request_id="r-4")
    )
    assert r_rent.status_code == 200


def test_bootstrap_establish_business_session_has_no_unconditional_commercial_hop() -> None:
    requested_services: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login":
            service = request.url.params.get("service", "")
            requested_services.append(service)
            if "lease.example.test" in service:
                return httpx.Response(
                    302,
                    headers={"location": "https://lease.example.test/login?ticket=ST-1"},
                )
            if "house.link.lianjia.com" in service:
                return httpx.Response(
                    302,
                    headers={"location": "https://house.link.lianjia.com/shiro-cas?ticket=ST-2"},
                )
            if "trusteeship.example.test" in service:
                return httpx.Response(
                    302,
                    headers={"location": "https://trusteeship.example.test/login?ticket=ST-3"},
                )
            if "listing-de.ke.com" in service:
                return httpx.Response(
                    302,
                    headers={"location": "https://listing-de.ke.com/login?ticket=ST-4"},
                )
        if request.url.host == "lease.example.test" and request.url.path == "/login":
            return httpx.Response(
                200,
                headers=[
                    ("set-cookie", "puzu_lease_token=p1; Path=/"),
                    ("set-cookie", "UCID=u1; Path=/"),
                ],
                text="ok",
            )
        if request.url.host == "house.link.lianjia.com" and request.url.path == "/shiro-cas":
            return httpx.Response(200, headers=[("set-cookie", "saas_token=s1; Path=/")], text="ok")
        if request.url.host == "trusteeship.example.test" and request.url.path == "/login":
            return httpx.Response(
                200, headers=[("set-cookie", "lianjia_trusteeship_token=t1; Path=/")], text="ok"
            )
        if request.url.host == "listing-de.ke.com" and request.url.path == "/login":
            return httpx.Response(
                200,
                headers=[
                    ("set-cookie", "crep-listing-token=comm-mem-1; Path=/"),
                    ("set-cookie", "de_city_id=510100; Path=/"),
                ],
                text="ok",
            )
        return httpx.Response(200, text="ok")

    settings = Settings(
        crm_login_base="https://login.ke.com.test",
        crm_business_origin="https://lease.example.test",
        crm_trusteeship_origin="https://trusteeship.example.test",
        crm_commercial_origin="https://listing-de.ke.com",
    )
    provider = KeComQrBootstrapProvider(
        settings,
        client=httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False),
    )
    provider._seed_cookies("https://login.ke.com.test", {"TGC": "TGT-TEST"})  # noqa: SLF001
    business, refresh = provider._establish_business_session()  # noqa: SLF001
    assert not any("listing-de.ke.com" in svc for svc in requested_services)
    assert "crep-listing-token" not in business

    # Lazy exchange works on demand when commercial routes need it
    active = ActiveCredential(
        session_id="s1",
        employee_principal="u1",
        credential_material=json.dumps(business).encode("utf-8"),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        credential_version=1,
        refresh_material=json.dumps({"TGC": "TGT-TEST"}).encode("utf-8"),
    )
    comm_cookies = provider.exchange_commercial_cookies(active)
    assert comm_cookies["crep-listing-token"] == "comm-mem-1"
    assert comm_cookies["de_city_id"] == "510100"
    provider.close()
