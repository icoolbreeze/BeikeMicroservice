"""Pure domain models for client_map_finder (no CRM internal fields)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class LatLng:
    lat: float
    lng: float


@dataclass(frozen=True)
class MapBounds:
    min_lat: float
    max_lat: float
    min_lng: float
    max_lng: float


@dataclass(frozen=True)
class GeoDistrict:
    district_id: str
    name: str
    center_lat: float | None = None
    center_lng: float | None = None
    border_text: str | None = None
    updated_at: str = ""


@dataclass(frozen=True)
class GeoBizcircle:
    bizcircle_id: str
    district_id: str | None
    name: str
    center_lat: float | None = None
    center_lng: float | None = None
    border_text: str | None = None
    updated_at: str = ""


@dataclass(frozen=True)
class GeoSubwayLine:
    line_id: str
    name: str
    sort_order: int = 0
    updated_at: str = ""


@dataclass(frozen=True)
class GeoSubwayStation:
    station_id: str
    line_id: str
    name: str
    lat: float
    lng: float
    seq: int = 0
    updated_at: str = ""


@dataclass(frozen=True)
class GeoCommunity:
    community_key: str
    resblock_id: str | None
    name: str
    alias: str | None = None
    district_id: str | None = None
    district_name: str | None = None
    biz_circle: str | None = None
    lat: float | None = None
    lng: float | None = None
    source: str | None = None
    updated_at: str = ""


@dataclass(frozen=True)
class CommunityProfile:
    community_key: str
    build_year: int | None = None
    build_type: str | None = None
    build_struct: str | None = None
    building_cnt: int | None = None
    tenement_fee: str | None = None
    green_rate: float | None = None
    cubage_rate: float | None = None
    car_ratio: str | None = None
    has_lift: str | None = None
    lift_house_ratio: str | None = None
    water_type: str | None = None
    electric_type: str | None = None
    gas: str | None = None
    school_info: str | None = None
    source: str | None = None
    updated_at: str = ""


@dataclass(frozen=True)
class CommunitySubwayEdge:
    community_key: str
    station_id: str
    line_id: str
    line_name: str
    station_name: str
    distance_m: int
    walk_minutes: int


@dataclass(frozen=True)
class PhotoGroupItem:
    group: str
    thumb_url: str
    large_url: str


@dataclass(frozen=True)
class PublicListingRecord:
    """Strictly allowlisted public listing record stored in public_map_index."""

    public_code: str
    biz_type: str  # "rental" | "sale"
    del_type: int | None
    rent_mode: str | None
    is_trusteeship: int
    community_key: str | None
    community_name: str
    district_id: str | None
    district_name: str | None
    biz_circle: str | None
    lat: float | None
    lng: float | None
    nearest_subway_line: str | None
    nearest_subway_station: str | None
    nearest_subway_distance_m: int | None
    price_num: float
    unit_price: float | None
    area_sqm: float | None
    bedrooms: int | None
    halls: int | None
    bathrooms: int | None
    layout_text: str | None
    orientation: str | None
    floor_band: str | None
    total_floors: int | None
    fitment: str | None
    has_elevator: int | None
    build_year: int | None
    listed_at: str | None
    cover_thumb_url: str | None
    cover_large_url: str | None
    floor_plan_url: str | None
    photos_json: str = "[]"
    # AI vision structured columns
    has_balcony: int | None = None
    balcony_count: int | None = None
    has_garden: int | None = None
    garden_position: str | None = None
    has_terrace: int | None = None
    has_study: int | None = None
    has_walk_in_closet: int | None = None
    has_open_kitchen: int | None = None
    is_duplex: int | None = None
    is_photo_not_plan: int | None = None
    toilet_type: str | None = None
    has_smart_toilet: int | None = None
    has_wet_dry_separation: int | None = None
    has_bright_bathroom: int | None = None
    has_bright_kitchen: int | None = None
    decoration_level: str | None = None
    lighting: str | None = None
    has_washing_machine: int | None = None
    has_fridge: int | None = None
    has_floor_to_ceiling_window: int | None = None
    vision_highlights_json: str = "[]"
    vision_notices_json: str = "[]"
    price_vs_community_pct: float | None = None


@dataclass(frozen=True)
class CommunityPriceStats:
    biz_type: str
    community_key: str
    bedrooms: int
    sample_count: int
    p25: float
    p50: float
    p75: float


@dataclass(frozen=True)
class ShareCollectionRecord:
    short_id: str
    kind: str  # "agent_custom" | "client_wishlist"
    title: str | None
    subtitle: str | None
    default_biz: str
    config: dict[str, object] = field(default_factory=dict)
    pinned_codes: tuple[str, ...] = ()
    view_count: int = 0
    is_active: bool = True
    created_at: str = ""
    updated_at: str = ""
    expires_at: str | None = None
