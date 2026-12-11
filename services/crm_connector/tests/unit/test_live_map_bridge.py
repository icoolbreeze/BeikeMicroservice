"""Unit and adversarial tests for LiveMapBridge and /api/v1/internal/live-map/*."""

from __future__ import annotations

import concurrent.futures
import json
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from app.application import live_map_bridge as lmb
from app.application.live_map_bridge import (
    LiveMapBridge,
    LiveMapRateLimitedError,
    LiveMapWindowClosedError,
    is_within_live_window,
)
from app.application.service import ConnectorService
from app.domain.errors import AuthenticationRequiredError
from app.domain.models import (
    ConnectionState,
    ListingDetailInfo,
    ListingPropertyInfo,
    ListingProspect,
    Principal,
    ProspectPhoto,
    ProviderStatus,
    RentalListing,
    RentalListingFilters,
    RentalListingPage,
    RentalMapBubble,
    RentalMapBubbleFilters,
    RentalMapSuggestion,
    RentalMapSuggestionFilters,
    SaleListing,
    SaleListingDetail,
    SaleListingFilters,
    SaleListingPage,
    SaleMaintainField,
    SaleMaintainInfo,
    SaleMaintainModule,
    SaleMapBubble,
    SaleMapBubbleFilters,
    SaleMapSuggestion,
    SaleOwnerRecommend,
    TrusteeshipDetail,
    TrusteeshipManagerInfo,
    TrusteeshipProspectPhoto,
)
from app.infrastructure.rental_archive_store import (
    ArchiveListingRow,
    DETAIL_STATUS_COMPLETE,
    RentalArchiveStore,
)
from app.infrastructure.sale_archive_store import (
    ArchiveListingRow as SaleArchiveListingRow,
    SaleArchiveStore,
)
from app.infrastructure.settings import Settings
from app.main import create_app

SHANGHAI = ZoneInfo("Asia/Shanghai")

