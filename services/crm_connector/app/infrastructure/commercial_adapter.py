"""Commercial (listing-de.ke.com / zhenzhu.ke.com) adapter helpers & parsers.

Backed by observed live evidence in
``docs/commercial-archive-grounding-for-implementation-2026-11-30.md`` and
``docs/commercial-archive-contract-evidence-2026-11-30.json``:
- List: ``GET /api/pc/kemis/pc/house/list`` (``city_id``, ``del_type[0]`` in
  13/14/15/16, ``page``, ``page_count``, ``status=1``)
- Detail: ``GET /api/pc/delegate/basic/info`` (``housedel_code``, ``del_type``)
- Photos: ``GET /api/pc/prospect/detail/info`` (``housedel_code``)
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.domain.errors import (
    AuthenticationRequiredError,
    UpstreamChangedError,
    UpstreamInvalidInputError,
    UpstreamNotConfiguredError,
    UpstreamRateLimitedError,
)
from app.domain.models import (
    COMMERCIAL_DEL_TYPE_BY_PAIR,
    COMMERCIAL_LABEL_BY_DEL_TYPE,
    COMMERCIAL_PAIR_BY_DEL_TYPE,
    COMMERCIAL_SOURCE_ALIAS,
    COMMERCIAL_SOURCE_SYSTEM,
    CommercialContractConfig,
    CommercialFilterOption,
    CommercialListing,
    CommercialListingDetail,
    CommercialListingFilters,
    CommercialListingPage,
    CommercialPhoto,
    CommercialUserContext,
    make_commercial_listing_id,
    parse_commercial_listing_id,
)
from app.domain.providers.session_provider import AuthorizedRequest, UpstreamResponse

_CDN_IMAGE_BASE = "https://img.ljcdn.com"
_OK_CODES = (100000, 0, "100000", "0")
_AUTH_CODES = frozenset({401, "401", 403, "403", 31002, "31002", 100302, "100302"})
_AUTH_ERRNOS = frozenset({401, "401", 403, "403", 31002, "31002", 100302, "100302", 10030201, "10030201"})

_REGION_GROUP_KEYS = frozenset({
    "region",
    "regions",
    "district",
    "districts",
    "district_id",
    "district_list",
    "levleslink",
    "区域",
    "城区",
    "行政区",
})

_BEIJING_DISTRICT_LABELS = frozenset({
    "东城区",
    "西城区",
    "朝阳区",
    "海淀区",
    "丰台区",
    "石景山区",
    "通州区",
    "昌平区",
    "大兴区",
    "北京经济技术开发区",
    "顺义区",
    "房山区",
    "门头沟区",
    "平谷区",
    "怀柔区",
    "密云区",
    "延庆区",
})

_BEIJING_DISTRICT_IDS = frozenset({
    "23008611",
    "23008613",
    "23008614",
    "23008615",
    "23008616",
    "23008617",
    "23008618",
    "23008619",
    "23008620",
    "23008621",
    "23008622",
    "23008623",
    "23008624",
    "23008625",
    "23008626",
    "23008628",
    "23008629",
})

_DICT_SECTION_LABELS = {
    "rent": "写字楼出租",
    "buy": "写字楼出售",
    "sp_rent": "商铺出租",
    "sp_buy": "商铺出售",
}


def resolve_commercial_del_type(
    *,
    trade_type: str | None = None,
    property_type: str | None = None,
    del_type: int | None = None,
) -> int | None:
    """Resolve the upstream commercial ``del_type`` (13/14/15/16)."""
    if del_type in COMMERCIAL_PAIR_BY_DEL_TYPE:
        return int(del_type)
    if trade_type and property_type:
        return COMMERCIAL_DEL_TYPE_BY_PAIR.get((trade_type, property_type))
    return None


def _is_virtual_citywide_district(district_id: str | None) -> bool:
    if not district_id:
        return True
    cleaned = str(district_id).strip().lower()
    return cleaned in ("", "all") or cleaned.startswith("city:")


def raise_for_commercial_response(response: UpstreamResponse, *, route: str) -> Mapping[str, Any]:
    """Validate HTTP status and commercial envelope (code, errno, kemis_code)."""
    if response.status_code == 429:
        raise UpstreamRateLimitedError(
            f"{route} rate limited (HTTP 429)",
            retry_after_seconds=response.retry_after_seconds,
        )
    if response.status_code in (401, 403):
        raise AuthenticationRequiredError(f"{route} returned HTTP {response.status_code}")
    if response.status_code != 200:
        raise UpstreamChangedError(f"{route} returned status {response.status_code}")
    if not isinstance(response.body, Mapping):
        raise UpstreamChangedError(f"{route} response body is not a JSON object")

    body = response.body
    code = body.get("code")
    errno = body.get("errno")
    if code in _AUTH_CODES or errno in _AUTH_ERRNOS:
        raise AuthenticationRequiredError(f"{route} rejected authorization (code={code})")
    if code == 100001 or code == "100001":
        raise UpstreamInvalidInputError(str(body.get("msg") or "commercial upstream rejected input"))
    if code not in _OK_CODES:
        raise UpstreamChangedError(
            f"{route} returned unexpected code={code!r} msg={body.get('msg')!r}"
        )

    data = body.get("data")
    if not isinstance(data, Mapping):
        raise UpstreamChangedError(f"{route} response missing 'data' object")

    kemis_code = data.get("kemis_code")
    if kemis_code is not None and kemis_code not in (*_OK_CODES, 1, "1"):
        kemis_msg = str(data.get("kemis_msg") or body.get("msg") or "")
        if kemis_code in _AUTH_CODES:
            raise AuthenticationRequiredError(f"{route} rejected kemis_code={kemis_code}")
        if kemis_code in (429, "429"):
            raise UpstreamRateLimitedError(
                f"{route} rate limited (kemis_code={kemis_code})",
                retry_after_seconds=response.retry_after_seconds,
            )
        if kemis_code in (100001, "100001"):
            raise UpstreamInvalidInputError(kemis_msg or "commercial upstream rejected input")
        raise UpstreamChangedError(
            f"{route} returned unexpected kemis_code={kemis_code!r} msg={kemis_msg!r}"
        )

    inner_errno = data.get("errno")
    if inner_errno is not None and inner_errno not in (0, "0"):
        errmsg = str(data.get("errmsg") or body.get("msg") or "")
        if inner_errno in _AUTH_ERRNOS:
            raise AuthenticationRequiredError(f"{route} rejected errno={inner_errno}")
        if inner_errno in (100001, "100001"):
            raise UpstreamInvalidInputError(errmsg or "commercial upstream rejected input")
        raise UpstreamChangedError(
            f"{route} returned unexpected errno={inner_errno!r} errmsg={errmsg!r}"
        )
    return data


def build_commercial_user_request() -> AuthorizedRequest:
    return AuthorizedRequest(
        route="commercial.user",
        method="POST",
        query={},
        body={},
        request_id=str(uuid.uuid4()),
    )


def build_commercial_roles_request() -> AuthorizedRequest:
    return AuthorizedRequest(
        route="commercial.role_list",
        method="GET",
        query={},
        body=None,
        request_id=str(uuid.uuid4()),
    )


def build_commercial_filter_index_request(
    *, role_id: str | int | None = None
) -> AuthorizedRequest:
    query: dict[str, str | int] = {
        "del_type[0]": 13,
        "del_type[1]": 14,
        "del_type[2]": 15,
        "del_type[3]": 16,
    }
    if role_id is not None and str(role_id).strip():
        query["role_id"] = str(role_id).strip()
    return AuthorizedRequest(
        route="commercial.dict_index",
        method="GET",
        query=query,
        body=None,
        request_id=str(uuid.uuid4()),
    )


def build_commercial_search_request(
    filters: CommercialListingFilters,
    contract: CommercialContractConfig | None = None,
) -> AuthorizedRequest:
    """Build ``GET /api/pc/kemis/pc/house/list`` using the verified default or override contract."""
    cfg = contract if contract is not None else CommercialContractConfig()
    if not cfg.page_param:
        raise UpstreamNotConfiguredError("commercial house/list page_param is not configured")
    if filters.trade_type not in ("rental", "sale"):
        raise UpstreamInvalidInputError(f"unsupported commercial trade_type={filters.trade_type!r}")

    query: dict[str, str | int] = dict(cfg.extra_static_params)
    query[cfg.page_param] = max(int(filters.page), 1)
    if cfg.page_size_param:
        query[cfg.page_size_param] = min(max(int(filters.page_size), 1), 50)
    if cfg.city_param and filters.city_code:
        query[cfg.city_param] = filters.city_code
    if cfg.status_param and cfg.default_status is not None:
        query[cfg.status_param] = cfg.default_status

    if cfg.del_type_param and cfg.del_type_values:
        if not filters.property_type:
            raise UpstreamInvalidInputError(
                "commercial house/list requires property_type ('office' or 'shop') "
                "to select del_type[0] (13/14/15/16)"
            )
        pair = (filters.trade_type, filters.property_type)
        if pair not in cfg.del_type_values:
            raise UpstreamInvalidInputError(
                f"unsupported commercial (trade_type, property_type)={pair!r}"
            )
        query[cfg.del_type_param] = cfg.del_type_values[pair]
    elif cfg.trade_type_param and cfg.trade_type_values:
        if filters.trade_type not in cfg.trade_type_values:
            raise UpstreamInvalidInputError(
                f"unsupported commercial trade_type={filters.trade_type!r}"
            )
        query[cfg.trade_type_param] = cfg.trade_type_values[filters.trade_type]
        if filters.property_type:
            if not cfg.property_type_param or not cfg.property_type_values:
                raise UpstreamNotConfiguredError(
                    "commercial property_type parameter mapping is not configured"
                )
            if filters.property_type not in cfg.property_type_values:
                raise UpstreamInvalidInputError(
                    f"unsupported commercial property_type={filters.property_type!r}"
                )
            query[cfg.property_type_param] = cfg.property_type_values[filters.property_type]
    else:
        raise UpstreamNotConfiguredError(
            "commercial house/list del_type/trade_type contract is not configured"
        )

    if not _is_virtual_citywide_district(filters.district_id):
        if not cfg.district_param:
            raise UpstreamNotConfiguredError(
                "commercial district_param is unverified (upstream dict/listForIndex returns Beijing regions)"
            )
        query[cfg.district_param] = str(filters.district_id)

    if filters.price_band:
        if not cfg.price_param:
            raise UpstreamNotConfiguredError("commercial price_param is not configured")
        query[cfg.price_param] = filters.price_band
    if filters.area_band:
        if not cfg.area_param:
            raise UpstreamNotConfiguredError("commercial area_param is not configured")
        query[cfg.area_param] = filters.area_band
    for key, value in filters.extra_filters:
        query[str(key)] = value

    return AuthorizedRequest(
        route="commercial.house_list",
        method="GET",
        query=query,
        body=None,
        request_id=str(uuid.uuid4()),
    )


def build_commercial_detail_request(
    listing_id: str,
    contract: CommercialContractConfig | None = None,
    *,
    trade_type: str | None = None,
    property_type: str | None = None,
    del_type: int | None = None,
) -> AuthorizedRequest:
    """Build ``GET /api/pc/delegate/basic/info?housedel_code=...&del_type=...``."""
    cfg = contract if contract is not None else CommercialContractConfig()
    if not cfg.detail_route or not cfg.detail_id_param:
        raise UpstreamNotConfiguredError(
            "commercial listing detail route contract is not configured"
        )
    parsed_trade, parsed_ptype, raw_id = parse_commercial_listing_id(listing_id)
    if not raw_id:
        raise UpstreamInvalidInputError("commercial listing_id is required")

    query: dict[str, str | int] = {cfg.detail_id_param: raw_id}
    if cfg.detail_del_type_param:
        resolved_del = resolve_commercial_del_type(
            trade_type=trade_type or parsed_trade,
            property_type=property_type or parsed_ptype,
            del_type=del_type,
        )
        if resolved_del is None:
            raise UpstreamInvalidInputError(
                "del_type (or trade_type + property_type) is required for commercial basic/info"
            )
        query[cfg.detail_del_type_param] = resolved_del

    return AuthorizedRequest(
        route=cfg.detail_route,
        method="GET",
        query=query,
        body=None,
        request_id=str(uuid.uuid4()),
    )


def build_commercial_prospect_request(
    listing_id: str,
    contract: CommercialContractConfig | None = None,
) -> AuthorizedRequest:
    """Build ``GET /api/pc/prospect/detail/info?housedel_code=...``."""
    cfg = contract if contract is not None else CommercialContractConfig()
    if not cfg.photo_route or not cfg.photo_id_param:
        raise UpstreamNotConfiguredError(
            "commercial listing prospect route contract is not configured"
        )
    _, _, raw_id = parse_commercial_listing_id(listing_id)
    if not raw_id:
        raise UpstreamInvalidInputError("commercial listing_id is required")

    return AuthorizedRequest(
        route=cfg.photo_route,
        method="GET",
        query={cfg.photo_id_param: raw_id},
        body=None,
        request_id=str(uuid.uuid4()),
    )


def parse_commercial_user_context(
    user_data: Mapping[str, Any],
    role_data: Mapping[str, Any] | None = None,
) -> CommercialUserContext:
    """Extract only non-sensitive city/env/role-count metadata from /api/user."""
    roles = role_data.get("role_list") if isinstance(role_data, Mapping) else None
    role_count = len(roles) if isinstance(roles, list) else 0
    return CommercialUserContext(
        city_id=_opt_str(user_data.get("city_id")),
        city_name=_opt_str(user_data.get("city_name")),
        env=_opt_str(user_data.get("env")),
        has_token=bool(user_data.get("token")),
        role_count=role_count,
    )


def parse_commercial_filter_index(
    data: Mapping[str, Any],
    *,
    expected_city_code: str = "510100",
) -> tuple[CommercialFilterOption, ...]:
    """Parse ``/api/pc/kemis/dict/listForIndex`` while blocking mis-scoped Beijing regions.

    Live observation (2026-11-30) shows ``dict/listForIndex`` returns Beijing
    district options (``东城区``, ``西城区``, ``朝阳区``, ...) even when
    ``city_id=510100`` or ``city_code=510100`` is passed. Verifiable non-region
    filter groups remain intact while unverified/Beijing region nodes have their
    children stripped and are marked ``blocked=True``.
    """
    payload: Mapping[str, Any] = data
    if isinstance(data.get("data"), Mapping) and not any(
        k in data for k in ("rent", "buy", "sp_rent", "sp_buy", "list", "dicts", "dictList", "groups", "items")
    ):
        payload = data["data"]

    section_keys = [k for k in ("rent", "buy", "sp_rent", "sp_buy") if isinstance(payload.get(k), Mapping)]
    if section_keys:
        sections: list[CommercialFilterOption] = []
        for sec_key in section_keys:
            sec_map = payload[sec_key]
            children = tuple(
                _sanitize_filter_group(
                    _parse_dict_group(group_key, group_val),
                    expected_city_code=expected_city_code,
                )
                for group_key, group_val in sec_map.items()
                if isinstance(group_val, (list, Mapping))
            )
            sections.append(
                CommercialFilterOption(
                    key=sec_key,
                    name=_DICT_SECTION_LABELS.get(sec_key, sec_key),
                    value=sec_key,
                    children=children,
                )
            )
        return tuple(sections)

    raw_groups: Any = None
    for key in ("list", "dicts", "dictList", "groups", "items"):
        if key in payload:
            raw_groups = payload.get(key)
            break
    if raw_groups is None:
        raw_groups = [
            {"key": k, "name": k, "children": v}
            for k, v in payload.items()
            if k not in ("kemis_code", "kemis_msg", "request_id") and isinstance(v, (list, Mapping))
        ]
    if not isinstance(raw_groups, list):
        return ()
    return tuple(
        _sanitize_filter_group(
            _parse_filter_node(item),
            expected_city_code=expected_city_code,
        )
        for item in raw_groups
        if isinstance(item, Mapping)
    )


def parse_commercial_house_page(
    data: Mapping[str, Any],
    filters: CommercialListingFilters,
    request_id: str,
) -> CommercialListingPage:
    raw_list = data.get("list")
    if raw_list is None:
        raw_list = []
    if not isinstance(raw_list, list):
        raise UpstreamChangedError("commercial.house_list 'data.list' is not a list")

    items = tuple(
        parse_commercial_house_row(
            row,
            default_trade_type=filters.trade_type,
            default_property_type=filters.property_type,
            default_city_code=filters.city_code,
        )
        for row in raw_list
        if isinstance(row, Mapping)
    )
    total = _as_int(data.get("total"))
    if total is None:
        total = _as_int(data.get("totalCount")) or len(items)
    page_size = max(int(filters.page_size), 1)
    has_more = (filters.page * page_size) < total if total > 0 else False
    upstream_req_id = _opt_str(data.get("request_id")) or request_id
    return CommercialListingPage(
        items=items,
        trade_type=filters.trade_type,
        page=filters.page,
        page_size=page_size,
        total=max(total, 0),
        has_more=has_more,
        request_id=upstream_req_id,
    )


def parse_commercial_house_row(
    row: Mapping[str, Any],
    *,
    default_trade_type: str,
    default_property_type: str | None = None,
    default_city_code: str = "510100",
    default_district_id: str | None = None,
) -> CommercialListing:
    """Parse one ``house/list`` row using real snake_case schema.

    Identity strictly uses ``housedel_code`` (never ``house_id``, which is a
    separate room/house entity ID) preserved as ``str``. Rental monthly rent
    comes from ``total_price`` (whole-unit monthly yuan); ``month_price`` is
    per-sqm monthly yuan and ``unit_price`` is per-sqm daily/unit price.
    Exact ``floor`` and ``house_name`` are never extracted.
    """
    raw_id = (
        _opt_str(row.get("housedel_code"))
        or _opt_str(row.get("houseCode"))
        or _opt_str(row.get("delCode"))
        or _opt_str(row.get("houseDelCode"))
        or _opt_str(row.get("listingId"))
        or ""
    )

    del_type = _as_int(row.get("del_type"))
    if del_type in COMMERCIAL_PAIR_BY_DEL_TYPE:
        trade_type, property_type = COMMERCIAL_PAIR_BY_DEL_TYPE[del_type]
        biz_label: str | None = COMMERCIAL_LABEL_BY_DEL_TYPE[del_type]
    else:
        trade_type = _normalize_trade_type(
            row.get("tradeType") or row.get("businessType") or row.get("bizType"),
            fallback=default_trade_type,
        )
        biz_label = _opt_str(
            row.get("businessTypeDesc")
            or row.get("businessTypeName")
            or row.get("propertyTypeDesc")
            or row.get("propertyTypeName")
            or row.get("houseUseDesc")
            or row.get("usageName")
            or row.get("businessType")
        )
        property_type = _normalize_property_type(
            row.get("propertyType")
            or row.get("houseType")
            or row.get("statFunctionName")
            or biz_label,
            fallback=default_property_type or "commercial",
        )
        del_type = resolve_commercial_del_type(trade_type=trade_type, property_type=property_type)

    listing_id = make_commercial_listing_id(trade_type, property_type, raw_id) if raw_id else ""

    community = (
        _opt_str(row.get("resblock_name"))
        or _opt_str(row.get("resblockName"))
        or _opt_str(row.get("building_name"))
        or _opt_str(row.get("buildingName"))
        or _opt_str(row.get("communityName"))
        or ""
    )
    floor_plans = _extract_url_tuple(
        row.get("floorPlanImages")
        or row.get("houseTypeImages")
        or row.get("layoutImages"),
        single=row.get("floorPlanImage") or row.get("floorPlanUrl") or row.get("layoutUrl"),
    )
    photos = _extract_photos(
        row.get("photos") or row.get("realPhotos") or row.get("prospectPhotos") or row.get("imgList"),
        cover=row.get("image") or row.get("titleImage") or row.get("coverImage") or row.get("surfaceImage"),
    )
    title_image = (
        _normalize_img_url(
            row.get("image")
            or row.get("titleImage")
            or row.get("coverImage")
            or row.get("surfaceImage")
            or row.get("picUrl")
        )
        or (photos[0].url if photos else None)
    )
    floor_plan_url = floor_plans[0] if floor_plans else None

    raw_total_price = _as_float(row.get("total_price"))
    if raw_total_price is None:
        raw_total_price = _as_float(row.get("totalPrice"))
    raw_month_price = _as_float(row.get("month_price"))
    raw_unit_price = _as_float(row.get("unit_price"))
    if raw_unit_price is None:
        raw_unit_price = _as_float(row.get("unitPrice"))
    price_unit = _as_int(row.get("price_unit"))

    if trade_type == "rental":
        monthly_rent_yuan = (
            raw_total_price
            if raw_total_price is not None
            else _as_float(row.get("monthlyRent") or row.get("rentPrice") or row.get("price"))
        )
        total_price_yuan = None
        month_price_per_sqm = raw_month_price
    else:
        monthly_rent_yuan = None
        total_price_yuan = (
            raw_total_price
            if raw_total_price is not None
            else _as_float(row.get("price"))
        )
        month_price_per_sqm = None

    raw_district = (
        _opt_str(row.get("district_id"))
        or _opt_str(row.get("district"))
        or _opt_str(row.get("districtId"))
        or _opt_str(row.get("disId"))
    )
    if not raw_district and not _is_virtual_citywide_district(default_district_id):
        raw_district = default_district_id

    show_type = row.get("show_type")
    show_type_label = _opt_str(show_type.get("label")) if isinstance(show_type, Mapping) else None
    truehouse_info = row.get("truehouse_info")
    truehouse_desc = (
        _opt_str(truehouse_info.get("status_desc"))
        if isinstance(truehouse_info, Mapping)
        else None
    )

    return CommercialListing(
        listing_id=listing_id,
        raw_listing_id=raw_id,
        trade_type=trade_type,
        property_type=property_type,
        del_type=del_type,
        source_system=COMMERCIAL_SOURCE_SYSTEM,
        source_alias=COMMERCIAL_SOURCE_ALIAS,
        city_code=_opt_str(row.get("city_id") or row.get("cityId") or row.get("cityCode")) or default_city_code,
        district_id=raw_district,
        district_name=_opt_str(row.get("district_name") or row.get("districtName")),
        biz_circle=_opt_str(row.get("bizcircle") or row.get("bizCircleName") or row.get("bizcircleName")),
        community=community,
        building_name=_opt_str(
            row.get("building_name")
            or row.get("buildingName")
            or row.get("resblock_name")
            or row.get("resblockName")
        ),
        business_type_label=biz_label,
        area_sqm=_as_float(row.get("area") or row.get("areaSize") or row.get("buildArea")),
        monthly_rent_yuan=monthly_rent_yuan,
        total_price_yuan=total_price_yuan,
        unit_price_yuan=raw_unit_price,
        month_price_yuan_per_sqm=month_price_per_sqm,
        price_unit=price_unit,
        floor_desc=_opt_str(
            row.get("floor_type")
            or row.get("floorType")
            or row.get("floorDesc")
            or row.get("floorLevel")
        ),
        total_floors=_as_int(row.get("total_floor") or row.get("totalFloor") or row.get("totalFloors")),
        orientation=_join_direction(row.get("direction")) or _opt_str(row.get("orientation") or row.get("face")),
        listed_at=_format_ctime(row.get("ctime") or row.get("listedAt") or row.get("createTime")),
        del_status_text=(
            show_type_label
            or truehouse_desc
            or _opt_str(row.get("delStatusString") or row.get("statusDesc") or row.get("houseStatusDesc"))
        ),
        title_image_url=title_image,
        floor_plan_image_url=floor_plan_url,
        floor_plan_images=floor_plans,
        photos=photos,
        tags=_extract_tags(row.get("tags") or row.get("labels")),
    )


def parse_commercial_house_detail(
    data: Mapping[str, Any],
    prospect_data: Mapping[str, Any] | None = None,
    *,
    listing_id: str,
    trade_type: str,
    property_type: str | None = None,
    del_type: int | None = None,
) -> CommercialListingDetail:
    """Whitelist-normalize ``/api/pc/delegate/basic/info`` + ``/api/pc/prospect/detail/info``.

    Never carries through ``floor``/``house``/``unit`` exact location fields or
    ``creator_info``/``holder_info``/``upload_info``/``user_info`` employee PII.
    Respects ``price_info`` unit descriptions without guessing conversions or
    overwriting whole monthly rent with per-sqm rent.
    """
    parsed_trade, parsed_ptype, parsed_raw_id = parse_commercial_listing_id(listing_id)
    raw_id = (
        _opt_str(data.get("housedel_code"))
        or _opt_str(data.get("houseCode"))
        or _opt_str(data.get("delCode"))
        or _opt_str(data.get("houseDelCode"))
        or _opt_str(data.get("listingId"))
        or parsed_raw_id
    )
    resolved_del_type = _as_int(data.get("del_type")) or del_type
    if resolved_del_type in COMMERCIAL_PAIR_BY_DEL_TYPE:
        resolved_trade, resolved_ptype = COMMERCIAL_PAIR_BY_DEL_TYPE[resolved_del_type]
        house_usage: str | None = COMMERCIAL_LABEL_BY_DEL_TYPE[resolved_del_type]
    else:
        resolved_trade = parsed_trade or trade_type
        biz_label = _opt_str(
            data.get("businessTypeDesc")
            or data.get("propertyTypeDesc")
            or data.get("houseUsage")
            or data.get("statFunctionName")
        )
        resolved_ptype = _normalize_property_type(
            data.get("propertyType") or data.get("houseType") or biz_label,
            fallback=property_type or parsed_ptype or "commercial",
        )
        resolved_del_type = resolve_commercial_del_type(
            trade_type=resolved_trade, property_type=resolved_ptype
        )
        house_usage = (
            COMMERCIAL_LABEL_BY_DEL_TYPE.get(resolved_del_type)
            if resolved_del_type is not None
            else biz_label
        )

    composite_id = (
        make_commercial_listing_id(resolved_trade, resolved_ptype, raw_id)
        if raw_id
        else listing_id
    )

    house_info = data.get("house_info") if isinstance(data.get("house_info"), Mapping) else {}
    delegate_info = data.get("delegate_info") if isinstance(data.get("delegate_info"), Mapping) else {}
    division_info = data.get("division_info") if isinstance(data.get("division_info"), Mapping) else {}
    show_info = data.get("show_info") if isinstance(data.get("show_info"), Mapping) else {}
    show_data = show_info.get("show_data") if isinstance(show_info.get("show_data"), Mapping) else {}
    price_info = house_info.get("price_info") if isinstance(house_info.get("price_info"), Mapping) else {}
    resblock = house_info.get("resblock") if isinstance(house_info.get("resblock"), Mapping) else {}
    subway = show_data.get("subway") if isinstance(show_data.get("subway"), Mapping) else {}

    # Photos from /api/pc/prospect/detail/info (outer.data.data.image_list)
    photos, main_photo_url = _extract_prospect_images(prospect_data)
    if not photos:
        photos = _extract_photos(
            data.get("photos")
            or data.get("realPhotos")
            or data.get("prospectPhotos")
            or data.get("houseProspectList")
            or data.get("imgList"),
            cover=data.get("titleImage") or data.get("coverImage") or data.get("surfaceImage"),
        )
    floor_plans = tuple(
        dict.fromkeys(
            (
                *_extract_url_tuple(
                    data.get("floorPlanImages") or data.get("houseTypeImages") or data.get("layoutImages"),
                    single=data.get("floorPlanImage") or data.get("floorPlanUrl") or data.get("layoutUrl"),
                ),
                *(p.url for p in photos if p.kind == "floor_plan"),
            )
        )
    )
    title_image = (
        main_photo_url
        or _normalize_img_url(data.get("titleImage") or data.get("coverImage") or data.get("surfaceImage"))
        or next((p.url for p in photos if p.kind != "floor_plan"), None)
        or (photos[0].url if photos else None)
    )

    # Whitelisted price normalization respecting unit descriptions
    total_price_raw = _as_float(price_info.get("total_price"))
    total_price_unit_desc = _opt_str(price_info.get("total_price_unit_desc"))
    rent_price_raw = _as_float(price_info.get("rent_price"))
    rent_price_unit_desc = _opt_str(price_info.get("rent_price_unit_desc"))

    monthly_rent_yuan: float | None = None
    total_price_yuan: float | None = None
    if resolved_trade == "rental":
        if total_price_raw is not None and total_price_unit_desc in ("元/月", "元", None):
            monthly_rent_yuan = total_price_raw
        elif not price_info:
            monthly_rent_yuan = _as_float(data.get("monthlyRent") or data.get("price"))
    else:
        if total_price_raw is not None and total_price_unit_desc in ("元", None):
            total_price_yuan = total_price_raw
        elif not price_info:
            total_price_yuan = _as_float(data.get("totalPrice") or data.get("price"))

    unit_price_yuan = rent_price_raw if rent_price_raw is not None else _as_float(data.get("unitPrice"))

    community = (
        _opt_str(house_info.get("resblock_name"))
        or _opt_str(resblock.get("resblock_name"))
        or _opt_str(data.get("resblockName") or data.get("buildingName") or data.get("communityName"))
    )
    area_sqm = _as_float(
        house_info.get("room_size")
        if house_info.get("room_size") is not None
        else (data.get("area") or data.get("areaSize") or data.get("buildArea"))
    )
    floor_desc = _opt_str(
        house_info.get("floor_type")
        or data.get("floorDesc")
        or data.get("floorLevel")
        or data.get("floorType")
    )
    total_floors = _as_int(
        house_info.get("total_floor")
        if house_info.get("total_floor") is not None
        else (data.get("totalFloor") or data.get("totalFloors"))
    )
    orientation = (
        _opt_str(house_info.get("direction"))
        or _join_direction(house_info.get("towards"))
        or _opt_str(data.get("orientation") or data.get("face"))
    )
    fitment_desc = _opt_str(
        house_info.get("fixtures_desc")
        or house_info.get("fixtures_type")
        or data.get("fitmentDesc")
        or data.get("fitmentStatusDesc")
    )
    tags = _extract_tags(show_data.get("tags") or data.get("tags") or data.get("labels"))

    attrs: list[tuple[str, str]] = []
    _append_attr(attrs, "del_type", resolved_del_type)
    _append_attr(attrs, "online_status", data.get("online_status"))
    _append_attr(attrs, "rent_type", data.get("rent_type"))
    _append_attr(attrs, "divisible", house_info.get("divisible"))
    _append_attr(attrs, "min_divisible_size", house_info.get("min_divisible_size"))
    _append_attr(attrs, "fixtures_type", house_info.get("fixtures_type"))
    _append_attr(attrs, "fixtures_desc", house_info.get("fixtures_desc"))
    _append_attr(attrs, "floor_type", house_info.get("floor_type"))
    _append_attr(attrs, "total_floor", house_info.get("total_floor"))
    _append_attr(attrs, "division_type_desc", division_info.get("division_type_desc"))
    _append_attr(attrs, "is_show", show_info.get("is_show"))
    _append_attr(attrs, "work_station_count", show_data.get("work_station_count"))
    _append_attr(attrs, "subway_line", subway.get("nearest_line"))
    _append_attr(attrs, "subway_station", subway.get("nearest_station"))
    _append_attr(attrs, "subway_distance", subway.get("subway_distance"))
    _append_attr(attrs, "total_price_raw", price_info.get("total_price"))
    _append_attr(attrs, "total_price_unit_desc", total_price_unit_desc)
    _append_attr(attrs, "rent_price_raw", price_info.get("rent_price"))
    _append_attr(attrs, "rent_price_unit_desc", rent_price_unit_desc)
    _append_attr(attrs, "ctime_desc", delegate_info.get("ctime_desc"))
    _append_attr(attrs, "del_source_desc", delegate_info.get("del_source_desc"))

    return CommercialListingDetail(
        listing_id=composite_id,
        raw_listing_id=raw_id,
        trade_type=resolved_trade,
        property_type=resolved_ptype,
        del_type=resolved_del_type,
        source_system=COMMERCIAL_SOURCE_SYSTEM,
        community=community,
        district_name=_opt_str(show_data.get("district_name") or data.get("districtName")),
        biz_circle=_opt_str(show_data.get("bizcircle_name") or data.get("bizCircleName") or data.get("bizcircleName")),
        area_sqm=area_sqm,
        monthly_rent_yuan=monthly_rent_yuan,
        total_price_yuan=total_price_yuan,
        unit_price_yuan=unit_price_yuan,
        price_unit_desc=total_price_unit_desc,
        unit_price_desc=rent_price_unit_desc,
        floor_desc=floor_desc,
        total_floors=total_floors,
        orientation=orientation,
        fitment_desc=fitment_desc,
        house_usage=house_usage,
        del_status_text=_opt_str(delegate_info.get("del_status_desc") or data.get("delStatusString") or data.get("statusDesc")),
        title_image_url=title_image,
        floor_plan_image_url=floor_plans[0] if floor_plans else None,
        floor_plan_images=floor_plans,
        photos=photos,
        tags=tags,
        attributes=tuple(attrs),
    )


def _append_attr(attrs: list[tuple[str, str]], key: str, value: Any) -> None:
    if value is None:
        return
    txt = str(value).strip()
    if txt:
        attrs.append((key, txt))


def _extract_prospect_images(
    prospect_data: Mapping[str, Any] | None,
) -> tuple[tuple[CommercialPhoto, ...], str | None]:
    if not isinstance(prospect_data, Mapping):
        return (), None
    inner = prospect_data.get("data")
    container: Mapping[str, Any] = inner if isinstance(inner, Mapping) else prospect_data
    image_list = container.get("image_list")
    if not isinstance(image_list, list):
        return (), None
    photos: list[CommercialPhoto] = []
    seen: set[str] = set()
    main_url: str | None = None
    for item in image_list:
        if not isinstance(item, Mapping):
            continue
        url = _normalize_img_url(item.get("src") or item.get("url"))
        if not url or url in seen:
            continue
        seen.add(url)
        desc = _opt_str(item.get("desc")) or ""
        kind = "floor_plan" if "户型图" in desc else "real_photo"
        photos.append(CommercialPhoto(url=url, kind=kind, room_name=desc or None))
        if item.get("is_main") in (1, "1", True) and kind != "floor_plan" and main_url is None:
            main_url = url
    return tuple(photos), main_url


def _parse_dict_group(group_key: str, group_val: Any) -> CommercialFilterOption:
    if isinstance(group_val, Mapping):
        raw_children = group_val.get("options") or group_val.get("children") or group_val.get("values") or []
        name = _opt_str(group_val.get("label") or group_val.get("name") or group_val.get("title")) or group_key
    elif isinstance(group_val, list):
        raw_children = group_val
        name = group_key
    else:
        raw_children = []
        name = group_key
    children = (
        tuple(_parse_filter_node(c) for c in raw_children if isinstance(c, Mapping))
        if isinstance(raw_children, list)
        else ()
    )
    return CommercialFilterOption(
        key=group_key,
        name=name,
        value=None,
        children=children,
    )


def _contains_beijing_regions(option: CommercialFilterOption) -> bool:
    if option.name in _BEIJING_DISTRICT_LABELS:
        return True
    if option.value is not None and str(option.value) in _BEIJING_DISTRICT_IDS:
        return True
    return any(_contains_beijing_regions(child) for child in option.children)


def _is_region_group(option: CommercialFilterOption) -> bool:
    key = (option.key or "").strip().lower()
    name = option.name.strip().lower()
    return key in _REGION_GROUP_KEYS or name in _REGION_GROUP_KEYS


def _sanitize_filter_group(
    option: CommercialFilterOption, *, expected_city_code: str
) -> CommercialFilterOption:
    sanitized_children = tuple(
        _sanitize_filter_group(child, expected_city_code=expected_city_code)
        for child in option.children
    )
    updated = CommercialFilterOption(
        key=option.key,
        name=option.name,
        value=option.value,
        children=sanitized_children,
        blocked=option.blocked,
        note=option.note,
    )
    if expected_city_code != "110000" and (_is_region_group(updated) or _contains_beijing_regions(updated)):
        if _is_region_group(updated) or any(c.blocked or _contains_beijing_regions(c) for c in sanitized_children):
            return CommercialFilterOption(
                key=updated.key,
                name=updated.name,
                value=None,
                children=(),
                blocked=True,
                note=(
                    f"blocked: upstream dict/listForIndex region options returned Beijing/unverified "
                    f"districts for city {expected_city_code}"
                ),
            )
    return updated


def _parse_filter_node(node: Mapping[str, Any]) -> CommercialFilterOption:
    raw_children = node.get("children") or node.get("options") or node.get("values") or []
    children = (
        tuple(_parse_filter_node(c) for c in raw_children if isinstance(c, Mapping))
        if isinstance(raw_children, list)
        else ()
    )
    raw_val = node.get("value") if "value" in node else node.get("id")
    if not isinstance(raw_val, (str, int, float)) or isinstance(raw_val, bool):
        raw_val = None
    return CommercialFilterOption(
        key=_opt_str(node.get("key") or node.get("paramKey")),
        name=_opt_str(node.get("name") or node.get("label") or node.get("title")) or "",
        value=raw_val,
        children=children,
    )


def _normalize_trade_type(raw: Any, *, fallback: str) -> str:
    txt = str(raw or "").strip().lower()
    if any(tok in txt for tok in ("rent", "lease", "租")):
        return "rental"
    if any(tok in txt for tok in ("sale", "sell", "buy", "售", "买卖")):
        return "sale"
    return fallback


def _normalize_property_type(raw: Any, *, fallback: str) -> str:
    txt = str(raw or "").strip().lower()
    if any(tok in txt for tok in ("shop", "商铺", "底商", "门面", "铺")):
        return "shop"
    if any(tok in txt for tok in ("office", "写字楼", "办公", "商务")):
        return "office"
    return fallback


def _normalize_img_url(value: Any) -> str | None:
    raw = _opt_str(value)
    if not raw:
        return None
    if raw.startswith("//"):
        return f"https:{raw}"
    if raw.startswith("http://") or raw.startswith("https://"):
        return raw
    if raw.startswith("/"):
        return f"{_CDN_IMAGE_BASE}{raw}"
    return f"{_CDN_IMAGE_BASE}/{raw}"


def _extract_url_tuple(raw_seq: Any, *, single: Any = None) -> tuple[str, ...]:
    urls: list[str] = []
    seen: set[str] = set()
    for candidate in (single,):
        norm = _normalize_img_url(candidate)
        if norm and norm not in seen:
            seen.add(norm)
            urls.append(norm)
    if isinstance(raw_seq, (list, tuple)):
        for item in raw_seq:
            val = item.get("src") or item.get("url") or item.get("imageUrl") or item.get("picUrl") if isinstance(item, Mapping) else item
            norm = _normalize_img_url(val)
            if norm and norm not in seen:
                seen.add(norm)
                urls.append(norm)
    return tuple(urls)


def _extract_photos(raw_seq: Any, *, cover: Any = None) -> tuple[CommercialPhoto, ...]:
    photos: list[CommercialPhoto] = []
    seen: set[str] = set()
    if isinstance(raw_seq, (list, tuple)):
        for item in raw_seq:
            if isinstance(item, Mapping):
                url = _normalize_img_url(item.get("src") or item.get("url") or item.get("imageUrl") or item.get("picUrl"))
                room = _opt_str(item.get("desc") or item.get("roomName") or item.get("room_name") or item.get("name") or item.get("typeDesc"))
                raw_kind = str(item.get("kind") or item.get("imageType") or "").lower()
                kind = "floor_plan" if "plan" in raw_kind or "户型图" in (room or "") else "real_photo"
            else:
                url = _normalize_img_url(item)
                room = None
                kind = "real_photo"
            if url and url not in seen:
                seen.add(url)
                photos.append(CommercialPhoto(url=url, kind=kind, room_name=room))
    cover_url = _normalize_img_url(cover)
    if cover_url and cover_url not in seen:
        photos.append(CommercialPhoto(url=cover_url, kind="cover", room_name="封面"))
    return tuple(photos)


def _extract_tags(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    out: list[str] = []
    for item in raw:
        if isinstance(item, Mapping):
            txt = _opt_str(item.get("name") or item.get("label") or item.get("text"))
        else:
            txt = _opt_str(item)
        if txt and txt not in out:
            out.append(txt)
    return tuple(out)


def _join_direction(raw: Any) -> str | None:
    if isinstance(raw, (list, tuple)):
        vals = [str(v).strip() for v in raw if v is not None and str(v).strip()]
        return ",".join(vals) if vals else None
    return _opt_str(raw)


def _format_ctime(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.strip().isdigit()):
        try:
            num = float(raw)
            if num > 10_000_000_000:
                num /= 1000.0
            if num > 0:
                return datetime.fromtimestamp(num, tz=UTC).isoformat()
        except (OSError, OverflowError, ValueError):
            return str(raw).strip()
    return _opt_str(raw)


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    txt = str(value).strip()
    return txt if txt else None


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None
