"""Citywide commercial archive plan with adaptive price/area result-window partitions.

Live 2026-12-02 proved that page 21 at size 50 repeats page 20. An HTTP-successful
high-page request is not evidence of unique coverage. The runner partitions large
results using verified total_price[0] (yuan) and area[0] closed ranges. Parent
partitions remain partial and never deactivate listings; each bounded leaf still
requires strict complete-scan checks. No residential district dictionary is reused.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from app.domain.models import (
    COMMERCIAL_DEL_TYPE_BY_PAIR,
    CommercialListingFilters,
)

__all__ = [
    "CITYWIDE_SCOPE_ID",
    "DEFAULT_CITY_CODE",
    "MAX_PAGE_SIZE",
    "PROPERTY_TYPES",
    "CommercialArchiveCursor",
    "CommercialArchiveUnit",
    "CommercialScanScope",
    "build_filters",
    "clamp_page_size",
    "is_virtual_scope_id",
    "last_page",
    "next_page",
    "next_property_type",
    "next_unit",
    "unit_signature",
]

DEFAULT_CITY_CODE = "510100"
MAX_PAGE_SIZE = 50
CITYWIDE_SCOPE_ID = "city:510100"

# Iterate office (del_type 13/14) then shop (del_type 15/16) per trade_type.
PROPERTY_TYPES: tuple[str, ...] = ("office", "shop")

_PROPERTY_SCOPE_LABELS = {
    "office": "成都全城 · 写字楼",
    "shop": "成都全城 · 商铺",
}


@dataclass(frozen=True)
class CommercialScanScope:
    """Display scope for the active citywide commercial crawl unit."""

    district_id: str
    name: str


@dataclass(frozen=True)
class CommercialArchiveUnit:
    """One citywide commercial slice (always explicit property_type)."""

    property_type: str = PROPERTY_TYPES[0]
    price_band: str | None = None
    area_band: str | None = None
    extra_filters: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class CommercialArchiveCursor:
    """Persistent crawl state for commercial rental or sale localization."""

    trade_type: str = "rental"
    district_index: int = 0
    property_type: str = PROPERTY_TYPES[0]
    price_band: str | None = None
    area_band: str | None = None
    extra_filters: tuple[tuple[str, str], ...] = ()
    pending_units: tuple[CommercialArchiveUnit, ...] = field(default=())
    page: int = 1
    run_id: int | None = None
    seen_ids: tuple[str, ...] = ()
    pending_detail_ids: tuple[str, ...] = ()
    detail_run_id: int | None = None
    unit_total: int | None = None
    unit_total_changed: bool = False
    unit_resumed: bool = False
    paused_until: str | None = None
    consecutive_errors: int = 0

    @property
    def resolved_property_type(self) -> str:
        if self.property_type in PROPERTY_TYPES:
            return self.property_type
        return PROPERTY_TYPES[0]

    @property
    def is_citywide(self) -> bool:
        return True

    @property
    def del_type(self) -> int | None:
        return COMMERCIAL_DEL_TYPE_BY_PAIR.get((self.trade_type, self.resolved_property_type))

    @property
    def district(self) -> CommercialScanScope:
        return CommercialScanScope(
            district_id=CITYWIDE_SCOPE_ID,
            name=_PROPERTY_SCOPE_LABELS.get(self.resolved_property_type, "成都全城（按业态分页）"),
        )

    @property
    def district_id(self) -> str:
        return CITYWIDE_SCOPE_ID

    @property
    def current_unit(self) -> CommercialArchiveUnit:
        return CommercialArchiveUnit(
            property_type=self.resolved_property_type,
            price_band=self.price_band,
            area_band=self.area_band,
            extra_filters=self.extra_filters,
        )


def is_virtual_scope_id(value: str | None) -> bool:
    if not value:
        return True
    cleaned = str(value).strip().lower()
    return cleaned in ("", "all", DEFAULT_CITY_CODE) or cleaned.startswith("city:")


def clamp_page_size(value: int) -> int:
    return min(max(int(value), 1), MAX_PAGE_SIZE)


def last_page(total: int, page_size: int) -> int:
    """Compute full total page count with NO 1000-row artificial cap."""
    reachable = max(int(total), 0)
    size = clamp_page_size(page_size)
    return max(1, -(-reachable // size))


def next_property_type(current: str | None) -> str:
    if current not in PROPERTY_TYPES:
        return PROPERTY_TYPES[0]
    idx = PROPERTY_TYPES.index(current)
    return PROPERTY_TYPES[(idx + 1) % len(PROPERTY_TYPES)]


def unit_signature(
    property_type: str | None,
    price_band: str | None = None,
    area_band: str | None = None,
    extra_filters: tuple[tuple[str, str], ...] = (),
    *,
    del_type: int | None = None,
) -> str:
    ptype = property_type if property_type in PROPERTY_TYPES else PROPERTY_TYPES[0]
    parts: list[str] = []
    if del_type is not None:
        parts.append(f"del_type={del_type}")
    parts.append(f"ptype={ptype}")
    if price_band:
        parts.append(f"price={price_band}")
    if area_band:
        parts.append(f"area={area_band}")
    for k, v in extra_filters:
        parts.append(f"{k}={v}")
    return "|".join(parts)


def next_page(cursor: CommercialArchiveCursor) -> CommercialArchiveCursor:
    return replace(cursor, page=cursor.page + 1, run_id=cursor.run_id)


def next_unit(cursor: CommercialArchiveCursor) -> CommercialArchiveCursor:
    if cursor.pending_units:
        nxt = cursor.pending_units[0]
        return CommercialArchiveCursor(
            trade_type=cursor.trade_type,
            district_index=cursor.district_index,
            property_type=nxt.property_type,
            price_band=nxt.price_band,
            area_band=nxt.area_band,
            extra_filters=tuple(nxt.extra_filters),
            pending_units=tuple(cursor.pending_units[1:]),
            page=1,
            run_id=None,
            seen_ids=(),
            pending_detail_ids=(),
            detail_run_id=None,
            unit_total=None,
            unit_total_changed=False,
            unit_resumed=False,
            paused_until=cursor.paused_until,
            consecutive_errors=cursor.consecutive_errors,
        )
    nxt_ptype = next_property_type(cursor.resolved_property_type)
    nxt_index = PROPERTY_TYPES.index(nxt_ptype)
    return CommercialArchiveCursor(
        trade_type=cursor.trade_type,
        district_index=nxt_index,
        property_type=nxt_ptype,
        page=1,
        run_id=None,
        seen_ids=(),
        pending_detail_ids=(),
        detail_run_id=None,
        unit_total=None,
        unit_total_changed=False,
        unit_resumed=False,
        paused_until=cursor.paused_until,
        consecutive_errors=cursor.consecutive_errors,
    )


def build_filters(
    *,
    trade_type: str,
    city_code: str,
    district_id: str | None = None,
    property_type: str | None = None,
    price_band: str | None = None,
    area_band: str | None = None,
    page: int = 1,
    page_size: int = MAX_PAGE_SIZE,
    extra_filters: tuple[tuple[str, str], ...] = (),
) -> CommercialListingFilters:
    resolved_ptype = property_type if property_type in PROPERTY_TYPES else PROPERTY_TYPES[0]
    real_district = None if is_virtual_scope_id(district_id) else district_id
    return CommercialListingFilters(
        trade_type=trade_type,
        city_code=city_code,
        property_type=resolved_ptype,
        district_id=real_district,
        price_band=price_band,
        area_band=area_band,
        page=page,
        page_size=clamp_page_size(page_size),
        extra_filters=tuple((k, v) for k, v in extra_filters),
    )