_GEO_SCHEMA = """
CREATE TABLE geo_districts (
    district_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    center_lat REAL,
    center_lng REAL,
    border_text TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE geo_bizcircles (
    bizcircle_id TEXT PRIMARY KEY,
    district_id TEXT,
    name TEXT NOT NULL,
    center_lat REAL,
    center_lng REAL,
    border_text TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE geo_subway_lines (
    line_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE geo_subway_stations (
    station_id TEXT PRIMARY KEY,
    line_id TEXT NOT NULL,
    name TEXT NOT NULL,
    lat REAL NOT NULL,
    lng REAL NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE geo_communities (
    community_key TEXT PRIMARY KEY,
    resblock_id TEXT,
    name TEXT NOT NULL,
    alias TEXT,
    district_id TEXT,
    district_name TEXT,
    biz_circle TEXT,
    lat REAL,
    lng REAL,
    source TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE community_profiles (
    community_key TEXT PRIMARY KEY,
    build_year INTEGER,
    build_type TEXT,
    build_struct TEXT,
    building_cnt INTEGER,
    tenement_fee TEXT,
    green_rate REAL,
    cubage_rate REAL,
    car_ratio TEXT,
    has_lift TEXT,
    lift_house_ratio TEXT,
    water_type TEXT,
    electric_type TEXT,
    gas TEXT,
    school_info TEXT,
    source TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE community_subway_edges (
    community_key TEXT NOT NULL,
    station_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    line_name TEXT NOT NULL,
    station_name TEXT NOT NULL,
    distance_m INTEGER NOT NULL,
    walk_minutes INTEGER NOT NULL,
    PRIMARY KEY (community_key, station_id)
);
CREATE TABLE geo_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

_VISION_SCHEMA = """
CREATE TABLE listing_vision (
    biz TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    floor_plan_status TEXT NOT NULL DEFAULT 'ok',
    vision_status TEXT NOT NULL DEFAULT 'ready',
    has_balcony INTEGER,
    balcony_count INTEGER,
    has_garden INTEGER,
    garden_position TEXT,
    has_terrace INTEGER,
    has_study INTEGER,
    has_walk_in_closet INTEGER,
    has_open_kitchen INTEGER,
    is_duplex INTEGER,
    is_photo_not_plan INTEGER,
    rooms_conflict INTEGER,
    use_conflict INTEGER,
    use_kind TEXT,
    is_parking INTEGER,
    is_shop INTEGER,
    is_office INTEGER,
    is_warehouse INTEGER,
    source_url TEXT,
    PRIMARY KEY (biz, listing_id)
);
CREATE TABLE listing_photo_vision (
    biz TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    photo_status TEXT NOT NULL DEFAULT 'ready',
    toilet_type TEXT,
    has_smart_toilet INTEGER,
    has_wet_dry_separation INTEGER,
    has_bright_bathroom INTEGER,
    has_bright_kitchen INTEGER,
    decoration_level TEXT,
    lighting TEXT,
    has_washing_machine INTEGER,
    has_fridge INTEGER,
    has_floor_to_ceiling_window INTEGER,
    PRIMARY KEY (biz, listing_id)
);
"""


def _seed_geo_master(db_path: Path) -> None:
    now = datetime(2026, 12, 7, 6, 0, tzinfo=UTC).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.executescript(_GEO_SCHEMA)
        conn.executemany(
            "INSERT INTO geo_districts VALUES (?, ?, ?, ?, NULL, ?)",
            [
                ("510104", "锦江", 30.6318, 104.1118, now),
                ("510107", "武侯", 30.6300, 104.0400, now),
            ],
        )
        conn.executemany(
            "INSERT INTO geo_bizcircles VALUES (?, ?, ?, ?, ?, NULL, ?)",
            [
                ("BC_NSK", "510104", "牛市口", 30.6430, 104.1140, now),
                ("BC_TX", "510107", "桐梓林", 30.6160, 104.0670, now),
            ],
        )
        conn.executemany(
            "INSERT INTO geo_subway_lines VALUES (?, ?, ?, ?)",
            [
                ("L2", "2号线", 2, now),
                ("L1", "1号线", 1, now),
            ],
        )
        conn.executemany(
            "INSERT INTO geo_subway_stations VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("L2:S1", "L2", "牛市口", 30.6437, 104.1144, 1, now),
                ("L1:S1", "L1", "桐梓林", 30.6165, 104.0678, 1, now),
            ],
        )
        conn.executemany(
            "INSERT INTO geo_communities VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, 'seed', ?)",
            [
                ("id:RES_JJ_1", "RES_JJ_1", "翡翠城", "510104", "锦江", "牛市口", 30.6440, 104.1135, now),
                ("id:RES_JJ_2", "RES_JJ_2", "东大明珠", "510104", "锦江", "牛市口", 30.6750, 104.1650, now),
                ("id:RES_WH_1", "RES_WH_1", "桐梓林壹号", "510107", "武侯", "桐梓林", 30.6170, 104.0680, now),
            ],
        )
        conn.execute(
            "INSERT INTO community_profiles VALUES ('id:RES_JJ_1', 2018, '板楼', '钢混', 12, '2.8元/㎡', 35.0, 2.5, '1:1.2', '有', '2梯4户', '民水', '民电', '有', '盐道街小学', 'seed', ?)",
            (now,),
        )
        # RES_JJ_1 is near L2 (350m), RES_WH_1 is near L1 (220m), RES_JJ_2 has no nearby subway
        conn.executemany(
            "INSERT INTO community_subway_edges VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("id:RES_JJ_1", "L2:S1", "L2", "2号线", "牛市口", 350, 5),
                ("id:RES_WH_1", "L1:S1", "L1", "1号线", "桐梓林", 220, 3),
            ],
        )


def _seed_vision_db(db_path: Path, vision_rows: list[dict[str, Any]], photo_rows: list[dict[str, Any]] | None = None) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.executescript(_VISION_SCHEMA)
        for v in vision_rows:
            conn.execute(
                """
                INSERT INTO listing_vision (
                    biz, listing_id, has_balcony, balcony_count, has_garden, garden_position,
                    has_terrace, has_study, has_walk_in_closet, has_open_kitchen, is_duplex,
                    is_photo_not_plan, is_parking, source_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    v["biz"],
                    v["listing_id"],
                    v.get("has_balcony"),
                    v.get("balcony_count"),
                    v.get("has_garden"),
                    v.get("garden_position"),
                    v.get("has_terrace"),
                    v.get("has_study"),
                    v.get("has_walk_in_closet"),
                    v.get("has_open_kitchen"),
                    v.get("is_duplex"),
                    v.get("is_photo_not_plan"),
                    v.get("is_parking"),
                    v.get("source_url"),
                ),
            )
        for p in photo_rows or []:
            conn.execute(
                """
                INSERT INTO listing_photo_vision (
                    biz, listing_id, toilet_type, has_smart_toilet, has_wet_dry_separation,
                    has_bright_bathroom, has_bright_kitchen, decoration_level, lighting,
                    has_washing_machine, has_fridge, has_floor_to_ceiling_window
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    p["biz"],
                    p["listing_id"],
                    p.get("toilet_type"),
                    p.get("has_smart_toilet"),
                    p.get("has_wet_dry_separation"),
                    p.get("has_bright_bathroom"),
                    p.get("has_bright_kitchen"),
                    p.get("decoration_level"),
                    p.get("lighting"),
                    p.get("has_washing_machine"),
                    p.get("has_fridge"),
                    p.get("has_floor_to_ceiling_window"),
                ),
            )


class _SessionProviderStub:
    def __init__(self, state: ConnectionState = ConnectionState.READY) -> None:
        self.state = state

    def status(self) -> ProviderStatus:
        return ProviderStatus(self.state, f"state={self.state.value}")

    def bound_principal(self) -> Principal | None:
        return Principal(employee_principal="emp-1")


class _SyntheticCrmClient:
    """Deterministic fake CRM client counting every upstream call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.rental_price_by_id: dict[str, float] = {
            "105100111222": 3200.0,
            "TG9900112233": 2400.0,
            "105100333444": 4100.0,
        }
        self.sale_price_by_id: dict[str, float] = {
            "106100333444": 2100000.0,
        }
        self.rental_pages: dict[int, list[RentalListing]] | None = None
        self.sale_pages: dict[int, list[SaleListing]] | None = None
        self.detail_delay_sec: float = 0.0
        self.extra_community_bubbles: list[RentalMapBubble] = []

    def count(self, prefix: str | None = None) -> int:
        if prefix is None:
            return len(self.calls)
        return sum(1 for name, _ in self.calls if name.startswith(prefix))

    def detail_call_count(self) -> int:
        return sum(
            1
            for name, *_ in self.calls
            if name in (
                "get_rental_listing_detail",
                "get_rental_listing_redirect_url",
                "get_trusteeship_detail",
                "get_sale_listing_detail_head",
            )
        )

    def rental_map_bubbles(self, filters: RentalMapBubbleFilters) -> tuple[RentalMapBubble, ...]:
        self.calls.append(("rental_map_bubbles", filters))
        if filters.group_type == "district":
            return (
                RentalMapBubble("510104", "锦江", "district", 30.6318, 104.1118, 12, "12套", "3200元/月"),
                RentalMapBubble("510107", "武侯", "district", 30.6300, 104.0400, 8, "8套", "2900元/月"),
            )
        if filters.group_type == "bizcircle":
            return (
                RentalMapBubble("BC_NSK", "牛市口", "bizcircle", 30.6430, 104.1140, 12, "12套", "3200元/月"),
                RentalMapBubble("BC_TX", "桐梓林", "bizcircle", 30.6160, 104.0670, 8, "8套", "2900元/月"),
            )
        base = [
            RentalMapBubble("RES_JJ_1", "翡翠城", "community", 30.6440, 104.1135, 7, "7套", "3200元/月"),
            RentalMapBubble("RES_JJ_2", "东大明珠", "community", 30.6750, 104.1650, 5, "5套", "2800元/月"),
            RentalMapBubble("RES_WH_1", "桐梓林壹号", "community", 30.6170, 104.0680, 8, "8套", "2900元/月"),
        ]
        by_id = {b.bubble_id: b for b in base}
        for extra in self.extra_community_bubbles:
            by_id[extra.bubble_id] = extra
        return tuple(by_id.values())

    def sale_map_bubbles(self, filters: SaleMapBubbleFilters) -> tuple[SaleMapBubble, ...]:
        self.calls.append(("sale_map_bubbles", filters))
        if filters.group_type == "district":
            return (
                SaleMapBubble("510104", "锦江", 5, 22000.0, 30.6318, 104.1118, "锦江"),
                SaleMapBubble("510107", "武侯", 4, 21000.0, 30.6300, 104.0400, "武侯"),
            )
        return (
            SaleMapBubble("RES_JJ_1", "翡翠城", 3, 22500.0, 30.6440, 104.1135, "牛市口"),
            SaleMapBubble("RES_WH_1", "桐梓林壹号", 4, 21000.0, 30.6170, 104.0680, "桐梓林"),
        )

    def search_rental_listings(self, filters: RentalListingFilters) -> RentalListingPage:
        self.calls.append(("search_rental_listings", filters))
        if self.rental_pages is not None:
            items = tuple(self.rental_pages.get(filters.page, []))
            has_more = (filters.page + 1) in self.rental_pages
            total = sum(len(v) for v in self.rental_pages.values())
            return RentalListingPage(items=items, page=filters.page, page_size=filters.page_size, total=total, has_more=has_more, request_id="r-page")

        all_rows = [
            RentalListing(
                listing_id="105100111222",
                community="翡翠城",
                layout="2室1厅1卫",
                area_sqm=78.5,
                monthly_rent_yuan=self.rental_price_by_id["105100111222"],
                orientation="南",
                visible_scope="all",
                del_type=2,
                rent_mode_label="整租",
                title_image_url="https://img.ljcdn.com/110000-inspection/r1.jpg",
                floor_plan_image_url="https://img.ljcdn.com/hdic-frame/r1_plan.jpg",
                maintain_org="锦江一店",
                floor_desc="中楼层",
                total_floors=24,
                house_grade="A级",
                follow_total=9,
                external_url_ke="https://ke.com/internal/105100111222",
                house_id="HID_1051",
                bedroom_amount=2,
                hall_amount=1,
                bathroom_amount=1,
                resblock_id="RES_JJ_1",
                resblock_name="翡翠城",
                biz_circle="牛市口",
                fitment_status="003",
                fitment_status_desc="精装",
                hqi_score="91.5",
            ),
            RentalListing(
                listing_id="TG9900112233",
                community="翡翠城",
                layout="1室1厅1卫",
                area_sqm=48.0,
                monthly_rent_yuan=self.rental_price_by_id["TG9900112233"],
                orientation="南",
                visible_scope="all",
                del_type=5,
                rent_mode_label="整租",
                title_image_url="/110000-inspection/tg1.jpg",
                floor_plan_image_url="/hdic-frame/tg1_plan.jpg",
                floor_desc="低楼层",
                total_floors=18,
                bedroom_amount=1,
                hall_amount=1,
                bathroom_amount=1,
                resblock_id="RES_JJ_1",
                resblock_name="翡翠城",
                biz_circle="牛市口",
                fitment_status_desc="精装",
            ),
            RentalListing(
                listing_id="105100999888",
                community="翡翠城地下车位A区",
                layout="车位",
                area_sqm=15.0,
                monthly_rent_yuan=450.0,
                orientation="南",
                visible_scope="all",
                del_type=2,
                resblock_id="RES_JJ_1",
                resblock_name="翡翠城",
                biz_circle="牛市口",
            ),
            RentalListing(
                listing_id="105100333444",
                community="桐梓林壹号",
                layout="3室2厅2卫",
                area_sqm=115.0,
                monthly_rent_yuan=self.rental_price_by_id["105100333444"],
                orientation="南北",
                visible_scope="all",
                del_type=2,
                rent_mode_label="整租",
                title_image_url="https://evil.example.com/bad_photo.jpg",
                floor_plan_image_url="https://img.ljcdn.com/hdic-frame/r3_fake.jpg",
                floor_desc="高楼层",
                total_floors=30,
                bedroom_amount=3,
                hall_amount=2,
                bathroom_amount=2,
                resblock_id="RES_WH_1",
                resblock_name="桐梓林壹号",
                biz_circle="桐梓林",
                fitment_status_desc="精装",
            ),
        ]
        filtered = all_rows
        if filters.resblock_ids:
            allowed = set(filters.resblock_ids)
            filtered = [r for r in filtered if r.resblock_id in allowed]
        for k, v in filters.condition_filters:
            if k == "districtId":
                if v == "510104":
                    filtered = [r for r in filtered if r.resblock_id in ("RES_JJ_1", "RES_JJ_2")]
                elif v == "510107":
                    filtered = [r for r in filtered if r.resblock_id == "RES_WH_1"]
        return RentalListingPage(
            items=tuple(filtered),
            page=filters.page,
            page_size=filters.page_size,
            total=len(filtered),
            has_more=False,
            request_id="r-default",
        )

    def get_rental_listing_detail(self, listing_id: str) -> RentalListing:
        self.calls.append(("get_rental_listing_detail", listing_id))
        if self.detail_delay_sec > 0:
            time.sleep(self.detail_delay_sec)
        price = self.rental_price_by_id.get(listing_id, 3200.0)
        return RentalListing(
            listing_id=listing_id,
            community="翡翠城",
            layout="2室1厅1卫",
            area_sqm=78.5,
            monthly_rent_yuan=price,
            orientation="南",
            visible_scope="all",
            del_type=2,
            rent_mode_label="整租",
            title_image_url="https://img.ljcdn.com/110000-inspection/r1.jpg",
            floor_plan_image_url="https://img.ljcdn.com/hdic-frame/r1_plan.jpg",
            maintain_org="锦江门店 13912345678",
            floor_desc="中楼层",
            total_floors=24,
            house_grade="A级",
            follow_total=5,
            external_url_ke="https://ke.com/105100111222",
            house_id="HID_1051",
            bedroom_amount=2,
            hall_amount=1,
            bathroom_amount=1,
            resblock_id="RES_JJ_1",
            resblock_name="翡翠城",
            biz_circle="牛市口",
            fitment_status_desc="精装",
            hqi_score="88.0",
        )

    def get_rental_listing_prospect(self, listing_id: str) -> ListingProspect:
        self.calls.append(("get_rental_listing_prospect", listing_id))
        return ListingProspect(
            listing_id=listing_id,
            photos=(
                ProspectPhoto(
                    url="https://img.ljcdn.com/110000-inspection/living.jpg",
                    room_name="客厅 13800138000",
                    image_type="REAL",
                    upload_user="经纪人张三 13800138000",
                    created_at=None,
                ),
            ),
            floor_plan_url="https://img.ljcdn.com/hdic-frame/r1_plan.jpg",
            can_edit=False,
            has_survey_photo=True,
        )

    def get_rental_listing_house_info(self, listing_id: str, *, include_follows: bool = True) -> ListingDetailInfo:
        self.calls.append(("get_rental_listing_house_info", listing_id, include_follows))
        return ListingDetailInfo(
            listing_id=listing_id,
            labels=("外网已呈现", "精装", "近地铁"),
            property_info=ListingPropertyInfo(
                listing_id=listing_id,
                community="翡翠城",
                district="锦江区",
                biz_circle="牛市口",
                tenement_fee="2.8元/㎡",
                building_type="板楼",
                building_year=2018,
                elevator="有",
                ti_hu_ratio="2梯4户",
                water_type="民水",
                electric_type="民电",
                gas="有",
                parking_ratio="1:1.2",
                green_rate=35.0,
            ),
            hqi=None,
            maintain=None,
            follows=(),
        )

    def get_rental_listing_redirect_url(self, listing_id: str) -> str | None:
        self.calls.append(("get_rental_listing_redirect_url", listing_id))
        return f"CELL_{listing_id}"

    def get_trusteeship_detail(self, cell_code: str) -> TrusteeshipDetail:
        self.calls.append(("get_trusteeship_detail", cell_code))
        if self.detail_delay_sec > 0:
            time.sleep(self.detail_delay_sec)
        raw_id = cell_code.removeprefix("CELL_")
        price = int(self.rental_price_by_id.get(raw_id, 2400.0))
        return TrusteeshipDetail(
            cell_code=cell_code,
            house_del_code=raw_id,
            resblock_name="翡翠城",
            house_name="翡翠城 1栋 13912345678",
            house_type_desc="1-1-1-1",
            area_text="48㎡",
            area_number=48.0,
            guide_price_yuan=price,
            orientation="南",
            floor_type="低楼层",
            signal_floor="3/18",
            total_floor=18,
            can_live_time="随时入住",
            viewing_house_time="随时看房",
            rent_period_desc="一年起租",
            rent_period_desc_v2=None,
            tg_end_date=None,
            delay_days=None,
            tags=("整租", "精装"),
            manager=TrusteeshipManagerInfo("王管家", "房管", "牛市口门店", "13912345678"),
            key_desc="智能门锁",
            has_smart_key=True,
            out_show_desc="外网已呈现",
            prospects=(
                TrusteeshipProspectPhoto("01间-客厅", "https://img.ljcdn.com/lease/tg_living.jpg", True, None),
            ),
            house_type_images=("https://img.ljcdn.com/hdic-frame/tg1_plan.jpg",),
            vr_url=None,
            vr_picture_url=None,
            hqi_score="85.0",
            deal_details=(),
            deal_avg_price=2450.0,
            deal_total_count=3,
            fee_groups=(),
            del_status=1,
            district_name="锦江",
        )

    def search_sale_listings(self, filters: SaleListingFilters) -> SaleListingPage:
        self.calls.append(("search_sale_listings", filters))
        if self.sale_pages is not None:
            items = tuple(self.sale_pages.get(filters.page, []))
            has_more = (filters.page + 1) in self.sale_pages
            total = sum(len(v) for v in self.sale_pages.values())
            return SaleListingPage(items=items, page=filters.page, page_size=20, total=total, has_more=has_more, request_id="s-page")

        all_rows = [
            SaleListing(
                listing_id="106100333444",
                community="翡翠城",
                biz_circle="牛市口",
                layout="3-2-1-2",
                area_sqm=96.0,
                total_price_yuan=self.sale_price_by_id["106100333444"],
                total_price_text="210万",
                unit_price_yuan_per_sqm=round(self.sale_price_by_id["106100333444"] / 96.0, 2),
                floor_desc="高/26",
                floor_type="高楼层",
                orientation="南北",
                tags=("满五唯一",),
                visit_count_15d=4,
                follow_up=True,
                create_time=None,
                maintainer_name="张维护 13900001111",
                maintainer_tag="A级",
                maintain_percentage=90,
                quality_score=88.5,
                holder_level="A",
                del_type=1,
                community_id="RES_JJ_1",
                payment_mode="商品房",
                stat_function="普通住宅",
                subway_line="2号线",
                subway_station="牛市口",
                vr_status=1,
                surface_image_url="https://img.ljcdn.com/sale/s1.jpg",
                floor_plan_image_url="https://img.ljcdn.com/hdic-frame/s1_plan.jpg",
            ),
            SaleListing(
                listing_id="106100888999",
                community="翡翠城",
                biz_circle="牛市口",
                layout="1-0-0-0",
                area_sqm=14.0,
                total_price_yuan=150000.0,
                total_price_text="15万",
                unit_price_yuan_per_sqm=10714.0,
                floor_desc="地下",
                floor_type="地下室",
                orientation="南",
                tags=(),
                visit_count_15d=0,
                follow_up=False,
                create_time=None,
                maintainer_name=None,
                maintainer_tag=None,
                maintain_percentage=None,
                quality_score=None,
                holder_level=None,
                del_type=1,
                community_id="RES_JJ_1",
                payment_mode=None,
                stat_function="107500000001",
                subway_line=None,
                subway_station=None,
                vr_status=None,
                surface_image_url=None,
                floor_plan_image_url=None,
            ),
        ]
        filtered = all_rows
        if filters.community_ids:
            allowed = set(filters.community_ids)
            filtered = [r for r in filtered if r.community_id in allowed]
        if filters.district_id == "510107":
            filtered = []
        return SaleListingPage(items=tuple(filtered), page=filters.page, total=len(filtered), has_more=False, request_id="s-default")

    def get_sale_listing_detail_head(self, listing_id: str) -> SaleListingDetail:
        self.calls.append(("get_sale_listing_detail_head", listing_id))
        if self.detail_delay_sec > 0:
            time.sleep(self.detail_delay_sec)
        price_yuan = self.sale_price_by_id.get(listing_id, 2100000.0)
        return SaleListingDetail(
            listing_id=listing_id,
            display_name="翡翠城",
            display_price=f"{price_yuan / 10000.0:.0f}",
            latest_price_yuan=price_yuan,
            unit_price_text=f"{price_yuan / 96.0:.0f}",
            area_sqm=96.0,
            bedroom_amount=3,
            parlor_amount=2,
            toilet_amount=2,
            cookroom_amount=1,
            display_floor="高/26",
            orientation="南北",
            del_grade="A级",
            broker_grade="A级:88分",
            holder_name="张维护 13900001111",
            holder_org="锦江门店",
            last_days="12",
            ctime="2026-12-01",
            house_origin="门店录入",
            house_id="HID_SALE_1",
            acn_house_id="ACN_1",
            resblock_id="RES_JJ_1",
            res_block_info="翡翠城(锦江-牛市口)",
            vr_status=1,
            owner_reserve_price="205万",
            inventory_score="92.0",
            del_status=1,
            is_credential_completed=True,
            district_name="锦江",
            biz_circle="牛市口",
            build_year=2018,
            build_type="板楼",
            build_struct="钢混",
            deal_prop="商品房",
            house_usage="普通住宅",
            tenement_fee="2.8元/㎡",
            heat_fee=None,
            gas_fee=None,
            water_type="民水",
            electric_type="民电",
            heat_type=None,
            has_gas="有",
            has_hot_water=None,
            has_mid_water=None,
            mid_water_fee=None,
            hot_water_fee=None,
            car_ratio="1:1.2",
            car_onground=100,
            car_underground=500,
            park_fee=None,
            has_lift="有",
            lift_house_ratio="2梯4户",
            school_info="盐道街小学",
            prop_years="70年",
            building_disgust=None,
            external_url_lianjia="https://lianjia.com/cd/ershoufang/106100333444.html",
            external_url_beike="https://ke.com/106100333444",
            vr_url=None,
            net_work_status=1,
        )

    def get_sale_listing_maintain_info(self, listing_id: str) -> SaleMaintainInfo:
        self.calls.append(("get_sale_listing_maintain_info", listing_id))
        return SaleMaintainInfo(
            listing_id=listing_id,
            modules=(
                SaleMaintainModule(
                    name="价格信息",
                    fields=(
                        SaleMaintainField("owner_lowest", "业主预期价", "205万", True, None),
                        SaleMaintainField("owner_phone", "联系电话", "13912345678", True, None),
                        SaleMaintainField("decor", "装修情况", "精装", False, None),
                    ),
                ),
            ),
            important_fields=(),
            complete_rate="9/9",
            last_update_time=None,
            remark="聚焦盘 点点通 13912345678",
        )

    def get_sale_listing_owner_recommend(self, listing_id: str) -> SaleOwnerRecommend:
        self.calls.append(("get_sale_listing_owner_recommend", listing_id))
        return SaleOwnerRecommend(
            content="业主诚心出售 13912345678",
            picture_urls=("https://img.ljcdn.com/sale/owner_1.jpg",),
        )

    def rental_map_suggest(self, filters: RentalMapSuggestionFilters) -> tuple[RentalMapSuggestion, ...]:
        self.calls.append(("rental_map_suggest", filters))
        return (
            RentalMapSuggestion("resblock", "小区", "RES_JJ_1", "翡翠城", "7套", 30.6440, 104.1135),
        )

    def sale_map_suggest(self, query: str, city_id: str) -> tuple[SaleMapSuggestion, ...]:
        self.calls.append(("sale_map_suggest", query, city_id))
        return (
            SaleMapSuggestion("RES_JJ_1", "翡翠城", "翡翠", "牛市口", "锦江", "community", 3, 30.6440, 104.1135, 22500.0),
        )


def _write_publication_manifest(path: Path) -> Path:
    media = {"cover": True, "floor_plan": True, "gallery": True}
    rental = (
        "105100111222", "TG9900112233", "105100999888", "105100333444",
        "UNARCHIVED_001", "TG_COLD_555", "P1_NO_VIS", "P2_NO_VIS",
        "PLAIN_OLD_LIVE_01", "PLAIN_OLD_OFFLINE_02", "PLAIN_NEW_003",
    )
    sale = ("106100333444", "106100888999", "106100555666")
    path.write_text(json.dumps({
        "version": 1,
        "default_decision": "deny",
        "listings": {
            biz: {item: {"decision": "approved", "images": media} for item in ids}
            for biz, ids in (("rental", rental), ("sale", sale))
        },
    }), encoding="utf-8")
    return path


def _build_fixture(
    tmp_path: Path,
    *,
    now_holder: list[datetime],
    crm_state: ConnectionState = ConnectionState.READY,
    map_rpm: int = 30,
    detail_rpm: int = 15,
    vision_rows: list[dict[str, Any]] | None = None,
    photo_rows: list[dict[str, Any]] | None = None,
    internal_token: str = "",
):
    tmp_path.mkdir(parents=True, exist_ok=True)
    geo_db = tmp_path / "geo_master.sqlite3"
    icm_db = tmp_path / "internal_code_map.sqlite3"
    rental_db = tmp_path / "rental_archive.sqlite3"
    sale_db = tmp_path / "sale_archive.sqlite3"
    vision_db = tmp_path / "archive_vision.sqlite3"

    _seed_geo_master(geo_db)
    if vision_rows is not None or photo_rows is not None:
        _seed_vision_db(vision_db, vision_rows or [], photo_rows)

    settings = Settings(
        rental_archive_db_path=str(rental_db),
        sale_archive_db_path=str(sale_db),
        client_map_geo_master_db_path=str(geo_db),
        client_map_internal_code_map_db_path=str(icm_db),
        client_map_publication_file=str(_write_publication_manifest(tmp_path / "publication.json")),
        live_map_enabled=True,
        live_map_internal_token=internal_token,
        live_map_window_start="09:00",
        live_map_window_end="21:00",
        live_map_upstream_map_rpm=map_rpm,
        live_map_upstream_detail_rpm=detail_rpm,
        live_map_district_cache_seconds=180,
        live_map_bizcircle_cache_seconds=120,
        live_map_community_cache_seconds=60,
        live_map_listings_cache_seconds=60,
    )
    crm = _SyntheticCrmClient()
    session_provider = _SessionProviderStub(crm_state)
    service = ConnectorService(settings, session_provider, crm)
    rental_store = RentalArchiveStore(str(rental_db))
    sale_store = SaleArchiveStore(str(sale_db))
    bridge = LiveMapBridge(
        settings=settings,
        service=service,
        rental_store=rental_store,
        sale_store=sale_store,
        now=lambda: now_holder[0],
        vision_db_path=str(vision_db),
    )
    return {
        "settings": settings,
        "crm": crm,
        "session_provider": session_provider,
        "service": service,
        "rental_store": rental_store,
        "sale_store": sale_store,
        "bridge": bridge,
        "geo_db": geo_db,
        "icm_db": icm_db,
        "rental_db": rental_db,
        "sale_db": sale_db,
        "vision_db": vision_db,
    }


def _sh_dt(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 12, 7, hour, minute, second, tzinfo=SHANGHAI)


def _assert_zero_leaks(payload: Any, *, raw_ids: set[str]) -> None:
    lmb.scan_sensitive_leaks(payload, raw_ids=raw_ids)
    text = json.dumps(payload, ensure_ascii=False)
    for forbidden in ("外网呈现", "外网已呈现", "点点通", "聚焦盘", "13912345678", "13800138000", "13900001111", "signal_floor", "follows", "hqi"):
        assert forbidden not in text, f"Sensitive term {forbidden!r} leaked in payload"
    for rid in raw_ids:
        assert rid not in text, f"Raw listing id {rid!r} leaked in payload"


# ---------------------------------------------------------------------------
# 1. Strict 09:00-21:00 Asia/Shanghai Window Boundaries & Zero Archive Fallback
# ---------------------------------------------------------------------------


def test_window_boundaries_and_zero_archive_fallback(tmp_path: Path):
    now_holder = [_sh_dt(8, 59, 59)]
    fx = _build_fixture(tmp_path, now_holder=now_holder)
    bridge: LiveMapBridge = fx["bridge"]
    crm: _SyntheticCrmClient = fx["crm"]
    rental_store: RentalArchiveStore = fx["rental_store"]
    sale_store: SaleArchiveStore = fx["sale_store"]

    # Seed lots of archived rows in both stores to ensure they are NEVER returned as fallback
    for i in range(10):
        rental_store.upsert_list_row(
            ArchiveListingRow(
                listing_id=f"ARCH_R_{i}",
                district_id="510104",
                price_band="2000:3000",
                del_type=2,
                community="翡翠城",
                payload={"list": {"monthly_rent_yuan": 2500.0}},
                content_hash=f"h{i}",
            ),
            run_id=1,
            now=_sh_dt(8, 0, 0),
        )
        sale_store.upsert_list_row(
            SaleArchiveListingRow(
                listing_id=f"ARCH_S_{i}",
                district_id="510104",
                price_band="200,300",
                del_type=1,
                community="翡翠城",
                payload={"list": {"total_price_yuan": 2000000.0}},
                content_hash=f"hs{i}",
            ),
            run_id=1,
            now=_sh_dt(8, 0, 0),
        )

    unarchived_code = bridge._code_map.get_or_create("rental", "UNARCHIVED_001", now=_sh_dt(8, 59, 0))

    # Exact closed boundary tests: 08:59:59 and 21:00:00 (explicit window)
    for closed_dt in (_sh_dt(8, 59, 59), _sh_dt(21, 0, 0)):
        assert is_within_live_window(closed_dt, "09:00", "21:00") is False
        now_holder[0] = closed_dt
        with pytest.raises(LiveMapWindowClosedError) as exc_b:
            bridge.query_bubbles(biz_type="rental", zoom=12)
        assert exc_b.value.status_code == 503 and exc_b.value.code == "OUTSIDE_CRM_WINDOW"

        with pytest.raises(LiveMapWindowClosedError) as exc_l:
            bridge.query_listings(biz_type="sale")
        assert exc_l.value.status_code == 503 and exc_l.value.code == "OUTSIDE_CRM_WINDOW"

        with pytest.raises(LiveMapWindowClosedError) as exc_d:
            bridge.get_listing_detail(unarchived_code)
        assert exc_d.value.status_code == 503 and exc_d.value.code == "OUTSIDE_CRM_WINDOW"

        with pytest.raises(LiveMapWindowClosedError) as exc_s:
            bridge.suggest_live(query="翡翠")
        assert exc_s.value.status_code == 503 and exc_s.value.code == "OUTSIDE_CRM_WINDOW"

    assert crm.count() == 0, "Window-closed calls must make 0 CRM upstream requests"

    # Exact open boundaries: 09:00:00 and 20:59:59 (explicit window)
    now_holder[0] = _sh_dt(9, 0, 0)
    assert is_within_live_window(now_holder[0], "09:00", "21:00") is True
    b_open = bridge.query_bubbles(biz_type="rental", zoom=12)
    assert b_open["source"] == "live_crm" and len(b_open["bubbles"]) == 2
    assert crm.count("search_rental_listings") == 1

    now_holder[0] = _sh_dt(20, 59, 59)
    assert is_within_live_window(now_holder[0], "09:00", "21:00") is True
    l_open = bridge.query_listings(biz_type="sale")
    assert l_open["source"] == "live_crm" and l_open["total"] == 1
    assert crm.count("search_sale_listings") == 1

    # Also verify HTTP 503 mapping on /api/v1/internal/live-map/* and AUTH_REQUIRED zero-fallback
    app = create_app(fx["settings"])
    app.state.crm_live_map_bridge = bridge
    with TestClient(app) as client:
        now_holder[0] = _sh_dt(21, 0, 0)
        for path, body in (
            ("/api/v1/internal/live-map/bubbles", {"biz_type": "rental", "zoom": 12}),
            ("/api/v1/internal/live-map/listings", {"biz_type": "rental"}),
            ("/api/v1/internal/live-map/detail", {"public_code": unarchived_code}),
        ):
            r = client.post(path, json=body)
            assert r.status_code == 503
            assert r.json()["detail"]["code"] == "OUTSIDE_CRM_WINDOW"

        # Inside window but CRM session expired -> HTTP 503 CRM_AUTH_REQUIRED, NO archive fallback!
        now_holder[0] = _sh_dt(14, 0, 0)
        fx["session_provider"].state = ConnectionState.AUTH_REQUIRED
        r_auth_b = client.post("/api/v1/internal/live-map/bubbles", json={"biz_type": "sale", "zoom": 12})
        assert r_auth_b.status_code == 503
        assert r_auth_b.json()["detail"]["code"] == "CRM_AUTH_REQUIRED"
        r_auth_l = client.post("/api/v1/internal/live-map/listings", json={"biz_type": "rental", "filters": {"price_max": 99999}})
        assert r_auth_l.status_code == 503
        assert r_auth_l.json()["detail"]["code"] == "CRM_AUTH_REQUIRED"


# ---------------------------------------------------------------------------
# 2. Read-Through & Lazy Archiving (Plain del_type=2, Trusteeship del_type=5, Sale del_type=1)
# ---------------------------------------------------------------------------


def test_read_through_lazy_archive_and_price_refresh(tmp_path: Path):
    now_holder = [_sh_dt(14, 0, 0)]
    fx = _build_fixture(tmp_path, now_holder=now_holder)
    bridge: LiveMapBridge = fx["bridge"]
    crm: _SyntheticCrmClient = fx["crm"]
    rental_store: RentalArchiveStore = fx["rental_store"]
    sale_store: SaleArchiveStore = fx["sale_store"]

    # Pre-seed an existing background-crawled row (del_type=2, pending detail) with last_seen_run_id=77, price_band='3000:4000'
    run_id = rental_store.start_run(district_id="510104", price_band="3000:4000", started_at=_sh_dt(10, 0, 0))
    rental_store.upsert_list_row(
        ArchiveListingRow(
            listing_id="105100111222",
            district_id="510104",
            price_band="3000:4000",
            del_type=2,
            community="翡翠城",
            payload={"list": {"monthly_rent_yuan": 3200.0}},
            content_hash="old_plain_hash",
        ),
        run_id=run_id,
        now=_sh_dt(10, 5, 0),
    )

    # Fetch live rental & sale lists so public codes exist for plain (2), trusteeship (5), and sale (1)
    r_list = bridge.query_listings(biz_type="rental", district_id="510104")
    plain_item = next(x for x in r_list["items"] if x["del_type"] == 2)
    trust_item = next(x for x in r_list["items"] if x["del_type"] == 5)
    s_list = bridge.query_listings(biz_type="sale", district_id="510104")
    sale_item = s_list["items"][0]

    # Pre-seed trusteeship & sale? Leave them brand new so we verify NULL last_seen_run_id/price_band on new rows!
    assert rental_store.get_listing("TG9900112233") is None
    assert sale_store.get_listing("106100333444") is None

    # First click on all three: read-through CRM -> archive DB
    d_plain_1 = bridge.get_listing_detail(plain_item["public_code"])
    d_trust_1 = bridge.get_listing_detail(trust_item["public_code"])
    d_sale_1 = bridge.get_listing_detail(sale_item["public_code"])

    assert d_plain_1 is not None and d_plain_1["detail_source"] == "live_archived"
    assert d_trust_1 is not None and d_trust_1["detail_source"] == "live_archived"
    assert d_trust_1["is_trusteeship"] is True and d_trust_1["price_num"] == 2400.0
    assert d_sale_1 is not None and d_sale_1["detail_source"] == "live_archived"
    assert d_sale_1["price_num"] == 210.0

    _assert_zero_leaks(d_plain_1, raw_ids={"105100111222", "HID_1051"})
    _assert_zero_leaks(d_trust_1, raw_ids={"TG9900112233", "CELL_TG9900112233"})
    _assert_zero_leaks(d_sale_1, raw_ids={"106100333444", "HID_SALE_1", "ACN_1"})

    calls_after_first = crm.detail_call_count()
    assert calls_after_first == 4  # plain_detail(1) + tg_redirect(1) + tg_detail(1) + sale_head(1)

    # Verify DB state: existing row keeps last_seen_run_id & price_band; new rows have NULL
    with sqlite3.connect(fx["rental_db"]) as conn:
        conn.row_factory = sqlite3.Row
        row_plain = conn.execute("SELECT * FROM listing_current WHERE listing_id='105100111222'").fetchone()
        assert row_plain["detail_status"] == DETAIL_STATUS_COMPLETE
        assert row_plain["last_seen_run_id"] == run_id
        assert row_plain["price_band"] == "3000:4000"

        row_tg = conn.execute("SELECT * FROM listing_current WHERE listing_id='TG9900112233'").fetchone()
        assert row_tg["detail_status"] == DETAIL_STATUS_COMPLETE
        assert row_tg["last_seen_run_id"] is None
        assert row_tg["price_band"] is None

        log_rows = conn.execute("SELECT kind, listing_id, status FROM crawl_log WHERE kind='on_demand_detail'").fetchall()
        assert {(r["listing_id"], r["status"]) for r in log_rows} == {
            ("105100111222", "ok"),
            ("TG9900112233", "ok"),
        }

    with sqlite3.connect(fx["sale_db"]) as conn:
        conn.row_factory = sqlite3.Row
        row_sale = conn.execute("SELECT * FROM listing_current WHERE listing_id='106100333444'").fetchone()
        assert row_sale["detail_status"] == DETAIL_STATUS_COMPLETE
        assert row_sale["last_seen_run_id"] is None
        assert row_sale["price_band"] is None
        sale_logs = conn.execute("SELECT kind, listing_id, status FROM crawl_log WHERE kind='on_demand_detail'").fetchall()
        assert len(sale_logs) == 1 and sale_logs[0]["listing_id"] == "106100333444"

    # Check daily_counters
    r_cnt = rental_store.daily_counters("2026-12-07")
    s_cnt = sale_store.daily_counters("2026-12-07")
    assert r_cnt.detail_count == 2 and r_cnt.request_count == 5  # 3 plain + 2 trusteeship
    assert s_cnt.detail_count == 1 and s_cnt.request_count == 4

    # Second click OUTSIDE window (22:30 CST) -> direct archive_hit, 0 CRM calls!
    now_holder[0] = _sh_dt(22, 30, 0)
    calls_before_night = crm.count()
    d_plain_night = bridge.get_listing_detail(plain_item["public_code"])
    d_trust_night = bridge.get_listing_detail(trust_item["public_code"])
    d_sale_night = bridge.get_listing_detail(sale_item["public_code"])
    assert d_plain_night["detail_source"] == "archive_hit"
    assert d_trust_night["detail_source"] == "archive_hit"
    assert d_sale_night["detail_source"] == "archive_hit"
    assert crm.count() == calls_before_night

    # Also test cold trusteeship (del_type=5) without prior live_row_cache entry
    cold_tg_code = bridge._code_map.get_or_create("rental", "TG_COLD_555", now=_sh_dt(14, 5, 0))
    rental_store.upsert_on_demand_row(
        ArchiveListingRow(
            listing_id="TG_COLD_555",
            district_id="",
            price_band=None,
            del_type=5,
            community="翡翠城",
            payload={},
            content_hash="cold_tg",
        ),
        now=_sh_dt(14, 5, 0),
    )
    now_holder[0] = _sh_dt(14, 6, 0)
    d_cold_tg = bridge.get_listing_detail(cold_tg_code)
    assert d_cold_tg is not None and d_cold_tg["detail_source"] == "live_archived"
    assert d_cold_tg["district_id"] == "510104"

    # Stale archive (TTL expired) outside window -> returns archive_stale_outside_window with 0 CRM calls
    now_holder[0] = _sh_dt(22, 30, 0) + timedelta(days=20)
    calls_before_stale = crm.count()
    d_plain_stale = bridge.get_listing_detail(plain_item["public_code"])
    assert d_plain_stale is not None
    assert d_plain_stale["detail_source"] == "archive_stale_outside_window"
    assert crm.count() == calls_before_stale

    # Price change detected on live list -> refreshes archive in-window
    now_holder[0] = _sh_dt(15, 0, 0)
    crm.rental_price_by_id["105100111222"] = 3550.0
    bridge._listings_cache = lmb._TTLCache(mono=bridge._mono)  # bypass short list cache
    bridge.query_listings(biz_type="rental", district_id="510104")
    d_plain_refreshed = bridge.get_listing_detail(plain_item["public_code"])
    assert d_plain_refreshed["detail_source"] == "live_archived"
    assert d_plain_refreshed["price_num"] == 3550.0
    with sqlite3.connect(fx["rental_db"]) as conn:
        conn.row_factory = sqlite3.Row
        row_plain_after = conn.execute("SELECT last_seen_run_id, price_band FROM listing_current WHERE listing_id='105100111222'").fetchone()
        assert row_plain_after["last_seen_run_id"] == run_id
        assert row_plain_after["price_band"] == "3000:4000"


# ---------------------------------------------------------------------------
# 3. 5-Thread Singleflight Concurrency Test
# ---------------------------------------------------------------------------


def test_singleflight_five_concurrent_detail_clicks_make_one_upstream_call(tmp_path: Path):
    now_holder = [_sh_dt(14, 0, 0)]
    fx = _build_fixture(tmp_path, now_holder=now_holder)
    bridge: LiveMapBridge = fx["bridge"]
    crm: _SyntheticCrmClient = fx["crm"]

    r_list = bridge.query_listings(biz_type="rental", district_id="510104")
    plain_code = next(x for x in r_list["items"] if x["del_type"] == 2)["public_code"]
    crm.detail_delay_sec = 0.08
    calls_before = crm.detail_call_count()

    barrier = threading.Barrier(5)

    def _worker() -> dict[str, Any] | None:
        barrier.wait(timeout=5.0)
        return bridge.get_listing_detail(plain_code)

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda _: _worker(), range(5)))

    assert all(r is not None and r["public_code"] == plain_code for r in results)
    assert crm.detail_call_count() - calls_before == 1


