"""Pydantic API request/response schemas for client_map_finder."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LatLngSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)


class BoundsSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_lat: float = Field(ge=-90.0, le=90.0)
    max_lat: float = Field(ge=-90.0, le=90.0)
    min_lng: float = Field(ge=-180.0, le=180.0)
    max_lng: float = Field(ge=-180.0, le=180.0)


class CircleFilterSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)
    radius_m: float = Field(gt=0.0, le=50000.0)


class ShareCircleSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=80)
    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)
    radius_m: float = Field(gt=0.0, le=50000.0)


class ListingFiltersSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    price_min: float | None = Field(default=None, ge=0.0)
    price_max: float | None = Field(default=None, ge=0.0)
    area_min: float | None = Field(default=None, ge=0.0)
    area_max: float | None = Field(default=None, ge=0.0)
    bedrooms: list[int] | None = None
    rent_mode: str | None = None
    is_trusteeship: bool | None = None
    orientation: str | None = None
    floor_band: str | None = None
    fitment: str | None = None
    has_elevator: bool | None = None
    decoration_level: str | None = None
    lighting: str | None = None
    toilet_type: Literal["sitting", "squat"] | None = None
    exclude_floor_bands: list[str] | None = None
    exclude_fake_plan: bool | None = None
    has_balcony: bool | None = None
    has_garden: bool | None = None
    has_terrace: bool | None = None
    has_study: bool | None = None
    has_walk_in_closet: bool | None = None
    has_open_kitchen: bool | None = None
    is_duplex: bool | None = None
    has_smart_toilet: bool | None = None
    has_wet_dry_separation: bool | None = None
    has_bright_bathroom: bool | None = None
    has_bright_kitchen: bool | None = None
    has_washing_machine: bool | None = None
    has_fridge: bool | None = None
    has_floor_to_ceiling_window: bool | None = None


class CollectionConfigSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")

    zoom: int | None = Field(default=None, ge=1, le=22)
    center: LatLngSchema | None = None
    district_id: str | None = Field(default=None, max_length=64)
    district_name: str | None = Field(default=None, max_length=64)
    biz_circle: str | None = Field(default=None, max_length=64)
    community_key: str | None = Field(default=None, max_length=64)
    subway_line_id: str | None = Field(default=None, max_length=64)
    subway_line_name: str | None = Field(default=None, max_length=64)
    subway_station_id: str | None = Field(default=None, max_length=64)
    subway_station_name: str | None = Field(default=None, max_length=64)
    max_subway_distance_m: int | None = Field(default=None, ge=100, le=5000)
    circle: ShareCircleSchema | None = None
    polygon: list[LatLngSchema] | None = Field(default=None, min_length=3, max_length=200)
    filters: ListingFiltersSchema | None = None


class BubblesRequest(BaseModel):
    biz_type: Literal["rental", "sale"]
    bounds: BoundsSchema | None = None
    zoom: int = Field(default=12, ge=1, le=22)
    circle: CircleFilterSchema | None = None
    polygon: list[LatLngSchema] | None = Field(default=None, min_length=3, max_length=200)
    district_id: str | None = None
    biz_circle: str | None = None
    community_key: str | None = None
    subway_line_id: str | None = None
    subway_station_id: str | None = None
    max_subway_distance_m: int = Field(default=1500, ge=100, le=5000)
    filters: ListingFiltersSchema = Field(default_factory=ListingFiltersSchema)


class ListingsRequest(BaseModel):
    biz_type: Literal["rental", "sale"]
    bounds: BoundsSchema | None = None
    circle: CircleFilterSchema | None = None
    polygon: list[LatLngSchema] | None = Field(default=None, min_length=3, max_length=200)
    subway_line_id: str | None = None
    subway_station_id: str | None = None
    max_subway_distance_m: int = Field(default=1500, ge=100, le=5000)
    district_id: str | None = None
    biz_circle: str | None = None
    community_key: str | None = None
    filters: ListingFiltersSchema = Field(default_factory=ListingFiltersSchema)
    sort: Literal["value_asc", "price_asc", "price_desc", "area_desc", "latest"] = "value_asc"
    page: int = Field(default=1, ge=1, le=50)
    page_size: int = Field(default=20, ge=1, le=30)


class CreateCollectionRequest(BaseModel):
    kind: Literal["client_wishlist"] = "client_wishlist"
    title: str | None = Field(default=None, max_length=120)
    subtitle: str | None = Field(default=None, max_length=200)
    default_biz: Literal["rental", "sale"] = "rental"
    config: CollectionConfigSchema = Field(default_factory=CollectionConfigSchema)
    pinned_codes: list[str] = Field(default_factory=list, max_length=50)
