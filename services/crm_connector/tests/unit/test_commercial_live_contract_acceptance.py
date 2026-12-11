"""Independent regressions derived from observed listing-de responses."""
from __future__ import annotations

import pytest

from app.domain.models import CommercialContractConfig, CommercialListingFilters
from app.infrastructure.commercial_adapter import (
    build_commercial_search_request, parse_commercial_house_page,
)
from app.infrastructure.commercial_archive_sanitize import sanitize_commercial_archive_payload


@pytest.mark.parametrize("trade,kind,del_type", [
    ("rental", "office", 13), ("sale", "office", 14),
    ("rental", "shop", 15), ("sale", "shop", 16),
])
def test_observed_commercial_contract_defaults_and_identity(trade, kind, del_type):
    filters = CommercialListingFilters(
        trade_type=trade, property_type=kind, city_code="510100", page=51, page_size=50,
    )
    request = build_commercial_search_request(filters, CommercialContractConfig())
    assert str(request.query["city_id"]) == "510100"
    assert str(request.query["del_type[0]"]) == str(del_type)
    assert int(request.query["page"]) == 51
    assert int(request.query["page_count"]) == 50

    # house_id identifies the physical asset; housedel_code identifies its listing.
    observed = {
        "house_id": 90001, "housedel_code": 90002, "del_type": del_type,
        "city_id": 510100, "area": 2000, "unit_price": 2.3, "month_price": 70,
        "total_price": 140000, "price_unit": 2, "status": 1, "rent_type": 2,
        "resblock_name": "SAMPLE", "district_id": 23009111,
        "image": "https://img.ljcdn.com/sample-cover.jpg",
    }
    page = parse_commercial_house_page(
        {"list": [observed], "total": 1, "kemis_code": 0}, filters, "observed-contract",
    )
    assert len(page.items) == 1
    item = page.items[0]
    assert item.raw_listing_id == "90002"
    assert item.listing_id
    assert item.property_type == kind
    assert item.trade_type == trade
    assert str(item.city_code) == "510100"
    assert item.area_sqm == 2000
    if trade == "rental":
        assert item.monthly_rent_yuan == 140000
    else:
        assert item.total_price_yuan == 140000


def test_identity_and_media_urls_survive_privacy_filter():
    value = {
        "listing_id": "13800138000",
        "photos": [{"url": "https://img.ljcdn.com/13800138000.jpg"}],
        "holder_info": {"ucid": 123, "user_name": "TEST_EMPLOYEE"},
        "house_info": {
            "floor": [{"physical_floor": 2, "floor_name": "2"}],
            "house": [{"house_name": "101"}],
            "total_floor": 20, "floor_type": "低楼层",
        },
    }
    clean = sanitize_commercial_archive_payload(value)
    assert clean["listing_id"] == value["listing_id"]
    assert clean["photos"][0]["url"] == value["photos"][0]["url"]
    assert "holder_info" not in clean
    assert "floor" not in clean.get("house_info", {})
    assert "house" not in clean.get("house_info", {})
    assert clean["house_info"]["total_floor"] == 20
    assert clean["house_info"]["floor_type"] == "低楼层"


def test_verified_deep_pagination_has_no_default_residential_cap():
    from app.infrastructure.commercial_archive_plan import last_page
    assert last_page(12530, 50) >= 251


def test_all_four_business_types_keep_same_raw_id_distinct():
    identities = set()
    for trade, kind, del_type in [
        ("rental", "office", 13), ("sale", "office", 14),
        ("rental", "shop", 15), ("sale", "shop", 16),
    ]:
        filters = CommercialListingFilters(trade_type=trade, property_type=kind)
        page = parse_commercial_house_page({"list": [{
            "house_id": 90001, "housedel_code": 90002, "del_type": del_type,
            "city_id": 510100, "area": 100, "total_price": 10000,
        }], "total": 1, "kemis_code": 0}, filters, "identity-isolation")
        identities.add(page.items[0].listing_id)
    assert len(identities) == 4