# ---------------------------------------------------------------------------
# 4. Parking Exclusion, District+Subway Intersection, Vision Filtering, Fake Plan, Passive Coords
# ---------------------------------------------------------------------------


def test_parking_filtering_intersection_vision_and_passive_coords(tmp_path: Path):
    now_holder = [_sh_dt(14, 0, 0)]
    fx = _build_fixture(
        tmp_path,
        now_holder=now_holder,
        vision_rows=[
            {
                "biz": "rent",
                "listing_id": "105100111222",
                "has_balcony": 1,
                "balcony_count": 2,
                "is_photo_not_plan": 0,
            },
            {
                "biz": "rent",
                "listing_id": "105100333444",
                "has_balcony": 1,
                "is_photo_not_plan": 1,
            },
            {
                "biz": "rent",
                "listing_id": "TG9900112233",
                "is_parking": 1,
            },
            {
                "biz": "sale",
                "listing_id": "106100333444",
                "has_garden": 1,
                "garden_position": "南向院落",
                "is_photo_not_plan": 0,
            },
        ],
        photo_rows=[
            {
                "biz": "rent",
                "listing_id": "105100111222",
                "toilet_type": "sitting",
                "has_bright_bathroom": 1,
            },
        ],
    )
    bridge: LiveMapBridge = fx["bridge"]
    crm: _SyntheticCrmClient = fx["crm"]

    # Add a brand new community bubble not yet in geo_communities, plus check existing isn't overwritten
    crm.extra_community_bubbles = [
        RentalMapBubble("RES_NEW_9", "全新小区", "community", 30.6555, 104.1222, 4, "4套", "2900元/月"),
        RentalMapBubble("RES_JJ_1", "翡翠城", "community", 31.0, 105.0, 7, "7套", "3200元/月"),  # must NOT overwrite existing coords
    ]

    # Z16 community bubbles -> passively saves RES_NEW_9 without overwriting RES_JJ_1
    b_comm = bridge._query_candidate_bubbles(biz_type="rental", zoom=16)
    assert any(b["id"] == "RES_NEW_9" for b in b_comm["bubbles"])
    with sqlite3.connect(fx["geo_db"]) as conn:
        conn.row_factory = sqlite3.Row
        new_c = conn.execute("SELECT * FROM geo_communities WHERE resblock_id='RES_NEW_9'").fetchone()
        assert new_c is not None and abs(new_c["lat"] - 30.6555) < 1e-6 and abs(new_c["lng"] - 104.1222) < 1e-6
        old_c = conn.execute("SELECT * FROM geo_communities WHERE resblock_id='RES_JJ_1'").fetchone()
        assert abs(old_c["lat"] - 30.6440) < 1e-6 and abs(old_c["lng"] - 104.1135) < 1e-6

    # Default parking exclusion (both text-based 105100999888, vision is_parking TG9900112233, sale stat_function 106100888999)
    r_all = bridge.query_listings(biz_type="rental")
    r_names = {it["community_name"] for it in r_all["items"]}
    assert "翡翠城地下车位A区" not in r_names
    assert len(r_all["items"]) == 2  # 105100111222 and 105100333444

    # Fake floor plan hidden + unallowlisted cover domain dropped
    wh_item = next(it for it in r_all["items"] if it["community_name"] == "桐梓林壹号")
    assert wh_item["is_photo_not_plan"] is True
    assert wh_item["floor_plan_url"] is None
    assert wh_item["cover_thumb_url"] is None  # evil.example.com stripped
    assert "原户型图为实拍替代，已自动隐藏" in wh_item["vision_notices"]

    # Vision highlights & secondary filtering (has_balcony + toilet_type + has_bright_bathroom + exclude_fake_plan)
    r_vis = bridge.query_listings(
        biz_type="rental",
        filters={
            "has_balcony": True,
            "toilet_type": "sitting",
            "has_bright_bathroom": True,
            "exclude_fake_plan": True,
        },
    )
    assert len(r_vis["items"]) == 1
    assert r_vis["items"][0]["community_name"] == "翡翠城"
    assert "2个阳台" in r_vis["items"][0]["vision_highlights"]
    assert "明卫" in r_vis["items"][0]["vision_highlights"]

    # Sale parking exclusion + has_garden vision filter
    s_garden = bridge.query_listings(biz_type="sale", filters={"has_garden": True})
    assert len(s_garden["items"]) == 1
    assert s_garden["items"][0]["community_name"] == "翡翠城"
    assert any("带花园" in h for h in s_garden["items"][0]["vision_highlights"])

    # District + Subway AND intersection:
    # 510104 (锦江) + L2 (牛市口) -> intersects at RES_JJ_1
    b_inter_ok = bridge.query_bubbles(biz_type="rental", zoom=16, district_id="510104", subway_line_id="L2")
    assert [b["id"] for b in b_inter_ok["bubbles"]] == ["RES_JJ_1"]
    l_inter_ok = bridge.query_listings(biz_type="rental", district_id="510104", subway_line_id="L2")
    assert [it["community_name"] for it in l_inter_ok["items"]] == ["翡翠城"]

    # 510104 (锦江) + L1 (桐梓林, only in 武侯 510107) -> MUST return empty intersection, NOT union!
    b_inter_empty = bridge.query_bubbles(biz_type="rental", zoom=16, district_id="510104", subway_line_id="L1")
    assert b_inter_empty["bubbles"] == [] and b_inter_empty["total_count"] == 0
    l_inter_empty = bridge.query_listings(biz_type="rental", district_id="510104", subway_line_id="L1")
    assert l_inter_empty["items"] == [] and l_inter_empty["total"] == 0

    # Vision secondary pagination up to 3 pages
    crm.rental_pages = {
        1: [
            RentalListing("P1_NO_VIS", "翡翠城", "2室1厅1卫", 70.0, 2900.0, "南", "all", del_type=2, resblock_id="RES_JJ_1"),
        ],
        2: [
            RentalListing("P2_NO_VIS", "翡翠城", "2室1厅1卫", 70.0, 2900.0, "南", "all", del_type=2, resblock_id="RES_JJ_1"),
        ],
        3: [
            RentalListing("105100111222", "翡翠城", "2室1厅1卫", 78.5, 3200.0, "南", "all", del_type=2, resblock_id="RES_JJ_1"),
        ],
    }
    bridge._listings_cache = lmb._TTLCache(mono=bridge._mono)
    r_p3 = bridge.query_listings(biz_type="rental", filters={"has_balcony": True})
    assert len(r_p3["items"]) == 1 and r_p3["items"][0]["community_name"] == "翡翠城"


