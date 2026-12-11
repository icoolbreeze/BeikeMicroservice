"""Read-only map query, suggest fallback, and share collection service."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from app.domain.models import LatLng, MapBounds
from app.domain.sanitize import (
    PUBLIC_CODE_RE,
    sanitize_config_dict,
    sanitize_public_text,
    scan_sensitive_leaks,
)
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.live_crm_client import LiveMapUpstreamError
from app.infrastructure.public_index_store import PublicIndexStore
from app.infrastructure.settings import Settings
from app.infrastructure.share_store import ShareRuntimeStore, _parse_utc_dt


class CollectionValidationError(ValueError):
    """Raised when collection creation violates constraints or references unknown codes."""


def _client_filter_dictionaries() -> dict[str, Any]:
    return {
        "rental": {
            "price_bands": [
                {"label": "1500元以下", "min": None, "max": 1500},
                {"label": "1500-2500元", "min": 1500, "max": 2500},
                {"label": "2500-3500元", "min": 2500, "max": 3500},
                {"label": "3500-5000元", "min": 3500, "max": 5000},
                {"label": "5000元以上", "min": 5000, "max": None},
            ],
            "bedrooms": [
                {"label": "一室", "value": 1},
                {"label": "二室", "value": 2},
                {"label": "三室", "value": 3},
                {"label": "四室及以上", "value": 4},
            ],
            "area_bands": [
                {"label": "50㎡以下", "min": None, "max": 50},
                {"label": "50-70㎡", "min": 50, "max": 70},
                {"label": "70-90㎡", "min": 70, "max": 90},
                {"label": "90-120㎡", "min": 90, "max": 120},
                {"label": "120㎡以上", "min": 120, "max": None},
            ],
            "rent_modes": ["整租", "合租"],
            "floor_bands": ["一层", "低楼层", "中楼层", "高楼层", "顶层", "地下室"],
            "exclude_floor_bands": [
                {"key": "一层", "label": "不看一层"},
                {"key": "顶层", "label": "不看顶层"},
                {"key": "地下室", "label": "不看地下室"},
            ],
            "toilet_type": [
                {"key": "sitting", "label": "坐便器"},
                {"key": "squat", "label": "蹲便器"},
            ],
            "fitments": ["精装", "简装", "毛坯"],
            "orientations": ["南", "东南", "东", "西南", "西", "北"],
            "vision_tags": [
                {"key": "has_balcony", "label": "带阳台"},
                {"key": "has_terrace", "label": "带露台"},
                {"key": "has_garden", "label": "带花园"},
                {"key": "has_study", "label": "独立书房"},
                {"key": "has_walk_in_closet", "label": "衣帽间"},
                {"key": "has_open_kitchen", "label": "开放式厨房"},
                {"key": "is_duplex", "label": "复式"},
                {"key": "has_wet_dry_separation", "label": "干湿分离"},
                {"key": "has_bright_bathroom", "label": "明卫"},
                {"key": "has_bright_kitchen", "label": "明厨"},
                {"key": "has_smart_toilet", "label": "智能马桶"},
                {"key": "has_floor_to_ceiling_window", "label": "落地窗"},
                {"key": "has_washing_machine", "label": "带洗衣机"},
                {"key": "has_fridge", "label": "带冰箱"},
            ],
            "sorts": [
                {"key": "value_asc", "label": "性价比优先"},
                {"key": "price_asc", "label": "租金从低到高"},
                {"key": "price_desc", "label": "租金从高到低"},
                {"key": "area_desc", "label": "面积从大到小"},
                {"key": "latest", "label": "最新上架"},
            ],
        },
        "sale": {
            "price_bands": [
                {"label": "100万以下", "min": None, "max": 100},
                {"label": "100-150万", "min": 100, "max": 150},
                {"label": "150-200万", "min": 150, "max": 200},
                {"label": "200-300万", "min": 200, "max": 300},
                {"label": "300万以上", "min": 300, "max": None},
            ],
            "bedrooms": [
                {"label": "一室", "value": 1},
                {"label": "二室", "value": 2},
                {"label": "三室", "value": 3},
                {"label": "四室及以上", "value": 4},
            ],
            "area_bands": [
                {"label": "70㎡以下", "min": None, "max": 70},
                {"label": "70-90㎡", "min": 70, "max": 90},
                {"label": "90-120㎡", "min": 90, "max": 120},
                {"label": "120-150㎡", "min": 120, "max": 150},
                {"label": "150㎡以上", "min": 150, "max": None},
            ],
            "floor_bands": ["一层", "低楼层", "中楼层", "高楼层", "顶层", "地下室"],
            "exclude_floor_bands": [
                {"key": "一层", "label": "不看一层"},
                {"key": "顶层", "label": "不看顶层"},
                {"key": "地下室", "label": "不看地下室"},
            ],
            "orientations": ["南", "东南", "东", "西南", "西", "北"],
            "vision_tags": [
                {"key": "has_balcony", "label": "带阳台"},
                {"key": "has_terrace", "label": "带露台"},
                {"key": "has_garden", "label": "带花园"},
                {"key": "has_study", "label": "独立书房"},
                {"key": "has_walk_in_closet", "label": "衣帽间"},
                {"key": "has_open_kitchen", "label": "开放式厨房"},
                {"key": "is_duplex", "label": "复式"},
                {"key": "has_wet_dry_separation", "label": "干湿分离"},
                {"key": "has_bright_bathroom", "label": "明卫"},
                {"key": "has_bright_kitchen", "label": "明厨"},
            ],
            "sorts": [
                {"key": "value_asc", "label": "性价比优先"},
                {"key": "price_asc", "label": "总价从低到高"},
                {"key": "price_desc", "label": "总价从高到低"},
                {"key": "area_desc", "label": "面积从大到小"},
                {"key": "latest", "label": "最新上架"},
            ],
        },
    }


class MapFinderService:
    """Orchestrates read-only map queries, POI cache fallback, and collections."""

    def __init__(
        self,
        *,
        settings: Settings,
        geo_master: GeoMasterStore,
        public_index: PublicIndexStore,
        share_store: ShareRuntimeStore | None = None,
        now: Callable[[], datetime] | None = None,
        suggest_fallback: Callable[[str, str | None], list[dict[str, Any]]] | None = None,
        live_crm_client: Any | None = None,
    ) -> None:
        self._settings = settings
        self._geo_master = geo_master
        self._public_index = public_index
        self._share_store = share_store or ShareRuntimeStore(
            settings.share_db_path
            or str(Path(geo_master.db_path).with_name("share_collections.sqlite3")),
            flush_interval_sec=settings.share_view_flush_interval_sec,
            flush_batch_size=settings.share_view_flush_batch_size,
        )
        self._now = now or (lambda: datetime.now(UTC))
        self._suggest_fallback = suggest_fallback
        self._live_crm_client = live_crm_client

    @property
    def is_live_mode(self) -> bool:
        return self._live_crm_client is not None

    def health(self) -> dict[str, Any]:
        gm_ready = self._geo_master.exists()
        gm_stats = self._geo_master.stats()
        gm_meta = self._geo_master.get_meta()
        sh_stats = self._share_store.stats()

        if self.is_live_mode:
            degraded_reasons: list[str] = []
            if not gm_ready:
                degraded_reasons.append("geo_master_missing")
            live_health: dict[str, Any] | None = None
            try:
                live_health = self._live_crm_client.health()
            except LiveMapUpstreamError as exc:
                degraded_reasons.append(f"live_crm:{exc.code}")
            except Exception:
                degraded_reasons.append("live_crm_unreachable")
            within_window = bool(live_health.get("within_window")) if live_health else False
            if live_health is not None:
                if live_health.get("enabled") is not True:
                    degraded_reasons.append("live_crm_disabled")
                if within_window and live_health.get("crm_connection_state") != "ready":
                    degraded_reasons.append("live_crm_session_unavailable")
                if live_health.get("publication_ready") is False:
                    degraded_reasons.append("publication_unavailable")
            return {
                "service": "client_map_finder",
                "mode": "live_crm",
                "status": "ok" if not degraded_reasons else "degraded",
                "degraded_reasons": degraded_reasons,
                "within_window": within_window,
                "availability": "degraded" if degraded_reasons else ("ready" if within_window else "sleeping"),
                "geo_master_ready": gm_ready,
                "public_index_ready": False,
                "geo_master": {
                    **gm_stats,
                    "city_id": gm_meta.get("city_id", "510100"),
                    "city_name": gm_meta.get("city_name", "成都市"),
                    "static_seeded_at": gm_meta.get("static_seeded_at"),
                    "community_synced_at": gm_meta.get("community_synced_at"),
                },
                "live_crm": (
                    {key: live_health[key] for key in ("mode", "window_start", "window_end") if key in live_health}
                    if live_health is not None else None
                ),
            }

        idx_ready = self._public_index.is_ready()
        idx_meta = self._public_index.get_meta()
        biz_counts = self._public_index.count_by_biz() if idx_ready else {}

        degraded_reasons = []
        if not gm_ready:
            degraded_reasons.append("geo_master_missing")
        if not idx_ready:
            degraded_reasons.append("public_index_missing")

        for biz in self._settings.required_businesses:
            cnt = biz_counts.get(biz, 0)
            if cnt <= 0:
                degraded_reasons.append(f"empty_required_business:{biz}")

        built_at_raw = idx_meta.get("built_at")
        if idx_ready:
            built_dt = _parse_utc_dt(built_at_raw)
            if built_dt is None:
                degraded_reasons.append("stale_index")
            else:
                now_dt = self._now().astimezone(UTC)
                age_sec = (now_dt - built_dt).total_seconds()
                if age_sec > self._settings.max_index_age_seconds:
                    degraded_reasons.append("stale_index")

        rental_cnt = biz_counts.get("rental", int(idx_meta.get("rental_count", 0) or 0))
        sale_cnt = biz_counts.get("sale", int(idx_meta.get("sale_count", 0) or 0))

        return {
            "service": "client_map_finder",
            "mode": "offline_archive",
            "status": "ok" if not degraded_reasons else "degraded",
            "degraded_reasons": degraded_reasons,
            "geo_master_ready": gm_ready,
            "public_index_ready": idx_ready,
            "geo_master": {
                **gm_stats,
                "city_id": gm_meta.get("city_id", "510100"),
                "city_name": gm_meta.get("city_name", "成都市"),
                "static_seeded_at": gm_meta.get("static_seeded_at"),
                "community_synced_at": gm_meta.get("community_synced_at"),
            },
            "share_runtime": sh_stats,
            "public_index": {
                "built_at": built_at_raw,
                "rental_count": rental_cnt,
                "sale_count": sale_cnt,
                "total_count": rental_cnt + sale_cnt,
                "filtered_fake_plan_count": int(idx_meta.get("filtered_fake_plan_count", 0) or 0),
                "geo_located_count": int(idx_meta.get("geo_located_count", 0) or 0),
                "geo_coverage_pct": float(idx_meta.get("geo_coverage_pct", 0.0) or 0.0),
            },
        }

    def get_init_payload(self, *, include_biz_borders: bool = False) -> dict[str, Any]:
        meta = self._geo_master.get_meta()
        districts = self._geo_master.list_districts()
        bizcircles = self._geo_master.list_bizcircles()
        lines = self._geo_master.list_subway_lines()
        stations = self._geo_master.list_subway_stations()

        stations_by_line: dict[str, list[dict[str, Any]]] = {}
        for st in stations:
            stations_by_line.setdefault(st.line_id, []).append(
                {
                    "station_id": st.station_id,
                    "name": st.name,
                    "lat": st.lat,
                    "lng": st.lng,
                    "seq": st.seq,
                }
            )

        return {
            "city": {
                "city_id": meta.get("city_id", "510100"),
                "city_name": meta.get("city_name", "成都市"),
                "coord_system": "BD-09",
                "center": {"lat": 30.679943, "lng": 104.067923},
            },
            "districts": [
                {
                    "district_id": d.district_id,
                    "name": d.name,
                    "center_lat": d.center_lat,
                    "center_lng": d.center_lng,
                    "border_text": d.border_text,
                }
                for d in districts
            ],
            "bizcircles": [
                {
                    "bizcircle_id": b.bizcircle_id,
                    "district_id": b.district_id,
                    "name": b.name,
                    "center_lat": b.center_lat,
                    "center_lng": b.center_lng,
                    **({"border_text": b.border_text} if include_biz_borders else {}),
                }
                for b in bizcircles
            ],
            "subway_lines": [
                {
                    "line_id": l.line_id,
                    "name": l.name,
                    "sort_order": l.sort_order,
                    "stations": stations_by_line.get(l.line_id, []),
                }
                for l in lines
            ],
            "tile_config": {
                "url_template": self._settings.tile_url_template,
                "subdomains": self._settings.tile_subdomains,
                "attribution": self._settings.tile_attribution,
            },
            "filters": _client_filter_dictionaries(),
        }

    def query_bubbles(
        self,
        *,
        biz_type: str,
        bounds: MapBounds | None,
        zoom: int,
        circle: tuple[float, float, float] | None = None,
        polygon: Sequence[LatLng] | None = None,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        subway_line_id: str | None = None,
        subway_station_id: str | None = None,
        max_subway_distance_m: int = 1500,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.is_live_mode:
            payload = self._build_live_spatial_payload(
                biz_type=biz_type,
                bounds=bounds,
                zoom=zoom,
                circle=circle,
                polygon=polygon,
                district_id=district_id,
                biz_circle=biz_circle,
                community_key=community_key,
                subway_line_id=subway_line_id,
                subway_station_id=subway_station_id,
                max_subway_distance_m=max_subway_distance_m,
                filters=filters,
            )
            return self._live_crm_client.query_bubbles(payload)

        community_keys_in: Sequence[str] | None = None
        if subway_line_id or subway_station_id:
            matched = self._geo_master.find_community_keys_near_subway(
                line_id=subway_line_id,
                station_id=subway_station_id,
                max_distance_m=max_subway_distance_m,
            )
            community_keys_in = sorted(matched)

        level, bubbles = self._public_index.query_bubbles(
            biz_type=biz_type,
            bounds=bounds,
            zoom=zoom,
            circle=circle,
            polygon=polygon,
            district_id=district_id,
            biz_circle=biz_circle,
            community_key=community_key,
            community_keys_in=community_keys_in,
            filters=filters,
        )

        # Fill district/bizcircle centroids from geo_master when listings lack coords
        if level == "district":
            d_centers = {
                d.district_id: (d.center_lat, d.center_lng)
                for d in self._geo_master.list_districts()
            }
            for b in bubbles:
                if (b.get("lat") is None or b.get("lng") is None) and b["id"] in d_centers:
                    b["lat"], b["lng"] = d_centers[b["id"]]
        elif level == "bizcircle":
            b_centers = {
                (b.district_id or "", b.name): (b.center_lat, b.center_lng)
                for b in self._geo_master.list_bizcircles()
            }
            b_by_name = {
                b.name: (b.center_lat, b.center_lng)
                for b in self._geo_master.list_bizcircles()
            }
            for b in bubbles:
                if b.get("lat") is None or b.get("lng") is None:
                    coords = b_centers.get((b.get("district_id") or "", b["name"])) or b_by_name.get(b["name"])
                    if coords:
                        b["lat"], b["lng"] = coords

        total_count = sum(int(b["count"]) for b in bubbles)
        return {
            "biz_type": biz_type,
            "zoom": zoom,
            "level": level,
            "total_count": total_count,
            "bubbles": bubbles,
        }

    def query_listings(
        self,
        *,
        biz_type: str,
        bounds: MapBounds | None = None,
        circle: tuple[float, float, float] | None = None,
        polygon: Sequence[LatLng] | None = None,
        subway_line_id: str | None = None,
        subway_station_id: str | None = None,
        max_subway_distance_m: int = 1500,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        filters: dict[str, Any] | None = None,
        sort: str = "value_asc",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        if self.is_live_mode:
            payload = self._build_live_spatial_payload(
                biz_type=biz_type,
                bounds=bounds,
                circle=circle,
                polygon=polygon,
                district_id=district_id,
                biz_circle=biz_circle,
                community_key=community_key,
                subway_line_id=subway_line_id,
                subway_station_id=subway_station_id,
                max_subway_distance_m=max_subway_distance_m,
                filters=filters,
                sort=sort,
                page=page,
                page_size=page_size,
            )
            raw_resp = self._live_crm_client.query_listings(payload)
            result = dict(raw_resp)
            total = int(result.get("total") or 0)
            result["page"] = page
            result["page_size"] = page_size
            result.setdefault("has_more", (page * page_size) < total)
            if community_key and "community_profile" not in result:
                profile_payload = self._build_community_profile_payload(
                    community_key, include_stats=False
                )
                if profile_payload is not None:
                    result["community_profile"] = profile_payload
            return result

        community_keys_in: Sequence[str] | None = None
        if subway_line_id or subway_station_id:
            matched = self._geo_master.find_community_keys_near_subway(
                line_id=subway_line_id,
                station_id=subway_station_id,
                max_distance_m=max_subway_distance_m,
            )
            community_keys_in = sorted(matched)

        total, items = self._public_index.query_listings(
            biz_type=biz_type,
            bounds=bounds,
            circle=circle,
            polygon=polygon,
            district_id=district_id,
            biz_circle=biz_circle,
            community_key=community_key,
            community_keys_in=community_keys_in,
            filters=filters,
            sort=sort,
            page=page,
            page_size=page_size,
        )
        result: dict[str, Any] = {
            "biz_type": biz_type,
            "total": total,
            "page": page,
            "page_size": page_size,
            "has_more": (page * page_size) < total,
            "items": items,
        }
        if community_key:
            result["community_profile"] = self._build_community_profile_payload(
                community_key, include_stats=True
            )
        return result

    def _build_community_profile_payload(
        self,
        community_key: str,
        *,
        include_stats: bool = False,
    ) -> dict[str, Any] | None:
        profile = self._geo_master.get_community_profile(community_key)
        summary = (
            None
            if (self.is_live_mode or not include_stats)
            else self._public_index.get_community_summary(community_key)
        )
        if profile is None and summary is None:
            return None

        payload: dict[str, Any] = {
            "community_key": community_key,
            "build_year": profile.build_year if profile else None,
            "build_type": profile.build_type if profile else None,
            "build_struct": profile.build_struct if profile else None,
            "building_cnt": profile.building_cnt if profile else None,
            "tenement_fee": profile.tenement_fee if profile else None,
            "green_rate": profile.green_rate if profile else None,
            "cubage_rate": profile.cubage_rate if profile else None,
            "car_ratio": profile.car_ratio if profile else None,
            "has_lift": profile.has_lift if profile else None,
            "lift_house_ratio": profile.lift_house_ratio if profile else None,
            "water_type": profile.water_type if profile else None,
            "electric_type": profile.electric_type if profile else None,
            "gas": profile.gas if profile else None,
            "school_info": profile.school_info if profile else None,
        }
        if include_stats:
            subways = self._geo_master.get_community_subway_edges(community_key)
            payload.update(
                {
                    "community_name": summary["community_name"] if summary else None,
                    "district_id": summary["district_id"] if summary else None,
                    "district_name": summary["district_name"] if summary else None,
                    "biz_circle": summary["biz_circle"] if summary else None,
                    "lat": summary["lat"] if summary else None,
                    "lng": summary["lng"] if summary else None,
                    "rental_count": summary["rental_count"] if summary else 0,
                    "rental_avg_price": summary["rental_avg_price"] if summary else None,
                    "rental_median_price": summary["rental_median_price"] if summary else None,
                    "sale_count": summary["sale_count"] if summary else 0,
                    "sale_avg_price": summary["sale_avg_price"] if summary else None,
                    "sale_median_price": summary["sale_median_price"] if summary else None,
                    "nearest_subways": [
                        {
                            "station_id": e.station_id,
                            "line_id": e.line_id,
                            "line_name": e.line_name,
                            "station_name": e.station_name,
                            "distance_m": e.distance_m,
                            "walk_minutes": e.walk_minutes,
                        }
                        for e in subways
                    ],
                }
            )
        return payload

    def get_listing_detail(self, public_code: str) -> dict[str, Any] | None:
        if self.is_live_mode:
            return self._live_crm_client.get_listing_detail(public_code)

        row = self._public_index.get_listing_row(public_code)
        if row is None:
            return None

        is_fake_plan = bool(row["is_photo_not_plan"])
        ckey = row["community_key"]
        profile_payload = self._build_community_profile_payload(ckey) if ckey else None
        subways = self._geo_master.get_community_subway_edges(ckey) if ckey else []
        stats = self._public_index.get_price_stats(
            row["biz_type"], ckey, row["bedrooms"]
        )
        comparables = self._public_index.get_comparable_listings(
            biz_type=row["biz_type"],
            community_key=ckey,
            bedrooms=row["bedrooms"],
            price_num=float(row["price_num"]),
            exclude_public_code=public_code,
            limit=4,
        )

        return {
            "public_code": row["public_code"],
            "biz_type": row["biz_type"],
            "del_type": row["del_type"],
            "rent_mode": row["rent_mode"],
            "is_trusteeship": bool(row["is_trusteeship"]),
            "community_key": ckey,
            "community_name": row["community_name"],
            "district_id": row["district_id"],
            "district_name": row["district_name"],
            "biz_circle": row["biz_circle"],
            "lat": row["lat"],
            "lng": row["lng"],
            "price_num": row["price_num"],
            "unit_price": row["unit_price"],
            "area_sqm": row["area_sqm"],
            "bedrooms": row["bedrooms"],
            "halls": row["halls"],
            "bathrooms": row["bathrooms"],
            "layout_text": row["layout_text"],
            "orientation": row["orientation"],
            "floor_band": row["floor_band"],
            "total_floors": row["total_floors"],
            "fitment": row["fitment"],
            "has_elevator": bool(row["has_elevator"]) if row["has_elevator"] is not None else None,
            "build_year": row["build_year"],
            "listed_at": row["listed_at"],
            "cover_thumb_url": row["cover_thumb_url"],
            "cover_large_url": row["cover_large_url"],
            "floor_plan_url": None if is_fake_plan else row["floor_plan_url"],
            "photo_groups": json.loads(row["photos_json"] or "[]"),
            "vision": {
                "has_balcony": row["has_balcony"],
                "balcony_count": row["balcony_count"],
                "has_garden": row["has_garden"],
                "garden_position": row["garden_position"],
                "has_terrace": row["has_terrace"],
                "has_study": row["has_study"],
                "has_walk_in_closet": row["has_walk_in_closet"],
                "has_open_kitchen": row["has_open_kitchen"],
                "is_duplex": row["is_duplex"],
                "is_photo_not_plan": is_fake_plan,
                "toilet_type": row["toilet_type"],
                "has_smart_toilet": row["has_smart_toilet"],
                "has_wet_dry_separation": row["has_wet_dry_separation"],
                "has_bright_bathroom": row["has_bright_bathroom"],
                "has_bright_kitchen": row["has_bright_kitchen"],
                "decoration_level": row["decoration_level"],
                "lighting": row["lighting"],
                "has_washing_machine": row["has_washing_machine"],
                "has_fridge": row["has_fridge"],
                "has_floor_to_ceiling_window": row["has_floor_to_ceiling_window"],
                "highlights": json.loads(row["vision_highlights_json"] or "[]"),
                "notices": json.loads(row["vision_notices_json"] or "[]"),
            },
            "community_profile": profile_payload,
            "nearest_subways": [
                {
                    "station_id": e.station_id,
                    "line_id": e.line_id,
                    "line_name": e.line_name,
                    "station_name": e.station_name,
                    "distance_m": e.distance_m,
                    "walk_minutes": e.walk_minutes,
                }
                for e in subways
            ],
            "price_benchmark": {
                "sample_count": stats["sample_count"] if stats else 1,
                "p25": stats["p25"] if stats else row["price_num"],
                "p50": stats["p50"] if stats else row["price_num"],
                "p75": stats["p75"] if stats else row["price_num"],
                "price_vs_community_pct": row["price_vs_community_pct"],
            },
            "comparable_listings": comparables,
        }

    def suggest(
        self,
        *,
        query: str,
        biz_type: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        raw_q = query.strip()
        if not raw_q:
            return {"query": "", "source": "empty", "items": []}

        if self.is_live_mode:
            local_items = self._suggest_geo_master_local(
                raw_q, biz_type=biz_type, limit=limit
            )
            if local_items:
                return {"query": raw_q, "source": "geo_master_local", "items": local_items}
        else:
            local_items = self._public_index.suggest_local(
                raw_q, biz_type=biz_type, limit=limit
            )
            if local_items:
                return {"query": raw_q, "source": "local_fts", "items": local_items}

        query_norm = raw_q.lower()
        now_dt = self._now()
        cache_status, cached_items = self._share_store.lookup_poi_cache(query_norm, now=now_dt)
        if cache_status == "hit":
            return {"query": raw_q, "source": "poi_cache", "items": cached_items[:limit]}
        if cache_status == "negative":
            return {"query": raw_q, "source": "negative_cache", "items": []}

        fallback_items: list[dict[str, Any]] | None = None
        if self.is_live_mode and self._suggest_fallback is None:
            try:
                live_res = self._live_crm_client.suggest(
                    raw_q, biz_type=biz_type, limit=limit
                )
                fallback_items = live_res.get("items") or []
            except LiveMapUpstreamError as exc:
                if exc.code == "OUTSIDE_CRM_WINDOW":
                    return {"query": raw_q, "source": "outside_window", "items": []}
                return {"query": raw_q, "source": "live_upstream_error", "items": []}
        elif self._suggest_fallback is not None:
            fallback_items = self._suggest_fallback(raw_q, biz_type)
        elif self._settings.suggest_fallback_url:
            try:
                resp = httpx.get(
                    self._settings.suggest_fallback_url,
                    params={"q": raw_q, **({"biz_type": biz_type} if biz_type else {})},
                    timeout=5.0,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    fallback_items = data.get("items") or data.get("data") or []
            except Exception:
                fallback_items = None
        else:
            return {"query": raw_q, "source": "local_miss", "items": []}

        cleaned: list[dict[str, Any]] = []
        for item in fallback_items or []:
            if not isinstance(item, dict):
                continue
            title = sanitize_public_text(item.get("title") or item.get("name") or item.get("text"))
            if not title:
                continue
            cleaned.append(
                {
                    "item_type": str(item.get("item_type") or item.get("type") or "poi"),
                    "item_id": str(item.get("item_id") or item.get("id") or title),
                    "biz_type": str(item.get("biz_type") or biz_type or "all"),
                    "title": title,
                    "subtitle": sanitize_public_text(item.get("subtitle") or item.get("districtName")) or "地标",
                    "lat": float(item["lat"]) if item.get("lat") is not None else (float(item["latitude"]) if item.get("latitude") is not None else None),
                    "lng": float(item["lng"]) if item.get("lng") is not None else (float(item["longitude"]) if item.get("longitude") is not None else None),
                    "district_id": None,
                    "district_name": sanitize_public_text(item.get("district_name") or item.get("districtName")),
                    "biz_circle": sanitize_public_text(item.get("biz_circle") or item.get("bizcircleName")),
                    "listing_count": int(item.get("listing_count") or 0),
                }
            )
        self._share_store.put_poi_cache(query_norm, raw_q, cleaned, now=now_dt, negative_ttl_days=7)
        return {
            "query": raw_q,
            "source": "fallback_cached" if cleaned else "fallback_negative_cached",
            "items": cleaned[:limit],
        }

    def create_collection(
        self,
        *,
        kind: str = "client_wishlist",
        title: str | None,
        subtitle: str | None,
        default_biz: str,
        config: dict[str, Any],
        pinned_codes: Sequence[str],
    ) -> dict[str, Any]:
        if kind != "client_wishlist":
            raise CollectionValidationError("Public endpoint only supports kind='client_wishlist'")

        dedup_codes = list(dict.fromkeys(c.strip().upper() for c in pinned_codes if c and c.strip()))
        invalid_codes = [c for c in dedup_codes if not PUBLIC_CODE_RE.match(c)]
        if invalid_codes:
            raise CollectionValidationError(
                f"Invalid public_code(s): {', '.join(invalid_codes[:5])}"
            )
        if len(dedup_codes) > 50:
            raise CollectionValidationError("pinned_codes cannot exceed 50 items")

        leaks = scan_sensitive_leaks(
            {"title": title, "subtitle": subtitle, "config": config}
        )
        if leaks:
            cats = ", ".join(sorted({item.split(":", 1)[0] for item in leaks}))
            raise CollectionValidationError(
                f"Input contains disallowed sensitive content ({cats})"
            )

        if self.is_live_mode:
            found_map = (
                self._live_crm_client.get_listings_by_codes(dedup_codes)
                if dedup_codes
                else {}
            )
            existing = set(found_map.keys())
        else:
            existing = self._public_index.existing_public_codes(dedup_codes)
        missing = [c for c in dedup_codes if c not in existing]
        if missing:
            raise CollectionValidationError(f"Unknown public_code(s): {', '.join(missing[:5])}")

        now_dt = self._now().astimezone(UTC)
        expires_at = (
            now_dt + timedelta(days=max(1, self._settings.client_share_ttl_days))
        ).isoformat()
        clean_config = sanitize_config_dict(config)
        record = self._share_store.create_share_collection(
            kind="client_wishlist",
            title=sanitize_public_text(title),
            subtitle=sanitize_public_text(subtitle),
            default_biz=default_biz,
            config=clean_config,
            pinned_codes=dedup_codes,
            expires_at=expires_at,
            now=now_dt,
        )
        return {
            "short_id": record.short_id,
            "kind": record.kind,
            "title": record.title,
            "subtitle": record.subtitle,
            "default_biz": record.default_biz,
            "config": record.config,
            "pinned_codes": list(record.pinned_codes),
            "view_count": record.view_count,
            "created_at": record.created_at,
            "expires_at": record.expires_at,
        }

    def get_collection(self, short_id: str) -> dict[str, Any] | None:
        record = self._share_store.get_share_collection(
            short_id, increment_view=True, now=self._now()
        )
        if record is None:
            return None
        if self.is_live_mode:
            pinned_listings = (
                self._live_crm_client.get_listings_by_codes(record.pinned_codes)
                if record.pinned_codes
                else {}
            )
        else:
            pinned_listings = self._public_index.get_listings_by_codes(record.pinned_codes)
        return {
            "short_id": record.short_id,
            "kind": record.kind,
            "title": record.title,
            "subtitle": record.subtitle,
            "default_biz": record.default_biz,
            "config": record.config,
            "pinned_codes": [code for code in record.pinned_codes if code in pinned_listings],
            "unavailable_pins": sum(code not in pinned_listings for code in record.pinned_codes),
            "pinned_listings": pinned_listings,
            "view_count": record.view_count,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
            "expires_at": record.expires_at,
        }

    @staticmethod
    def _build_live_spatial_payload(
        *,
        biz_type: str,
        bounds: MapBounds | None,
        zoom: int | None = None,
        circle: tuple[float, float, float] | None = None,
        polygon: Sequence[LatLng] | None = None,
        district_id: str | None = None,
        biz_circle: str | None = None,
        community_key: str | None = None,
        subway_line_id: str | None = None,
        subway_station_id: str | None = None,
        max_subway_distance_m: int = 1500,
        filters: dict[str, Any] | None = None,
        sort: str | None = None,
        page: int | None = None,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "biz_type": biz_type,
            "bounds": (
                {
                    "min_lat": bounds.min_lat,
                    "max_lat": bounds.max_lat,
                    "min_lng": bounds.min_lng,
                    "max_lng": bounds.max_lng,
                }
                if bounds
                else None
            ),
            "circle": (
                {"lat": circle[0], "lng": circle[1], "radius_m": circle[2]}
                if circle
                else None
            ),
            "polygon": [{"lat": p.lat, "lng": p.lng} for p in polygon] if polygon else None,
            "district_id": district_id,
            "biz_circle": biz_circle,
            "community_key": community_key,
            "subway_line_id": subway_line_id,
            "subway_station_id": subway_station_id,
            "max_subway_distance_m": max_subway_distance_m,
            "filters": dict(filters or {}),
        }
        if zoom is not None:
            payload["zoom"] = zoom
        if sort is not None:
            payload["sort"] = sort
        if page is not None:
            payload["page"] = page
        if page_size is not None:
            payload["page_size"] = page_size
        return payload

    def _suggest_geo_master_local(
        self, raw_q: str, *, biz_type: str | None, limit: int
    ) -> list[dict[str, Any]]:
        if not self._geo_master.exists():
            return []
        q_low = raw_q.lower()
        results: list[dict[str, Any]] = []
        d_names = {d.district_id: d.name for d in self._geo_master.list_districts()}
        for d in self._geo_master.list_districts():
            if q_low in d.name.lower():
                results.append(
                    {
                        "item_type": "district",
                        "item_id": d.district_id,
                        "biz_type": biz_type or "all",
                        "title": d.name,
                        "subtitle": "行政区",
                        "lat": d.center_lat,
                        "lng": d.center_lng,
                        "district_id": d.district_id,
                        "district_name": d.name,
                        "biz_circle": None,
                        "listing_count": 0,
                    }
                )
        for b in self._geo_master.list_bizcircles():
            if q_low in b.name.lower():
                dname = d_names.get(b.district_id or "", "")
                results.append(
                    {
                        "item_type": "bizcircle",
                        "item_id": b.name,
                        "biz_type": biz_type or "all",
                        "title": b.name,
                        "subtitle": f"{dname} · 商圈" if dname else "商圈",
                        "lat": b.center_lat,
                        "lng": b.center_lng,
                        "district_id": b.district_id,
                        "district_name": dname or None,
                        "biz_circle": b.name,
                        "listing_count": 0,
                    }
                )
        lines = {ln.line_id: ln.name for ln in self._geo_master.list_subway_lines()}
        for st in self._geo_master.list_subway_stations():
            if q_low in st.name.lower():
                results.append(
                    {
                        "item_type": "subway_station",
                        "item_id": st.station_id,
                        "biz_type": biz_type or "all",
                        "title": f"{st.name} (地铁站)",
                        "subtitle": lines.get(st.line_id, "地铁站"),
                        "lat": st.lat,
                        "lng": st.lng,
                        "district_id": None,
                        "district_name": None,
                        "biz_circle": None,
                        "listing_count": 0,
                    }
                )
        for c in self._geo_master.list_communities():
            if q_low in c.name.lower() or (c.alias and q_low in c.alias.lower()):
                sub = " ".join(x for x in (c.district_name, c.biz_circle, c.alias) if x)
                results.append(
                    {
                        "item_type": "community",
                        "item_id": c.community_key,
                        "biz_type": biz_type or "all",
                        "title": c.name,
                        "subtitle": sub or "小区",
                        "lat": c.lat,
                        "lng": c.lng,
                        "district_id": c.district_id,
                        "district_name": c.district_name,
                        "biz_circle": c.biz_circle,
                        "listing_count": 0,
                    }
                )
            if len(results) >= limit * 2:
                break
        return results[:limit]