# ---------------------------------------------------------------------------
# 5. Rate Limiting (429), 6-Route Internal Auth (401/403/200), & Leak Gate
# ---------------------------------------------------------------------------


def test_global_rate_limits_429_and_internal_auth_all_6_routes(tmp_path: Path):
    now_holder = [_sh_dt(14, 0, 0)]
    # 5a. Global map & detail rate limiters -> HTTP 429 CRM_UPSTREAM_RATE_LIMITED
    fx_rl = _build_fixture(tmp_path / "rl", now_holder=now_holder, map_rpm=1, detail_rpm=1)
    bridge_rl: LiveMapBridge = fx_rl["bridge"]

    # Query listings first uses 1 map RPM (or bubbles first)
    code_r = bridge_rl._code_map.get_or_create("rental", "105100111222", now=now_holder[0])
    code_s = bridge_rl._code_map.get_or_create("sale", "106100333444", now=now_holder[0])

    # 1st bubbles call consumes the 1 map_rpm slot
    bridge_rl.query_bubbles(biz_type="rental", zoom=12)
    # 2nd uncached bubbles call (sale) hits 429
    with pytest.raises(LiveMapRateLimitedError) as exc_rl_map:
        bridge_rl.query_bubbles(biz_type="sale", zoom=12)
    assert exc_rl_map.value.status_code == 429 and exc_rl_map.value.code == "CRM_UPSTREAM_RATE_LIMITED"

    # 1st uncached detail consumes the 1 detail_rpm slot
    bridge_rl.get_listing_detail(code_r)
    # 2nd uncached detail hits 429
    with pytest.raises(LiveMapRateLimitedError) as exc_rl_det:
        bridge_rl.get_listing_detail(code_s)
    assert exc_rl_det.value.status_code == 429 and exc_rl_det.value.code == "CRM_UPSTREAM_RATE_LIMITED"

    # 5b. 6-route auth checks: Mode A (empty token -> X-Forwarded-For 403), Mode B (token -> 401/403/200)
    fx_a = _build_fixture(tmp_path / "auth_a", now_holder=now_holder, internal_token="")
    seed_code_a = fx_a["bridge"].query_listings(biz_type="rental")["items"][0]["public_code"]
    app_a = create_app(fx_a["settings"])
    app_a.state.crm_live_map_bridge = fx_a["bridge"]

    routes_a = [
        ("GET", "/api/v1/internal/live-map/health", None),
        ("POST", "/api/v1/internal/live-map/bubbles", {"biz_type": "rental", "zoom": 12}),
        ("POST", "/api/v1/internal/live-map/listings", {"biz_type": "rental"}),
        ("POST", "/api/v1/internal/live-map/detail", {"public_code": seed_code_a}),
        ("POST", "/api/v1/internal/live-map/listings-by-codes", {"public_codes": [seed_code_a]}),
        ("GET", "/api/v1/internal/live-map/suggest?q=翡翠", None),
    ]
    with TestClient(app_a) as client_a:
        for hdrs in ({"X-Forwarded-For": "203.0.113.5"}, {"X-Real-IP": "198.51.100.7"}, {"Forwarded": "for=192.0.2.1"}):
            for method, path, body in routes_a:
                r = client_a.request(method, path, json=body, headers=hdrs)
                assert r.status_code == 403, f"Expected 403 for {method} {path} with {hdrs}, got {r.status_code}"

    secret = "live-map-internal-secret-2026"
    fx_b = _build_fixture(tmp_path / "auth_b", now_holder=now_holder, internal_token=secret)
    seed_code_b = fx_b["bridge"].query_listings(biz_type="rental")["items"][0]["public_code"]
    app_b = create_app(fx_b["settings"])
    app_b.state.crm_live_map_bridge = fx_b["bridge"]

    routes_b = [
        ("GET", "/api/v1/internal/live-map/health", None),
        ("POST", "/api/v1/internal/live-map/bubbles", {"biz_type": "rental", "zoom": 12}),
        ("POST", "/api/v1/internal/live-map/listings", {"biz_type": "rental"}),
        ("POST", "/api/v1/internal/live-map/detail", {"public_code": seed_code_b}),
        ("POST", "/api/v1/internal/live-map/listings-by-codes", {"public_codes": [seed_code_b]}),
        ("GET", "/api/v1/internal/live-map/suggest?q=翡翠", None),
    ]
    with TestClient(app_b) as client_b:
        for method, path, body in routes_b:
            r_missing = client_b.request(method, path, json=body)
            assert r_missing.status_code == 401, f"Expected 401 missing token on {method} {path}"

            r_wrong = client_b.request(method, path, json=body, headers={"X-Internal-Token": "wrong-tok"})
            assert r_wrong.status_code == 403, f"Expected 403 wrong token on {method} {path}"

            r_ok = client_b.request(method, path, json=body, headers={"X-Internal-Token": secret})
            assert r_ok.status_code == 200, f"Expected 200 valid token on {method} {path}, got {r_ok.text}"
            assert r_ok.headers["cache-control"] == "no-store"
            _assert_zero_leaks(r_ok.json(), raw_ids={"105100111222", "TG9900112233", "106100333444"})


def test_public_code_unification_and_legacy_compat(tmp_path: Path):
    """Unified Base32 generation + dual-table/dual-alphabet compatibility on synthetic plain cards."""
    from app.application.client_map_admin import create_custom_collection, resolve_codes

    now_holder = [_sh_dt(14, 0, 0)]
    fx = _build_fixture(tmp_path, now_holder=now_holder)
    icm_db = fx["icm_db"]
    icm_db.parent.mkdir(parents=True, exist_ok=True)
    stamp = now_holder[0].astimezone(UTC).isoformat()

    # Seed pre-existing mappings across BOTH tables:
    # 1) Legacy Crockford live code containing '0' and '1' in `code_map`
    # 2) Legacy offline ETL code in `public_code_map`
    conn = sqlite3.connect(str(icm_db))
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS code_map (
                public_code TEXT PRIMARY KEY,
                biz_type TEXT NOT NULL,
                internal_listing_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (biz_type, internal_listing_id)
            );
            CREATE TABLE IF NOT EXISTS public_code_map (
                public_code TEXT PRIMARY KEY,
                biz_type TEXT NOT NULL,
                raw_listing_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE (biz_type, raw_listing_id)
            );
            """
        )
        conn.execute(
            "INSERT INTO code_map (public_code, biz_type, internal_listing_id, created_at) VALUES (?, ?, ?, ?)",
            ("CD-R-01ABCD23", "rental", "PLAIN_OLD_LIVE_01", stamp),
        )
        conn.execute(
            "INSERT INTO public_code_map (public_code, biz_type, raw_listing_id, created_at) VALUES (?, ?, ?, ?)",
            ("CD-R-AAAA2222", "rental", "PLAIN_OLD_OFFLINE_02", stamp),
        )
        conn.commit()
    finally:
        conn.close()

    crm: _SyntheticCrmClient = fx["crm"]
    crm.rental_pages = {
        1: [
            RentalListing(
                "PLAIN_OLD_LIVE_01",
                "翡翠城",
                "2室1厅1卫",
                70.0,
                2800.0,
                "南",
                "all",
                del_type=2,
                resblock_id="RES_JJ_1",
                biz_circle="牛市口",
            ),
            RentalListing(
                "PLAIN_OLD_OFFLINE_02",
                "翡翠城",
                "2室1厅1卫",
                72.0,
                3000.0,
                "南",
                "all",
                del_type=2,
                resblock_id="RES_JJ_1",
                biz_circle="牛市口",
            ),
            RentalListing(
                "PLAIN_NEW_003",
                "翡翠城",
                "2室1厅1卫",
                75.0,
                3200.0,
                "南",
                "all",
                del_type=2,
                resblock_id="RES_JJ_1",
                biz_circle="牛市口",
            ),
        ]
    }
    bridge: LiveMapBridge = fx["bridge"]
    bridge._listings_cache = lmb._TTLCache(mono=bridge._mono)

    res = bridge.query_listings(biz_type="rental")
    assert len(res["items"]) == 3
    by_comm_price = {it["price_num"]: it["public_code"] for it in res["items"]}

    # Existing legacy live (with 0/1) & legacy offline codes are preserved untouched
    assert by_comm_price[2800.0] == "CD-R-01ABCD23"
    assert by_comm_price[3000.0] == "CD-R-AAAA2222"
    new_code = by_comm_price[3200.0]
    assert lmb.PUBLIC_CODE_RE.match(new_code)
    assert not any(c in new_code for c in "01IO"), f"Newly minted code must use canonical alphabet: {new_code}"

    # Neither code table was rebuilt or duplicated
    assert bridge._code_map.get_or_create("rental", "PLAIN_OLD_LIVE_01", now=now_holder[0]) == "CD-R-01ABCD23"
    assert bridge._code_map.get_or_create("rental", "PLAIN_OLD_OFFLINE_02", now=now_holder[0]) == "CD-R-AAAA2222"

    # Detail and listings-by-codes resolve all 3 (including lowercase input & invalid rejection)
    assert bridge.get_listing_detail("CD-R-01ABCD23")["public_code"] == "CD-R-01ABCD23"
    assert bridge.get_listing_detail("cd-r-01abcd23")["public_code"] == "CD-R-01ABCD23"
    assert bridge.get_listing_detail("CD-R-AAAA2222")["public_code"] == "CD-R-AAAA2222"
    assert bridge.get_listing_detail(new_code)["public_code"] == new_code
    assert bridge.get_listing_detail("CD-R-I0000000") is None

    by_codes = bridge.get_listings_by_codes(["CD-R-01ABCD23", "CD-R-AAAA2222", new_code, "INVALID"])
    assert set(by_codes.keys()) == {"CD-R-01ABCD23", "CD-R-AAAA2222", new_code}

    # Admin resolution & collection creation work seamlessly across both tables & alphabets
    share_db = tmp_path / "share_collections.sqlite3"
    idx_db = tmp_path / "public_map_index.sqlite3"
    created = create_custom_collection(
        str(fx["geo_db"]),
        str(idx_db),
        title="双字母表兼容主推",
        subtitle=None,
        default_biz="rental",
        config={},
        pinned_inputs=["CD-R-01ABCD23", "CD-R-AAAA2222", new_code],
        internal_code_map_path=str(icm_db),
        share_db_path=str(share_db),
    )
    assert created["pinned_codes"] == ["CD-R-01ABCD23", "CD-R-AAAA2222", new_code]

    resolved_admin = resolve_codes(
        str(fx["geo_db"]),
        str(idx_db),
        text=f"旧实时 CD-R-01ABCD23 离线 CD-R-AAAA2222 新码 {new_code}",
        internal_code_map_path=str(icm_db),
        share_db_path=str(share_db),
        rental_db_path=str(fx["rental_db"]),
        sale_db_path=str(fx["sale_db"]),
    )
    raw_by_code = {it["public_code"]: it["raw_listing_id"] for it in resolved_admin["items"]}
    assert raw_by_code == {
        "CD-R-01ABCD23": "PLAIN_OLD_LIVE_01",
        "CD-R-AAAA2222": "PLAIN_OLD_OFFLINE_02",
        new_code: "PLAIN_NEW_003",
    }


@pytest.mark.parametrize("biz", ("rental", "sale"))
def test_read_through_persistence_rolls_back_and_preserves_archive_status(tmp_path, biz):
    now = _sh_dt(14, 0)
    f = _build_fixture(tmp_path, now_holder=[now])
    store = f[f"{biz}_store"]
    path = f[f"{biz}_db"]
    row_type = ArchiveListingRow if biz == "rental" else SaleArchiveListingRow
    row = row_type(
        listing_id="transaction-fixture", district_id="510104", price_band="test",
        del_type=2, community="测试小区", payload={"list": {"price": 1000}},
        content_hash="initial",
    )
    store.upsert_list_row(row, now=now, run_id=1)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE listing_current SET is_active = 0 WHERE listing_id = ?", (row.listing_id,))
        conn.execute(
            "CREATE TRIGGER reject_crawl_log BEFORE INSERT ON crawl_log "
            "BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END"
        )

    kwargs = dict(detail_status=DETAIL_STATUS_COMPLETE,
                  detail={"head": {"price": 1000}}, now=now, local_date="2026-12-07",
                  requests=1, details=1)
    with pytest.raises(sqlite3.IntegrityError, match="fixture write failure"):
        store.persist_on_demand_detail(row, **kwargs)
    rolled_back = store.get_listing(row.listing_id)
    assert rolled_back is not None and "detail" not in rolled_back.payload
    assert store.daily_counters("2026-12-07").detail_count == 0

    with sqlite3.connect(path) as conn:
        conn.execute("DROP TRIGGER reject_crawl_log")
    store.persist_on_demand_detail(row, **kwargs)
    persisted = store.get_listing(row.listing_id)
    assert persisted is not None and persisted.detail_status == DETAIL_STATUS_COMPLETE
    assert persisted.last_seen_run_id == 1 and not persisted.is_active
    assert store.daily_counters("2026-12-07").detail_count == 1


def test_all_active_publication_obeys_archive_state_and_revocation(tmp_path: Path):
    from app.application.publication_manifest import update_publication_listings, update_publication_scope

    now = _sh_dt(15, 0)
    fx = _build_fixture(
        tmp_path,
        now_holder=[now],
        map_rpm=150,
        vision_rows=[{"biz": "rent", "listing_id": "105100333444", "is_photo_not_plan": 1}],
    )
    bridge = fx["bridge"]
    rental_id, tg_rental_id, sale_id = "105100111222", "TG9900112233", "106100333444"
    missing_id = "105100999888"
    rental = ArchiveListingRow(
        listing_id=rental_id, district_id="510104", price_band=None, del_type=2,
        community="翡翠城", payload={"list": {"monthly_rent_yuan": 3200.0}},
        content_hash="rental-active",
    )
    sale = SaleArchiveListingRow(
        listing_id=sale_id, district_id="510104", price_band=None, del_type=1,
        community="翡翠城", payload={"list": {"total_price_yuan": 2450000.0}},
        content_hash="sale-active",
    )
    fx["rental_store"].upsert_list_row(rental, run_id=1, now=now)
    fx["sale_store"].upsert_list_row(sale, run_id=1, now=now)
    policy = Path(fx["settings"].client_map_publication_file)
    policy.write_text(json.dumps({"version": 1, "default_decision": "deny", "listings": {}}))
    update_publication_scope(str(policy), {"rental", "sale"})

    rented = bridge.query_listings(biz_type="rental", district_id="510104")["items"]
    sold = bridge.query_listings(biz_type="sale", district_id="510104")["items"]
    assert len(rented) == 2
    assert len(sold) == 1
    plain_card = next(item for item in rented if item["del_type"] == 2)
    assert plain_card["cover_thumb_url"] is not None
    assert plain_card["cover_thumb_url"].startswith("https://img.ljcdn.com/")
    assert plain_card["floor_plan_url"] is not None
    assert plain_card["floor_plan_url"].startswith("https://img.ljcdn.com/")

    code = plain_card["public_code"]
    by_code = bridge.get_listings_by_codes([code])[code]
    assert by_code["public_code"] == code
    assert by_code["cover_thumb_url"] == plain_card["cover_thumb_url"]
    assert by_code["floor_plan_url"] == plain_card["floor_plan_url"]

    detail = bridge.get_listing_detail(code)
    assert detail is not None
    assert detail["cover_thumb_url"] is not None
    assert detail["cover_large_url"] is not None
    assert detail["floor_plan_url"] is not None
    assert len(detail["photo_groups"]) >= 1
    assert detail["photo_groups"][0]["large_url"].startswith("https://img.ljcdn.com/")

    # Non-allowlisted CDN host & fake floor plan remain blocked even under all_active_biz_types
    wh_items = bridge.query_listings(biz_type="rental", district_id="510107")["items"]
    assert len(wh_items) == 1
    assert wh_items[0]["cover_thumb_url"] is None
    assert wh_items[0]["floor_plan_url"] is None

    # Explicit per-listing image denial still overrides all_active_biz_types default allow
    cur_manifest = json.loads(policy.read_text(encoding="utf-8"))
    cur_manifest["listings"]["rental"] = {
        rental_id: {"decision": "approved", "images": {"floor_plan": False}}
    }
    policy.write_text(json.dumps(cur_manifest), encoding="utf-8")
    detail_denied_fp = bridge.get_listing_detail(code)
    assert detail_denied_fp is not None
    assert detail_denied_fp["cover_thumb_url"] is not None
    assert len(detail_denied_fp["photo_groups"]) >= 1
    assert detail_denied_fp["floor_plan_url"] is None

    _assert_zero_leaks(
        {"rental": rented, "sale": sold, "detail": detail},
        raw_ids={rental_id, tg_rental_id, sale_id, missing_id},
    )

    update_publication_listings(str(policy), "rental", [rental_id], approved=False)
    after_revoke = bridge.query_listings(biz_type="rental", district_id="510104")["items"]
    assert len(after_revoke) == 1 and after_revoke[0]["del_type"] == 5
    assert bridge.get_listing_detail(code) is None
    assert bridge.get_listings_by_codes([code]) == {}
    assert len(bridge.query_listings(biz_type="sale", district_id="510104")["items"]) == 1

    with sqlite3.connect(fx["sale_db"]) as conn:
        conn.execute("UPDATE listing_current SET is_active = 0 WHERE listing_id=?", (sale_id,))
    sale_code = sold[0]["public_code"]
    assert bridge.query_listings(biz_type="sale", district_id="510104")["items"] == []
    assert bridge.get_listing_detail(sale_code) is None
    assert bridge.get_listings_by_codes([sale_code]) == {}


@pytest.mark.parametrize("biz_type,crm_count,district_counts", [
    ("rental", 103_880, {"510104": 8_677, "510107": 8_612}),
    ("sale", 319_975, {"510104": 21_029, "510107": 18_921}),
])
def test_citywide_bubbles_use_live_district_counts_without_listing_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, biz_type: str,
    crm_count: int, district_counts: dict[str, int],
):
    fx = _build_fixture(tmp_path, now_holder=[_sh_dt(14, 0)])
    bridge, crm = fx["bridge"], fx["crm"]
    policy = Path(fx["settings"].client_map_publication_file)
    policy.write_text(json.dumps({
        "version": 1, "default_decision": "deny", "all_active_biz_types": [biz_type],
        "listings": {},
    }), encoding="utf-8")

    native_bubbles = getattr(crm, f"{biz_type}_map_bubbles")
    counts = {**district_counts, "510105": crm_count - sum(district_counts.values())}

    def district_bubbles(filters):
        samples = native_bubbles(filters)
        extra = replace(samples[0], bubble_id="510105", name="青羊", latitude=30.67, longitude=104.04)
        return tuple(replace(bubble, count=counts[bubble.bubble_id]) for bubble in (*samples, extra))

    monkeypatch.setattr(crm, f"{biz_type}_map_bubbles", district_bubbles)
    result = bridge.query_bubbles(biz_type=biz_type, zoom=12)
    assert result["total_scope"] == "crm_inventory"
    assert result["total_count"] == crm_count
    assert result["unlocated_count"] == 0
    assert {b["district_id"]: b["count"] for b in result["bubbles"]} == counts
    assert crm.count(f"{biz_type}_map_bubbles") == 1
    assert crm.count("search_") == 0

    district = bridge.query_bubbles(biz_type=biz_type, zoom=12, district_id="510107")
    assert district["total_count"] == counts["510107"]
    assert crm.count(f"{biz_type}_map_bubbles") == 1

    # A row-level filter must still use only public, verified candidates.
    filtered = bridge.query_bubbles(biz_type=biz_type, zoom=12, filters={"has_garden": True})
    assert "total_scope" not in filtered
    assert filtered["total_count"] == 0


@pytest.mark.parametrize("biz_type,source_size,total", [
    ("rental", 20, 103_857),
    ("sale", 30, 319_967),
])
def test_citywide_listings_keep_inventory_total_across_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, biz_type: str, source_size: int, total: int,
):
    from app.application.publication_manifest import update_publication_listings

    now = _sh_dt(14, 0)
    fx = _build_fixture(tmp_path, now_holder=[now])
    bridge, crm = fx["bridge"], fx["crm"]
    policy = Path(fx["settings"].client_map_publication_file)
    policy.write_text(json.dumps({
        "version": 1, "default_decision": "deny", "all_active_biz_types": [biz_type],
        "listings": {},
    }), encoding="utf-8")
    search_name = f"search_{biz_type}_listings"
    native_search = getattr(crm, search_name)
    requested_pages = []

    def inventory_search(filters):
        seed = native_search(replace(filters, page=1))
        requested_pages.append(filters.page)
        template = seed.items[0]
        start = (filters.page - 1) * source_size
        items = tuple(
            replace(template, listing_id=f"sample-{biz_type}-{i}",
                    community="社区车位" if i == 14 else f"测试小区{i}")
            for i in range(start, start + source_size)
        )
        return replace(seed, page=filters.page, total=total, has_more=True, items=items)

    monkeypatch.setattr(crm, search_name, inventory_search)
    first = bridge.query_listings(biz_type=biz_type, page=1, page_size=15)
    second = bridge.query_listings(biz_type=biz_type, page=2, page_size=15)
    assert first["total"] == second["total"] == total
    assert first["total_scope"] == second["total_scope"] == "crm_inventory"
    assert first["has_more"] and second["has_more"]
    assert len(first["items"]) == 14
    assert second["items"][0]["community_name"] == "测试小区15"
    assert second["items"][-1]["community_name"] == "测试小区29"
    assert {it["public_code"] for it in first["items"]}.isdisjoint(
        it["public_code"] for it in second["items"]
    )

    later = bridge.query_listings(biz_type=biz_type, page=8, page_size=15)
    assert later["total"] == total and later["has_more"]
    assert later["items"][0]["community_name"] == "测试小区105"
    assert requested_pages[-1] > 3

    update_publication_listings(str(policy), biz_type, [f"sample-{biz_type}-0"], approved=False)
    restricted = bridge.query_listings(biz_type=biz_type, page=1, page_size=15)
    assert "total_scope" not in restricted
    assert restricted["total"] == 3 * source_size - 2
    assert all(item["community_name"] != "测试小区0" for item in restricted["items"])


def test_live_map_trusteeship_images_use_original_cdn_resource():
    base = "https://img.ljcdn.com/lease-image/example.jpg"
    supplied = base + "!m_fill,w_800,h_600"
    assert lmb.format_cdn_url(supplied, variant="thumb", del_type=5) == base
    assert lmb.format_cdn_url(supplied, variant="large", del_type=5) == base
    assert lmb.format_cdn_url(base, variant="thumb", del_type=2) == base + ".450x.jpg"


@pytest.mark.parametrize(("business", "raw_id"), [
    ("rental", "105100111222"),
    ("sale", "106100333444"),
])
def test_stale_automatic_listing_is_verified_before_detail(tmp_path: Path, business, raw_id):
    from app.application.publication_manifest import update_publication_scope

    now = [_sh_dt(15, 0)]
    fx = _build_fixture(tmp_path, now_holder=now, map_rpm=150)
    bridge = fx["bridge"]
    crm = fx["crm"]
    path = Path(fx["settings"].client_map_publication_file)
    path.write_text(json.dumps({"version": 1, "default_decision": "deny", "listings": {}}))
    update_publication_scope(str(path), {business})

    cards = bridge.query_listings(biz_type=business, district_id="510104")["items"]
    code = next(
        row["public_code"] for row in cards
        if bridge._code_map.resolve(row["public_code"]) == (business, raw_id)
    )
    store = fx[f"{business}_store"]
    assert store.get_listing(raw_id) is None

    now[0] = _sh_dt(15, 2)
    assert bridge.get_listings_by_codes([code]) == {}
    detail = bridge.get_listing_detail(code)
    assert detail is not None and detail["public_code"] == code
    assert store.get_listing(raw_id).is_active
    assert any(name == f"search_{business}_listings" and args.listing_id == raw_id for name, args in crm.calls)
    _assert_zero_leaks(detail, raw_ids={raw_id})


def test_scan_sensitive_leaks_cdn_url_timestamp_and_hash_exemptions():
    cdn = lmb.DEFAULT_CDN_HOST
    evil = "https" + "://" + "evil.example"
    # Real production CDN image URLs with 11-digit upload timestamps or hex hashes must pass.
    clean_payload = {
        "items": [
            {
                "cover_thumb_url": f"{cdn}//110000-inspection/17874153680_RiwpmFM3O.jpg.450x.jpg",
                "floor_plan_url": f"{cdn}/hdic-frame/a1b2c313812345678e9f0123456789ab.jpg.750x.jpg",
                "photos": [
                    {
                        "thumb_url": f"{cdn}/lease-image/17690706420_4EFlL1qw6.jpg",
                        "large_url": f"{cdn}/x-hl/standard_12345613987654321abcdef012345678.png",
                    }
                ],
            }
        ]
    }
    lmb.scan_sensitive_leaks(clean_payload)

    # Adversarial: real mobile in query string or fragment on allowlisted CDN URL must still block.
    with pytest.raises(RuntimeError, match="mobile pattern"):
        lmb.scan_sensitive_leaks({
            "cover_thumb_url": f"{cdn}/110000-inspection/17874153680_RiwpmFM3O.jpg?phone=13800138000"
        })
    with pytest.raises(RuntimeError, match="mobile pattern"):
        lmb.scan_sensitive_leaks({
            "cover_thumb_url": f"{cdn}/110000-inspection/17874153680_RiwpmFM3O.jpg#13800138000"
        })

    # Adversarial: bare mobile in CDN path (not timestamp_token or 24+ hex hash) must still block.
    with pytest.raises(RuntimeError, match="mobile pattern"):
        lmb.scan_sensitive_leaks({
            "cover_thumb_url": f"{cdn}/contact/13800138000.jpg"
        })
    with pytest.raises(RuntimeError, match="mobile pattern"):
        lmb.scan_sensitive_leaks({
            "cover_thumb_url": f"{cdn}/110000-inspection/17874153680_abc/13800138000.jpg"
        })

    # Adversarial: non-URL field or non-allowlisted host must never be exempted.
    with pytest.raises(RuntimeError, match="mobile pattern"):
        lmb.scan_sensitive_leaks({
            "title": f"{cdn}/110000-inspection/17874153680_RiwpmFM3O.jpg"
        })
    with pytest.raises(RuntimeError, match="mobile pattern"):
        lmb.scan_sensitive_leaks({
            "cover_thumb_url": f"{evil}/110000-inspection/17874153680_RiwpmFM3O.jpg"
        })


@pytest.mark.parametrize("biz_type", ["rental", "sale"])
def test_zoomed_public_bubbles_use_viewport_and_native_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, biz_type: str,
):
    fx = _build_fixture(tmp_path, now_holder=[_sh_dt(14, 0)])
    bridge, crm = fx["bridge"], fx["crm"]
    Path(fx["settings"].client_map_publication_file).write_text(json.dumps({
        "version": 1, "default_decision": "deny", "all_active_biz_types": [biz_type], "listings": {},
    }), encoding="utf-8")
    with sqlite3.connect(fx["geo_db"]) as conn:
        conn.execute(
            "UPDATE geo_bizcircles SET border_text = ? WHERE bizcircle_id = 'BC_NSK'",
            ("104.10,30.63;104.13,30.63;104.13,30.67;104.10,30.67",),
        )
        conn.execute(
            "UPDATE geo_bizcircles SET border_text = ? WHERE bizcircle_id = 'BC_TX'",
            ("104.04,30.61;104.09,30.61;104.09,30.66;104.04,30.66",),
        )
    requests = []

    def live_bubbles(filters):
        requests.append(filters)
        bubbles = (
            (
                ("BC_NSK", "牛市口", 431, 30.643, 104.114),
                ("BC_TX", "桐梓林", 277, 30.616, 104.067),
            )
            if filters.group_type == "bizcircle" else (
                ("RES_UNKNOWN_JJ", "新小区", 63, 30.649, 104.124),
                ("RES_UNKNOWN_WH", "其他区小区", 87, 30.622, 104.082),
                ("RES_JJ_1", "翡翠城", 97, 30.644, 104.1135),
                ("RES_JJ_2", "东大明珠", 51, 30.675, 104.165),
            )
        )
        if biz_type == "rental":
            return tuple(
                RentalMapBubble(rid, name, filters.group_type, lat, lng, count, str(count), "3000元/月")
                for rid, name, count, lat, lng in bubbles
            )
        return tuple(
            SaleMapBubble(rid, name, count, 21000.0, lat, lng, None)
            for rid, name, count, lat, lng in bubbles
        )

    monkeypatch.setattr(crm, f"{biz_type}_map_bubbles", live_bubbles)
    bounds = {"min_lat": 30.62, "max_lat": 30.656, "min_lng": 104.075, "max_lng": 104.135}
    district = bridge.query_bubbles(biz_type=biz_type, zoom=14, bounds=bounds, district_id="510104")
    assert district["level"] == "bizcircle"
    assert district["total_scope"] == "crm_inventory"
    assert district["total_count"] == 431
    assert [(b["id"], b["count"]) for b in district["bubbles"]] == [("BC_NSK", 431)]
    assert requests[-1].bounds.max_longitude < 104.15

    community = bridge.query_bubbles(
        biz_type=biz_type, zoom=16, bounds=bounds, district_id="510104", biz_circle="牛市口",
    )
    assert community["level"] == "community"
    assert community["total_count"] == 160
    assert [(b["id"], b["count"]) for b in community["bubbles"]] == [
        ("RES_JJ_1", 97), ("RES_UNKNOWN_JJ", 63),
    ]
    assert all(b["district_id"] == "510104" and b["biz_circle"] == "牛市口"
               for b in community["bubbles"])
    selected = bridge.query_bubbles(
        biz_type=biz_type, zoom=16, bounds=bounds, district_id="510104",
        biz_circle="牛市口", community_key="id:RES_UNKNOWN_JJ",
    )
    assert selected["total_count"] == 63
    assert len(requests) == 2 and crm.count("search_") == 0

    bridge.query_listings(biz_type=biz_type, bounds=bounds)
    search = next(filters for name, filters in crm.calls if name == f"search_{biz_type}_listings")
    ids = search.resblock_ids if biz_type == "rental" else search.community_ids
    assert set(ids) == {"RES_JJ_1", "RES_UNKNOWN_JJ", "RES_UNKNOWN_WH"}


@pytest.mark.parametrize("map_rpm,expected_count,is_partial", [(3, 510, False), (1, 500, True)])
def test_capped_community_viewport_splits_without_double_counting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, map_rpm: int, expected_count: int, is_partial: bool,
):
    fx = _build_fixture(tmp_path, now_holder=[_sh_dt(14, 0)], map_rpm=map_rpm)
    bridge, crm = fx["bridge"], fx["crm"]
    Path(fx["settings"].client_map_publication_file).write_text(json.dumps({
        "version": 1, "default_decision": "deny", "all_active_biz_types": ["sale"], "listings": {},
    }), encoding="utf-8")

    def live_bubbles(filters):
        crm.calls.append(("sale_map_bubbles", filters))
        root_view = filters.bounds.max_longitude - filters.bounds.min_longitude > 0.04
        if root_view:
            ids = range(50)
        elif filters.bounds.min_longitude < 104.11:
            ids = range(25)
        else:
            ids = range(24, 51)
        return tuple(
            SaleMapBubble(str(i), f"小区{i}", 10, 21000.0, 30.641, 104.12, None)
            for i in ids
        )

    monkeypatch.setattr(crm, "sale_map_bubbles", live_bubbles)
    scope = dict(
        biz_type="sale", zoom=16,
        bounds={"min_lat": 30.630, "max_lat": 30.652, "min_lng": 104.080, "max_lng": 104.14},
    )
    result = bridge.query_bubbles(**scope)
    assert result["total_count"] == expected_count
    assert result["partial_results"] is is_partial
    assert len({bubble["id"] for bubble in result["bubbles"]}) == len(result["bubbles"])
    assert bridge.query_bubbles(**scope) == result
    assert crm.count("sale_map_bubbles") == map_rpm


def test_default_settings_allow_unrestricted_24x7_live_browsing(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CC_LIVE_MAP_WINDOW_START", raising=False)
    monkeypatch.delenv("CC_LIVE_MAP_WINDOW_END", raising=False)
    from app.infrastructure.settings import load_settings

    loaded = load_settings()
    assert loaded.live_map_window_start == ""
    assert loaded.live_map_window_end == ""

    for dt in (_sh_dt(0, 0, 0), _sh_dt(2, 30, 0), _sh_dt(8, 59, 59), _sh_dt(21, 0, 0), _sh_dt(23, 59, 59)):
        assert is_within_live_window(dt) is True
        assert is_within_live_window(dt, "", "") is True
        assert is_within_live_window(dt, "00:00", "00:00") is True

    now_holder = [_sh_dt(23, 30, 0)]
    fx = _build_fixture(tmp_path, now_holder=now_holder)
    unrestricted_settings = Settings(
        rental_archive_db_path=str(fx["rental_db"]),
        sale_archive_db_path=str(fx["sale_db"]),
        client_map_geo_master_db_path=str(fx["geo_db"]),
        client_map_internal_code_map_db_path=str(fx["icm_db"]),
        client_map_publication_file=fx["settings"].client_map_publication_file,
        live_map_enabled=True,
    )
    bridge = LiveMapBridge(
        settings=unrestricted_settings,
        service=fx["service"],
        rental_store=fx["rental_store"],
        sale_store=fx["sale_store"],
        now=lambda: now_holder[0],
        vision_db_path=str(fx["vision_db"]),
    )
    h = bridge.health()
    assert h["within_window"] is True
    assert h["window_start"] == "" and h["window_end"] == ""
    b = bridge.query_bubbles(biz_type="rental", zoom=12)
    assert b["source"] == "live_crm" and len(b["bubbles"]) == 2
    l = bridge.query_listings(biz_type="rental", district_id="510104")
    assert l["source"] == "live_crm" and len(l["items"]) == 2
    code = l["items"][0]["public_code"]
    d = bridge.get_listing_detail(code)
    assert d is not None and d["detail_source"] == "live_archived"
    s = bridge.suggest_live(query="翡翠")
    assert s["source"] == "live_crm"
