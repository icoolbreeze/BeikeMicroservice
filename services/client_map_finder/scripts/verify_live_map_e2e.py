"""Playwright E2E verification for Live CRM Map + Lazy Archiving (Day 14:00 & Night 22:30 CST).

Launches ephemeral local servers on loopback ports with 0 real CRM requests:
  - Synthetic 8020 `crm_connector` (`--serve-crm` mode) backed by a fake CRM client,
    temp SQLite DBs, and a file-backed Asia/Shanghai clock (`14:00` / `22:30`).
  - Live Mode 8030 `client_map_finder` (`uvicorn app.main:create_app --factory`)
    pointing at the synthetic 8020 bridge with internal token auth.

Verifies across Desktop (1440x900) and Mobile (390x844):
  1. Daytime (14:00 CST): multi-district live rental bubbles & list (parking excluded) ->
     switch to 二手 -> multi-district live sale bubbles & list -> first click on unarchived
     listing produces `detail_source="live_archived"` & writes archive DB -> add to wishlist ->
     second click produces `detail_source="archive_hit"` with 0 additional detail CRM calls.
  2. Nighttime (22:30 CST): `/map` clears old bubbles, displays friendly 09:00-21:00 sleep
     notice, makes 0 CRM upstream calls -> open top-right「心愿单」and click saved archived
     listing -> detail drawer opens cleanly with 0 CRM upstream calls.
  3. Redlines: 0 uncaught JS/page errors, 0 unexpected console/API errors, 0 sensitive leaks,
     0 `ak=`, 0 `Referer`, no horizontal overflow on desktop/mobile.

Outputs redacted acceptance report to `docs/client-map-live-mode-acceptance.json`.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import httpx

SERVICE_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = SERVICE_ROOT.parent.parent
CRM_ROOT = REPO_ROOT / "services" / "crm_connector"
REPORT_PATH = REPO_ROOT / "docs" / "client-map-live-mode-acceptance.json"
INTERNAL_TOKEN = "live-e2e-internal-token-2026"
SHANGHAI = ZoneInfo("Asia/Shanghai")

# 1x1 transparent PNG so synthetic img.ljcdn.com URLs render cleanly after no-referrer inspection
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)

FORBIDDEN_WORDS = (
    "外网呈现",
    "外网已呈现",
    "外网未呈现",
    "点点通",
    "聚焦盘",
    "HQI",
    "房屋等级",
    "跟进记录",
    "UCID",
    "业主底价",
)
GRADE_RE = re.compile(r"(?:^|[\s,，;；|])[ABCabc]级(?:\s*[:：]|$)")
MOBILE_RE = re.compile(r"(?<![\d.])1[3-9]\d{9}(?!\d)")
RAW_12DIGIT_RE = re.compile(r"(?<!\d)10\d{10}(?!\d)")
RAW_SYNTHETIC_IDS = (
    "105100111222",
    "TG9900112233",
    "105100333444",
    "105100999888",
    "106100333444",
    "106100555666",
    "106100888999",
    "HID_E2E_1",
)


# ---------------------------------------------------------------------------
# Subprocess mode: Synthetic 8020 crm_connector with file-backed clock & log
# ---------------------------------------------------------------------------


def _run_synthetic_crm_server(args: argparse.Namespace) -> int:
    sys.path.insert(0, str(CRM_ROOT))
    import uvicorn  # noqa: E402
    from app.application.live_map_bridge import LiveMapBridge  # noqa: E402
    from app.application.service import ConnectorService  # noqa: E402
    from app.domain.models import (  # noqa: E402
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
    from app.infrastructure.rental_archive_store import RentalArchiveStore  # noqa: E402
    from app.infrastructure.sale_archive_store import SaleArchiveStore  # noqa: E402
    from app.infrastructure.settings import load_settings  # noqa: E402
    from app.main import create_app  # noqa: E402

    clock_path = Path(args.clock_file)
    log_path = Path(args.call_log)

    def _read_now() -> datetime:
        data = json.loads(clock_path.read_text(encoding="utf-8"))
        return datetime.fromisoformat(data["iso"])

    def _record_call(method: str, detail: str = "") -> None:
        entry = {"ts": _read_now().isoformat(), "method": method, "detail": detail}
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    class _ReadySession:
        def status(self) -> ProviderStatus:
            return ProviderStatus(ConnectionState.READY, "synthetic-ready")

        def bound_principal(self) -> Principal | None:
            return Principal(employee_principal="e2e-emp")

    class _SyntheticCrmClient:
        def rental_map_bubbles(self, filters: RentalMapBubbleFilters) -> tuple[RentalMapBubble, ...]:
            _record_call("rental_map_bubbles", filters.group_type)
            if filters.group_type == "district":
                return (
                    RentalMapBubble("510104", "锦江", "district", 30.6318, 104.1118, 14, "14套", "3200元/月"),
                    RentalMapBubble("510105", "青羊", "district", 30.6730, 104.0550, 9, "9套", "2850元/月"),
                    RentalMapBubble("510107", "武侯", "district", 30.6300, 104.0400, 11, "11套", "3100元/月"),
                    RentalMapBubble("990002", "高新", "district", 30.5650, 104.0650, 16, "16套", "3500元/月"),
                )
            if filters.group_type == "bizcircle":
                return (
                    RentalMapBubble("BC_NSK", "牛市口", "bizcircle", 30.6430, 104.1140, 14, "14套", "3200元/月"),
                    RentalMapBubble("BC_TX", "桐梓林", "bizcircle", 30.6160, 104.0670, 11, "11套", "3100元/月"),
                )
            return (
                RentalMapBubble("RES_JJ_1", "翡翠城", "community", 30.6440, 104.1135, 8, "8套", "3200元/月"),
                RentalMapBubble("RES_QY_1", "浣花溪畔", "community", 30.6650, 104.0350, 9, "9套", "2850元/月"),
                RentalMapBubble("RES_WH_1", "桐梓林壹号", "community", 30.6170, 104.0680, 11, "11套", "3100元/月"),
                RentalMapBubble("RES_GX_1", "南城都汇", "community", 30.5780, 104.0590, 16, "16套", "3500元/月"),
            )

        def sale_map_bubbles(self, filters: SaleMapBubbleFilters) -> tuple[SaleMapBubble, ...]:
            _record_call("sale_map_bubbles", filters.group_type)
            if filters.group_type == "district":
                return (
                    SaleMapBubble("510104", "锦江", 8, 22800.0, 30.6318, 104.1118, "锦江"),
                    SaleMapBubble("510105", "青羊", 6, 21500.0, 30.6730, 104.0550, "青羊"),
                    SaleMapBubble("510107", "武侯", 7, 20900.0, 30.6300, 104.0400, "武侯"),
                    SaleMapBubble("990002", "高新", 10, 25600.0, 30.5650, 104.0650, "高新"),
                )
            return (
                SaleMapBubble("RES_JJ_1", "翡翠城", 8, 22800.0, 30.6440, 104.1135, "牛市口"),
                SaleMapBubble("RES_WH_1", "桐梓林壹号", 7, 20900.0, 30.6170, 104.0680, "桐梓林"),
                SaleMapBubble("RES_GX_1", "南城都汇", 10, 25600.0, 30.5780, 104.0590, "高新"),
            )

        def search_rental_listings(self, filters: RentalListingFilters) -> RentalListingPage:
            _record_call("search_rental_listings", f"page={filters.page}")
            items = (
                RentalListing(
                    listing_id="105100111222",
                    community="翡翠城",
                    layout="2室1厅1卫",
                    area_sqm=80.0,
                    monthly_rent_yuan=3200.0,
                    orientation="南",
                    visible_scope="all",
                    del_type=2,
                    rent_mode_label="整租",
                    title_image_url="https://img.ljcdn.com/e2e/rent_1.jpg",
                    floor_plan_image_url="https://img.ljcdn.com/e2e/rent_1_plan.jpg",
                    maintain_org="锦江门店 13912345678",
                    floor_desc="中楼层",
                    total_floors=24,
                    house_grade="A级",
                    follow_total=6,
                    external_url_ke="https://ke.com/105100111222",
                    house_id="HID_E2E_1",
                    bedroom_amount=2,
                    hall_amount=1,
                    bathroom_amount=1,
                    resblock_id="RES_JJ_1",
                    resblock_name="翡翠城",
                    biz_circle="牛市口",
                    fitment_status_desc="精装",
                    hqi_score="90.0",
                ),
                RentalListing(
                    listing_id="105100999888",
                    community="翡翠城地下车位B区",
                    layout="车位",
                    area_sqm=14.0,
                    monthly_rent_yuan=400.0,
                    orientation="南",
                    visible_scope="all",
                    del_type=2,
                    resblock_id="RES_JJ_1",
                    resblock_name="翡翠城",
                    biz_circle="牛市口",
                ),
                RentalListing(
                    listing_id="TG9900112233",
                    community="浣花溪畔",
                    layout="1室1厅1卫",
                    area_sqm=52.0,
                    monthly_rent_yuan=2850.0,
                    orientation="南",
                    visible_scope="all",
                    del_type=5,
                    rent_mode_label="整租",
                    title_image_url="https://img.ljcdn.com/e2e/rent_tg.jpg",
                    floor_plan_image_url="https://img.ljcdn.com/e2e/rent_tg_plan.jpg",
                    floor_desc="低楼层",
                    total_floors=18,
                    bedroom_amount=1,
                    hall_amount=1,
                    bathroom_amount=1,
                    resblock_id="RES_QY_1",
                    resblock_name="浣花溪畔",
                    biz_circle="草堂",
                    fitment_status_desc="精装",
                ),
                RentalListing(
                    listing_id="105100333444",
                    community="南城都汇",
                    layout="3室2厅2卫",
                    area_sqm=112.0,
                    monthly_rent_yuan=3900.0,
                    orientation="南北",
                    visible_scope="all",
                    del_type=2,
                    rent_mode_label="整租",
                    title_image_url="https://img.ljcdn.com/e2e/rent_gx.jpg",
                    floor_plan_image_url="https://img.ljcdn.com/e2e/rent_gx_plan.jpg",
                    floor_desc="高楼层",
                    total_floors=32,
                    bedroom_amount=3,
                    hall_amount=2,
                    bathroom_amount=2,
                    resblock_id="RES_GX_1",
                    resblock_name="南城都汇",
                    biz_circle="高新",
                    fitment_status_desc="精装",
                ),
            )
            return RentalListingPage(items=items, page=1, page_size=20, total=len(items), has_more=False, request_id="e2e-r")

        def get_rental_listing_detail(self, listing_id: str) -> RentalListing:
            _record_call("get_rental_listing_detail", listing_id)
            return RentalListing(
                listing_id=listing_id,
                community="翡翠城",
                layout="2室1厅1卫",
                area_sqm=80.0,
                monthly_rent_yuan=3200.0,
                orientation="南",
                visible_scope="all",
                del_type=2,
                rent_mode_label="整租",
                title_image_url="https://img.ljcdn.com/e2e/rent_1.jpg",
                floor_plan_image_url="https://img.ljcdn.com/e2e/rent_1_plan.jpg",
                maintain_org="锦江门店 13912345678",
                floor_desc="中楼层",
                total_floors=24,
                house_grade="A级",
                follow_total=6,
                house_id="HID_E2E_1",
                bedroom_amount=2,
                hall_amount=1,
                bathroom_amount=1,
                resblock_id="RES_JJ_1",
                resblock_name="翡翠城",
                biz_circle="牛市口",
                fitment_status_desc="精装",
                hqi_score="90.0",
            )

        def get_rental_listing_prospect(self, listing_id: str) -> ListingProspect:
            _record_call("get_rental_listing_prospect", listing_id)
            return ListingProspect(
                listing_id=listing_id,
                photos=(ProspectPhoto("https://img.ljcdn.com/e2e/rent_1_living.jpg", "客厅", "REAL", "13912345678", None),),
                floor_plan_url="https://img.ljcdn.com/e2e/rent_1_plan.jpg",
                can_edit=False,
                has_survey_photo=True,
            )

        def get_rental_listing_house_info(self, listing_id: str, *, include_follows: bool = True) -> ListingDetailInfo:
            _record_call("get_rental_listing_house_info", listing_id)
            return ListingDetailInfo(
                listing_id=listing_id,
                labels=("外网已呈现", "精装"),
                property_info=ListingPropertyInfo(
                    listing_id=listing_id,
                    community="翡翠城",
                    district="锦江",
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
            _record_call("get_rental_listing_redirect_url", listing_id)
            return f"CELL_{listing_id}"

        def get_trusteeship_detail(self, cell_code: str) -> TrusteeshipDetail:
            _record_call("get_trusteeship_detail", cell_code)
            return TrusteeshipDetail(
                cell_code=cell_code,
                house_del_code="TG9900112233",
                resblock_name="浣花溪畔",
                house_name="浣花溪畔 2栋 13912345678",
                house_type_desc="1-1-1-1",
                area_text="52㎡",
                area_number=52.0,
                guide_price_yuan=2850,
                orientation="南",
                floor_type="低楼层",
                signal_floor="3/18",
                total_floor=18,
                can_live_time="随时",
                viewing_house_time="随时",
                rent_period_desc="1年",
                rent_period_desc_v2=None,
                tg_end_date=None,
                delay_days=None,
                tags=("整租",),
                manager=TrusteeshipManagerInfo("管家", "房管", "门店", "13912345678"),
                key_desc="密码锁",
                has_smart_key=True,
                out_show_desc="外网已呈现",
                prospects=(TrusteeshipProspectPhoto("客厅", "https://img.ljcdn.com/e2e/rent_tg.jpg", True, None),),
                house_type_images=("https://img.ljcdn.com/e2e/rent_tg_plan.jpg",),
                vr_url=None,
                vr_picture_url=None,
                hqi_score="85.0",
                deal_details=(),
                deal_avg_price=2800.0,
                deal_total_count=2,
                fee_groups=(),
                del_status=1,
                district_name="青羊",
            )

        def search_sale_listings(self, filters: SaleListingFilters) -> SaleListingPage:
            _record_call("search_sale_listings", f"page={filters.page}")
            items = (
                SaleListing(
                    listing_id="106100333444",
                    community="翡翠城",
                    biz_circle="牛市口",
                    layout="3-2-1-2",
                    area_sqm=96.0,
                    total_price_yuan=2180000.0,
                    total_price_text="218万",
                    unit_price_yuan_per_sqm=22708.0,
                    floor_desc="高/26",
                    floor_type="高楼层",
                    orientation="南北",
                    tags=("满五唯一",),
                    visit_count_15d=5,
                    follow_up=True,
                    create_time=None,
                    maintainer_name="张维护 13900001111",
                    maintainer_tag="A级",
                    maintain_percentage=90,
                    quality_score=89.0,
                    holder_level="A",
                    del_type=1,
                    community_id="RES_JJ_1",
                    payment_mode="商品房",
                    stat_function="普通住宅",
                    subway_line="2号线",
                    subway_station="牛市口",
                    vr_status=1,
                    surface_image_url="https://img.ljcdn.com/e2e/sale_1.jpg",
                    floor_plan_image_url="https://img.ljcdn.com/e2e/sale_1_plan.jpg",
                ),
                SaleListing(
                    listing_id="106100555666",
                    community="南城都汇",
                    biz_circle="高新",
                    layout="2-2-1-1",
                    area_sqm=88.0,
                    total_price_yuan=2250000.0,
                    total_price_text="225万",
                    unit_price_yuan_per_sqm=25568.0,
                    floor_desc="中/32",
                    floor_type="中楼层",
                    orientation="南",
                    tags=("近地铁",),
                    visit_count_15d=3,
                    follow_up=True,
                    create_time=None,
                    maintainer_name=None,
                    maintainer_tag=None,
                    maintain_percentage=None,
                    quality_score=None,
                    holder_level=None,
                    del_type=1,
                    community_id="RES_GX_1",
                    payment_mode="商品房",
                    stat_function="普通住宅",
                    subway_line=None,
                    subway_station=None,
                    vr_status=None,
                    surface_image_url="https://img.ljcdn.com/e2e/sale_2.jpg",
                    floor_plan_image_url="https://img.ljcdn.com/e2e/sale_2_plan.jpg",
                ),
                SaleListing(
                    listing_id="106100888999",
                    community="翡翠城车位",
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
            )
            return SaleListingPage(items=items, page=1, total=len(items), has_more=False, request_id="e2e-s")

        def get_sale_listing_detail_head(self, listing_id: str) -> SaleListingDetail:
            _record_call("get_sale_listing_detail_head", listing_id)
            return SaleListingDetail(
                listing_id=listing_id,
                display_name="翡翠城" if listing_id == "106100333444" else "南城都汇",
                display_price="218" if listing_id == "106100333444" else "225",
                latest_price_yuan=2180000.0 if listing_id == "106100333444" else 2250000.0,
                unit_price_text="22708" if listing_id == "106100333444" else "25568",
                area_sqm=96.0 if listing_id == "106100333444" else 88.0,
                bedroom_amount=3 if listing_id == "106100333444" else 2,
                parlor_amount=2,
                toilet_amount=2 if listing_id == "106100333444" else 1,
                cookroom_amount=1,
                display_floor="高/26",
                orientation="南北",
                del_grade="A级",
                broker_grade="A级:88分",
                holder_name="张维护 13900001111",
                holder_org="锦江门店",
                last_days="10",
                ctime="2026-12-01",
                house_origin="门店录入",
                house_id="HID_E2E_1",
                acn_house_id="ACN_E2E",
                resblock_id="RES_JJ_1" if listing_id == "106100333444" else "RES_GX_1",
                res_block_info="翡翠城(锦江-牛市口)",
                vr_status=1,
                owner_reserve_price="210万",
                inventory_score="90.0",
                del_status=1,
                is_credential_completed=True,
                district_name="锦江" if listing_id == "106100333444" else "高新",
                biz_circle="牛市口" if listing_id == "106100333444" else "高新",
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
                external_url_lianjia="https://lianjia.com/106100333444",
                external_url_beike="https://ke.com/106100333444",
                vr_url=None,
                net_work_status=1,
            )

        def get_sale_listing_maintain_info(self, listing_id: str) -> SaleMaintainInfo:
            _record_call("get_sale_listing_maintain_info", listing_id)
            return SaleMaintainInfo(
                listing_id=listing_id,
                modules=(
                    SaleMaintainModule(
                        "价格信息",
                        (
                            SaleMaintainField("owner_lowest", "业主预期价", "210万", True, None),
                            SaleMaintainField("decor", "装修", "精装", False, None),
                        ),
                    ),
                ),
                important_fields=(),
                complete_rate="9/9",
                last_update_time=None,
                remark="聚焦盘 点点通 13912345678",
            )

        def get_sale_listing_owner_recommend(self, listing_id: str) -> SaleOwnerRecommend:
            _record_call("get_sale_listing_owner_recommend", listing_id)
            return SaleOwnerRecommend("诚心出售 13912345678", ("https://img.ljcdn.com/e2e/sale_1.jpg",))

        def rental_map_suggest(self, filters: RentalMapSuggestionFilters) -> tuple[RentalMapSuggestion, ...]:
            _record_call("rental_map_suggest", filters.query)
            return ()

        def sale_map_suggest(self, query: str, city_id: str) -> tuple[SaleMapSuggestion, ...]:
            _record_call("sale_map_suggest", query)
            return ()

    settings = load_settings()
    app = create_app(settings)
    svc = ConnectorService(settings, _ReadySession(), _SyntheticCrmClient())
    app.state.crm_connector_service = svc
    app.state.crm_live_map_bridge = LiveMapBridge(
        settings=settings,
        service=svc,
        rental_store=RentalArchiveStore(settings.rental_archive_db_path),
        sale_store=SaleArchiveStore(settings.sale_archive_db_path),
        now=_read_now,
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


# ---------------------------------------------------------------------------
# E2E Orchestrator Helpers
# ---------------------------------------------------------------------------


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_server(url: str, timeout_sec: float = 25.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Server did not become healthy at {url} within {timeout_sec}s")


def _launch_browser(pw):
    for kwargs in (
        {"headless": True},
        {"headless": True, "channel": "chrome"},
        {"headless": True, "channel": "msedge"},
    ):
        try:
            return pw.chromium.launch(**kwargs)
        except Exception:
            continue
    raise RuntimeError("No Playwright Chromium/Chrome/Edge executable available")


def _seed_temp_geo_master(geo_db: Path) -> None:
    sys.path.insert(0, str(SERVICE_ROOT))
    from app.domain.models import (  # noqa: E402
        GeoBizcircle,
        GeoCommunity,
        GeoDistrict,
        GeoSubwayLine,
        GeoSubwayStation,
    )
    from app.etl.sync_community_geo import recompute_all_subway_edges  # noqa: E402
    from app.infrastructure.geo_master_store import GeoMasterStore  # noqa: E402

    gm = GeoMasterStore(str(geo_db))
    gm.ensure_schema()
    gm.upsert_districts(
        [
            GeoDistrict("510104", "锦江", 30.6318, 104.1118),
            GeoDistrict("510105", "青羊", 30.6730, 104.0550),
            GeoDistrict("510107", "武侯", 30.6300, 104.0400),
            GeoDistrict("990002", "高新", 30.5650, 104.0650),
        ]
    )
    gm.upsert_bizcircles(
        [
            GeoBizcircle("BC_NSK", "510104", "牛市口", 30.6430, 104.1140),
            GeoBizcircle("BC_CT", "510105", "草堂", 30.6650, 104.0350),
            GeoBizcircle("BC_TX", "510107", "桐梓林", 30.6160, 104.0670),
            GeoBizcircle("BC_GX", "990002", "高新", 30.5780, 104.0590),
        ]
    )
    gm.upsert_subway_lines([GeoSubwayLine("L2", "2号线", 2), GeoSubwayLine("L1", "1号线", 1)])
    gm.upsert_subway_stations(
        [
            GeoSubwayStation("L2:S1", "L2", "牛市口", 30.6437, 104.1144, 1),
            GeoSubwayStation("L1:S1", "L1", "桐梓林", 30.6165, 104.0678, 1),
        ]
    )
    gm.upsert_communities(
        [
            GeoCommunity("id:RES_JJ_1", "RES_JJ_1", "翡翠城", None, "510104", "锦江", "牛市口", 30.6440, 104.1135, "e2e"),
            GeoCommunity("id:RES_QY_1", "RES_QY_1", "浣花溪畔", None, "510105", "青羊", "草堂", 30.6650, 104.0350, "e2e"),
            GeoCommunity("id:RES_WH_1", "RES_WH_1", "桐梓林壹号", None, "510107", "武侯", "桐梓林", 30.6170, 104.0680, "e2e"),
            GeoCommunity("id:RES_GX_1", "RES_GX_1", "南城都汇", None, "990002", "高新", "高新", 30.5780, 104.0590, "e2e"),
        ]
    )
    recompute_all_subway_edges(gm)


def _set_clock(clock_path: Path, dt: datetime) -> None:
    tmp = clock_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"iso": dt.isoformat()}), encoding="utf-8")
    tmp.replace(clock_path)


def _read_crm_calls(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [json.loads(ln) for ln in lines]


def _detail_crm_calls(calls: list[dict[str, Any]]) -> int:
    detail_methods = {
        "get_rental_listing_detail",
        "get_rental_listing_redirect_url",
        "get_trusteeship_detail",
        "get_sale_listing_detail_head",
    }
    return sum(1 for c in calls if c.get("method") in detail_methods)


def _attach_probes(page, tracker: dict[str, Any]):
    # Fulfill synthetic ljcdn images locally after recording referer headers so 0 external spam or 404 noise occurs
    def _route_ljcdn(route):
        route.fulfill(status=200, content_type="image/png", body=_TINY_PNG)

    page.route("https://img.ljcdn.com/**", _route_ljcdn)

    def _on_console(msg):
        if msg.type != "error":
            return
        txt = msg.text
        if tracker.get("allow_sleep_503") and "status of 503" in txt:
            tracker.setdefault("expected_sleep_console_notices", []).append(txt)
            return
        tracker["console_errors"].append(txt)

    page.on("console", _on_console)
    page.on("pageerror", lambda err: tracker["page_errors"].append(str(err)))

    def _on_request(req):
        u = req.url
        if "127.0.0.1" not in u and "localhost" not in u:
            tracker["external_urls"].append(u)
            if "bdimg.com/tile/" in u:
                qs = parse_qs(urlparse(u).query)
                tracker["tile_requests"].append(
                    {"has_ak": "ak" in qs, "referer": req.headers.get("referer")}
                )
            elif "ljcdn.com" in u:
                tracker["photo_requests"].append({"referer": req.headers.get("referer")})

    def _on_response(resp):
        u = resp.url
        if "127.0.0.1" in u and resp.status >= 400:
            if tracker.get("allow_sleep_503") and resp.status == 503 and (
                u.endswith("/api/map/bubbles") or u.endswith("/api/map/listings")
            ):
                tracker.setdefault("sleep_503_urls", []).append(u)
                return
            tracker["api_errors"].append({"url": u, "status": resp.status})

    page.on("request", _on_request)
    page.on("response", _on_response)


def _check_dom_redlines(page) -> dict[str, Any]:
    payload = page.evaluate(
        """() => {
            const imgs = Array.from(document.querySelectorAll('img'));
            const tiles = imgs.filter(i => i.classList.contains('leaflet-tile'));
            const photos = imgs.filter(i => !i.classList.contains('leaflet-tile'));
            return {
                innerText: document.body.innerText || '',
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                tilesNoRef: tiles.every(i => i.getAttribute('referrerpolicy') === 'no-referrer'),
                tilesNoAk: tiles.every(i => !i.src.includes('ak=')),
                photosNoRef: photos.every(i => i.getAttribute('referrerpolicy') === 'no-referrer'),
            };
        }"""
    )
    txt = payload["innerText"]
    leaks: list[str] = []
    for w in FORBIDDEN_WORDS:
        if w in txt:
            leaks.append(f"word:{w}")
    if GRADE_RE.search(txt):
        leaks.append("grade_regex")
    if MOBILE_RE.search(txt):
        leaks.append("mobile_regex")
    if RAW_12DIGIT_RE.search(txt):
        leaks.append("raw_12digit_id")
    for rid in RAW_SYNTHETIC_IDS:
        if rid in txt:
            leaks.append(f"raw_id:{rid}")

    return {
        "leaks": leaks,
        "zero_leaks": len(leaks) == 0,
        "scroll_width": payload["scrollWidth"],
        "client_width": payload["clientWidth"],
        "no_horizontal_overflow": payload["scrollWidth"] <= payload["clientWidth"],
        "tiles_all_no_referrer": payload["tilesNoRef"],
        "tiles_zero_ak": payload["tilesNoAk"],
        "photos_all_no_referrer": payload["photosNoRef"],
    }


def _new_tracker(*, allow_sleep_503: bool = False) -> dict[str, Any]:
    return {
        "console_errors": [],
        "page_errors": [],
        "tile_requests": [],
        "photo_requests": [],
        "external_urls": [],
        "api_errors": [],
        "allow_sleep_503": allow_sleep_503,
    }


def _run_desktop_day_and_night(
    browser,
    *,
    cmf_url: str,
    clock_path: Path,
    call_log_path: Path,
    rental_db: Path,
    sale_db: Path,
) -> dict[str, Any]:
    _set_clock(clock_path, datetime(2026, 12, 7, 14, 0, 0, tzinfo=SHANGHAI))
    tracker_day = _new_tracker(allow_sleep_503=False)

    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    _attach_probes(page, tracker_day)

    captured_bubbles: list[dict[str, Any]] = []
    captured_listings: list[dict[str, Any]] = []
    captured_details: list[dict[str, Any]] = []

    def _on_resp(resp):
        u = resp.url
        if resp.status != 200:
            return
        try:
            body = resp.json().get("data", {})
        except Exception:
            return
        if u.endswith("/api/map/bubbles"):
            captured_bubbles.append(body)
        elif u.endswith("/api/map/listings"):
            captured_listings.append(body)
        elif "/api/map/listings/" in u:
            captured_details.append(body)

    page.on("response", _on_resp)

    # 1. Daytime /map: Rental bubbles & listings (multi-district, no parking distractor)
    page.goto(f"{cmf_url}/map", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector(".bubble-circle", timeout=15000)
    page.wait_for_selector(".listing-card", timeout=15000)
    page.wait_for_timeout(400)

    rental_bubble_names = page.evaluate(
        "() => Array.from(document.querySelectorAll('.bubble-circle .bubble-name')).map(el => el.textContent.trim())"
    )
    rental_card_titles = page.evaluate(
        "() => Array.from(document.querySelectorAll('#listings-container .card-title')).map(el => el.textContent.trim())"
    )
    assert any(b.get("biz_type") == "rental" and b.get("source") == "live_crm" for b in captured_bubbles)
    assert any(l.get("biz_type") == "rental" and l.get("source") == "live_crm" for l in captured_listings)
    assert len(rental_card_titles) == 3  # 4 upstream minus 1 parking distractor
    assert all("车位" not in t for t in rental_card_titles)

    # 2. Switch to 二手 -> verify real sale multi-district bubbles & listings
    prev_b_len = len(captured_bubbles)
    prev_l_len = len(captured_listings)
    page.locator('.biz-btn[data-biz="sale"]').click()
    page.wait_for_function(
        "(args) => document.querySelectorAll('#listings-container .listing-card').length > 0 && document.querySelector('.biz-btn[data-biz=\"sale\"]')?.classList.contains('is-active')",
        timeout=15000,
    )
    page.wait_for_timeout(500)

    sale_bubbles_resp = next((b for b in captured_bubbles[prev_b_len:] if b.get("biz_type") == "sale"), None)
    sale_listings_resp = next((l for l in captured_listings[prev_l_len:] if l.get("biz_type") == "sale"), None)
    assert sale_bubbles_resp and sale_bubbles_resp.get("source") == "live_crm"
    assert sale_bubbles_resp["total_count"] == 2
    assert sum(b["count"] for b in sale_bubbles_resp["bubbles"]) + sale_bubbles_resp["unlocated_count"] == 2
    assert sale_listings_resp and sale_listings_resp.get("source") == "live_crm"
    sale_card_titles = page.evaluate(
        "() => Array.from(document.querySelectorAll('#listings-container .card-title')).map(el => el.textContent.trim())"
    )
    assert len(sale_card_titles) == 2  # 3 upstream minus 1 sale parking distractor
    assert all("车位" not in t for t in sale_card_titles)

    # 3. First click on unarchived sale listing -> live_archived -> archive DB written -> wishlist -> second click -> archive_hit (0 CRM detail increase)
    first_sale_card = page.locator("#listings-container .listing-card").first
    target_sale_code = first_sale_card.get_attribute("data-public-code")
    first_sale_card.click()
    page.wait_for_selector("#detail-drawer:not(.is-hidden) .detail-source-hint", timeout=15000)
    first_sale_detail = captured_details[-1]
    assert first_sale_detail["public_code"] == target_sale_code
    assert first_sale_detail["detail_source"] == "live_archived"

    conn = sqlite3.connect(str(sale_db))
    conn.row_factory = sqlite3.Row
    try:
        archived_sale_row = conn.execute(
            "SELECT detail_status, last_seen_run_id, price_band FROM listing_current WHERE listing_id='106100333444'"
        ).fetchone()
        sale_log_row = conn.execute(
            "SELECT kind, status FROM crawl_log WHERE kind='on_demand_detail' AND listing_id='106100333444'"
        ).fetchone()
    finally:
        conn.close()
    assert archived_sale_row is not None and archived_sale_row["detail_status"] == "complete"
    assert archived_sale_row["last_seen_run_id"] is None and archived_sale_row["price_band"] is None
    assert sale_log_row is not None and sale_log_row["status"] == "ok"

    # Add to wishlist while drawer is open
    page.locator("#detail-fav-btn").click()
    page.wait_for_function(
        "() => document.getElementById('detail-fav-btn')?.textContent?.includes('已收藏')",
        timeout=5000,
    )
    page.locator("#detail-close-x").click()
    page.wait_for_selector("#detail-drawer", state="hidden", timeout=5000)

    detail_calls_after_first = _detail_crm_calls(_read_crm_calls(call_log_path))

    # Second click on the same sale listing -> archive_hit & 0 extra CRM detail calls
    first_sale_card.click()
    page.wait_for_selector("#detail-drawer:not(.is-hidden) .detail-source-hint", timeout=15000)
    second_sale_detail = captured_details[-1]
    assert second_sale_detail["public_code"] == target_sale_code
    assert second_sale_detail["detail_source"] == "archive_hit"
    detail_calls_after_second = _detail_crm_calls(_read_crm_calls(call_log_path))
    assert detail_calls_after_second == detail_calls_after_first
    page.locator("#detail-close-x").click()

    dom_day = _check_dom_redlines(page)

    # 4. Nighttime (22:30 CST) on SAME context (preserving wishlist in localStorage)
    _set_clock(clock_path, datetime(2026, 12, 7, 22, 30, 0, tzinfo=SHANGHAI))
    h_night = httpx.get(f"{cmf_url}/api/v1/health", timeout=5.0).json()["data"]
    assert h_night["within_window"] is False

    crm_calls_before_night = len(_read_crm_calls(call_log_path))
    tracker_day["allow_sleep_503"] = True

    page.goto(f"{cmf_url}/map", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector("#live-window-banner:not(.is-hidden)", timeout=15000)
    page.wait_for_selector("#live-status-state-card.is-sleep", timeout=15000)
    page.wait_for_timeout(400)

    banner_txt = page.locator("#live-window-banner").inner_text()
    sleep_card_txt = page.locator("#live-status-state-card").inner_text()
    night_bubble_cnt = page.locator(".bubble-circle, .bubble-pill").count()
    crm_calls_after_night_map = len(_read_crm_calls(call_log_path))

    assert "09:00–21:00" in banner_txt
    assert "夜间休眠" in sleep_card_txt and "09:00–21:00" in sleep_card_txt
    assert night_bubble_cnt == 0
    assert crm_calls_after_night_map == crm_calls_before_night

    # Open top-right「心愿单」and click saved archived listing -> opens normally with 0 CRM calls
    page.locator("#wishlist-btn").click()
    page.wait_for_selector("#wishlist-drawer:not(.is-hidden) .wl-card", timeout=10000)
    page.locator(f'.wl-card[data-wl-code="{target_sale_code}"]').click()
    page.wait_for_selector("#detail-drawer:not(.is-hidden) .detail-source-hint", timeout=15000)

    night_detail = captured_details[-1]
    assert night_detail["public_code"] == target_sale_code
    assert night_detail["detail_source"] == "archive_hit"
    detail_title = page.locator("#detail-drawer .detail-title").inner_text()
    assert "翡翠城" in detail_title
    crm_calls_after_night_wl = len(_read_crm_calls(call_log_path))
    assert crm_calls_after_night_wl == crm_calls_before_night

    dom_night = _check_dom_redlines(page)
    ctx.close()

    return {
        "viewport": "1440x900",
        "daytime_14_00": {
            "rental_district_bubbles": rental_bubble_names,
            "rental_cards_count": len(rental_card_titles),
            "rental_parking_excluded": all("车位" not in t for t in rental_card_titles),
            "sale_district_bubbles_count": len(sale_bubbles_resp.get("bubbles", [])),
            "sale_cards_count": len(sale_card_titles),
            "sale_parking_excluded": all("车位" not in t for t in sale_card_titles),
            "clicked_public_code": target_sale_code,
            "first_click_detail_source": first_sale_detail["detail_source"],
            "archive_written_complete": archived_sale_row["detail_status"] == "complete",
            "second_click_detail_source": second_sale_detail["detail_source"],
            "detail_calls_after_first": detail_calls_after_first,
            "detail_calls_after_second": detail_calls_after_second,
            "zero_extra_detail_calls": detail_calls_after_second == detail_calls_after_first,
        },
        "nighttime_22_30": {
            "banner_text": banner_txt,
            "sleep_card_has_window_hint": "09:00–21:00" in sleep_card_txt,
            "bubbles_cleared": night_bubble_cnt == 0,
            "zero_crm_calls_on_map_load": crm_calls_after_night_map == crm_calls_before_night,
            "wishlist_detail_opened": "翡翠城" in detail_title,
            "wishlist_detail_source": night_detail["detail_source"],
            "zero_crm_calls_on_wishlist_detail": crm_calls_after_night_wl == crm_calls_before_night,
            "expected_sleep_503_count": len(tracker_day.get("sleep_503_urls", [])),
        },
        "redlines": {
            "zero_leaks": dom_day["zero_leaks"] and dom_night["zero_leaks"],
            "no_horizontal_overflow": dom_day["no_horizontal_overflow"] and dom_night["no_horizontal_overflow"],
            "zero_ak_in_tiles": all(not t["has_ak"] for t in tracker_day["tile_requests"]),
            "zero_referer_in_tiles": all(not t["referer"] for t in tracker_day["tile_requests"]),
            "zero_referer_in_photos": all(not p["referer"] for p in tracker_day["photo_requests"]),
            "console_errors": tracker_day["console_errors"],
            "page_errors": tracker_day["page_errors"],
            "api_errors": tracker_day["api_errors"],
        },
        "passed": (
            first_sale_detail["detail_source"] == "live_archived"
            and second_sale_detail["detail_source"] == "archive_hit"
            and detail_calls_after_second == detail_calls_after_first
            and night_bubble_cnt == 0
            and crm_calls_after_night_wl == crm_calls_before_night
            and dom_day["zero_leaks"]
            and dom_night["zero_leaks"]
            and dom_day["no_horizontal_overflow"]
            and dom_night["no_horizontal_overflow"]
            and all(not t["has_ak"] for t in tracker_day["tile_requests"])
            and all(not t["referer"] for t in tracker_day["tile_requests"])
            and all(not p["referer"] for p in tracker_day["photo_requests"])
            and len(tracker_day["console_errors"]) == 0
            and len(tracker_day["page_errors"]) == 0
            and len(tracker_day["api_errors"]) == 0
        ),
    }


def _run_mobile_day_and_night(
    browser,
    *,
    cmf_url: str,
    clock_path: Path,
    call_log_path: Path,
    rental_db: Path,
) -> dict[str, Any]:
    _set_clock(clock_path, datetime(2026, 12, 7, 14, 0, 0, tzinfo=SHANGHAI))
    tracker_mob = _new_tracker(allow_sleep_503=False)

    ctx = browser.new_context(
        viewport={"width": 390, "height": 844},
        has_touch=True,
        is_mobile=True,
    )
    page = ctx.new_page()
    _attach_probes(page, tracker_mob)

    captured_details: list[dict[str, Any]] = []

    def _on_resp(resp):
        if resp.status == 200 and "/api/map/listings/" in resp.url:
            try:
                captured_details.append(resp.json().get("data", {}))
            except Exception:
                pass

    page.on("response", _on_resp)

    # The map is the first view. Filters, map and list controls must work by touch.
    for width, height in ((320, 568), (430, 932), (844, 390)):
        page.set_viewport_size({"width": width, "height": height})
        page.goto(f"{cmf_url}/map", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_selector(".bubble-circle", timeout=15000)
        assert page.locator("#list-drawer").get_attribute("data-snap") == "collapsed"
        assert page.locator("#map").bounding_box()["height"] >= 140
        assert page.locator("#mobile-list-view").bounding_box()["width"] >= 44
        assert _check_dom_redlines(page)["no_horizontal_overflow"]
        page.locator("#mobile-list-view").tap()
        page.wait_for_selector(".listing-card", timeout=15000)
        assert page.locator("#list-drawer").get_attribute("data-snap") == "full"
        assert page.locator("#mobile-map-view").is_visible()
        assert _check_dom_redlines(page)["no_horizontal_overflow"]

    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{cmf_url}/map", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector(".bubble-circle", timeout=15000)
    assert page.locator("#filter-backdrop").is_hidden()
    assert page.locator("#map").bounding_box()["height"] > 450
    page.locator("#m-trigger-price").tap()
    budget = page.locator("#filter-popover")
    assert budget.is_visible() and page.locator("#filter-backdrop").is_visible()
    assert budget.bounding_box()["y"] + budget.bounding_box()["height"] <= 845
    page.locator("#pop-done-btn").tap()
    assert budget.is_hidden() and page.locator("#filter-backdrop").is_hidden()

    page.locator("#drawer-handle").tap()
    assert page.locator("#list-drawer").get_attribute("data-snap") == "half"
    assert page.locator("#map").bounding_box()["height"] > 250
    page.locator("#mobile-list-view").tap()
    page.wait_for_selector(".listing-card", timeout=15000)
    page.wait_for_timeout(300)

    rental_card = page.locator("#listings-container .listing-card").first
    target_rental_code = rental_card.get_attribute("data-public-code")
    rental_card.click()
    page.wait_for_selector("#detail-drawer:not(.is-hidden) .detail-source-hint", timeout=15000)
    d_rent_1 = captured_details[-1]
    assert d_rent_1["detail_source"] == "live_archived"

    conn_r = sqlite3.connect(str(rental_db))
    conn_r.row_factory = sqlite3.Row
    try:
        r_row = conn_r.execute(
            "SELECT detail_status FROM listing_current WHERE listing_id='105100111222'"
        ).fetchone()
    finally:
        conn_r.close()
    assert r_row is not None and r_row["detail_status"] == "complete"

    page.locator("#detail-fav-btn").click()
    page.wait_for_function(
        "() => document.getElementById('detail-fav-btn')?.textContent?.includes('已收藏')",
        timeout=5000,
    )
    page.locator("#detail-close-x").click()
    dom_mob_day = _check_dom_redlines(page)

    # Mobile Night (22:30 CST)
    _set_clock(clock_path, datetime(2026, 12, 7, 22, 30, 0, tzinfo=SHANGHAI))
    crm_calls_before_mob_night = len(_read_crm_calls(call_log_path))
    tracker_mob["allow_sleep_503"] = True

    page.goto(f"{cmf_url}/map", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector("#live-window-banner:not(.is-hidden)", timeout=15000)
    page.locator("#mobile-list-view").tap()
    page.wait_for_selector("#live-status-state-card.is-sleep", timeout=15000)
    page.wait_for_timeout(300)

    mob_night_bubbles = page.locator(".bubble-circle, .bubble-pill").count()
    assert mob_night_bubbles == 0
    assert len(_read_crm_calls(call_log_path)) == crm_calls_before_mob_night

    # Open wishlist on mobile & view archived rental detail
    page.locator("#wishlist-btn").click()
    page.wait_for_selector("#wishlist-drawer:not(.is-hidden) .wl-card", timeout=10000)
    page.locator(f'.wl-card[data-wl-code="{target_rental_code}"]').click()
    page.wait_for_selector("#detail-drawer:not(.is-hidden) .detail-source-hint", timeout=15000)
    d_rent_night = captured_details[-1]
    assert d_rent_night["detail_source"] == "archive_hit"
    assert len(_read_crm_calls(call_log_path)) == crm_calls_before_mob_night

    dom_mob_night = _check_dom_redlines(page)
    ctx.close()

    return {
        "viewport": "390x844 (has_touch=True)",
        "mobile_layout_viewports": ["320x568", "390x844", "430x932", "844x390"],
        "daytime_rental_code": target_rental_code,
        "daytime_first_detail_source": d_rent_1["detail_source"],
        "nighttime_bubbles_cleared": mob_night_bubbles == 0,
        "nighttime_wishlist_detail_source": d_rent_night["detail_source"],
        "nighttime_zero_crm_calls": len(_read_crm_calls(call_log_path)) == crm_calls_before_mob_night,
        "no_horizontal_overflow": dom_mob_day["no_horizontal_overflow"] and dom_mob_night["no_horizontal_overflow"],
        "zero_leaks": dom_mob_day["zero_leaks"] and dom_mob_night["zero_leaks"],
        "zero_ak_in_tiles": all(not t["has_ak"] for t in tracker_mob["tile_requests"]),
        "zero_referer_in_tiles": all(not t["referer"] for t in tracker_mob["tile_requests"]),
        "zero_referer_in_photos": all(not p["referer"] for p in tracker_mob["photo_requests"]),
        "console_errors": tracker_mob["console_errors"],
        "page_errors": tracker_mob["page_errors"],
        "api_errors": tracker_mob["api_errors"],
        "passed": (
            d_rent_1["detail_source"] == "live_archived"
            and d_rent_night["detail_source"] == "archive_hit"
            and mob_night_bubbles == 0
            and len(_read_crm_calls(call_log_path)) == crm_calls_before_mob_night
            and dom_mob_day["no_horizontal_overflow"]
            and dom_mob_night["no_horizontal_overflow"]
            and dom_mob_day["zero_leaks"]
            and dom_mob_night["zero_leaks"]
            and all(not t["has_ak"] for t in tracker_mob["tile_requests"])
            and all(not t["referer"] for t in tracker_mob["tile_requests"])
            and all(not p["referer"] for p in tracker_mob["photo_requests"])
            and len(tracker_mob["console_errors"]) == 0
            and len(tracker_mob["page_errors"]) == 0
            and len(tracker_mob["api_errors"]) == 0
        ),
    }


def _run_e2e_main() -> int:
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix="cmf_live_e2e_", ignore_cleanup_errors=True) as tmp_str:
        tmp_dir = Path(tmp_str)
        geo_db = tmp_dir / "geo_master.sqlite3"
        icm_db = tmp_dir / "internal_code_map.sqlite3"
        share_db = tmp_dir / "share_collections.sqlite3"
        missing_idx = tmp_dir / "nonexistent_public_index.sqlite3"
        forbidden_icm_8030 = tmp_dir / "forbidden_8030_icm.sqlite3"
        rental_db = tmp_dir / "rental_archive.sqlite3"
        sale_db = tmp_dir / "sale_archive.sqlite3"
        clock_path = tmp_dir / "clock.json"
        call_log_path = tmp_dir / "crm_calls.jsonl"

        _seed_temp_geo_master(geo_db)
        _set_clock(clock_path, datetime(2026, 12, 7, 14, 0, 0, tzinfo=SHANGHAI))
        call_log_path.write_text("", encoding="utf-8")
        publication = tmp_dir / "publication.json"
        media = {"cover": True, "floor_plan": True, "gallery": True}
        publication.write_text(json.dumps({
            "version": 1,
            "default_decision": "deny",
            "listings": {
                "rental": {key: {"decision": "approved", "images": media} for key in
                           ("105100111222", "TG9900112233", "105100333444")},
                "sale": {key: {"decision": "approved", "images": media} for key in
                         ("106100333444", "106100555666")},
            },
        }), encoding="utf-8")

        crm_port = _find_free_port()
        cmf_port = _find_free_port()
        crm_url = f"http://127.0.0.1:{crm_port}"
        cmf_url = f"http://127.0.0.1:{cmf_port}"

        crm_env = os.environ.copy()
        crm_env["CC_UPSTREAM_PROFILE"] = "unconfigured"
        crm_env["CC_RENTAL_ARCHIVE_ENABLED"] = "0"
        crm_env["CC_SALE_ARCHIVE_ENABLED"] = "0"
        crm_env["CC_COMMERCIAL_RENTAL_ARCHIVE_ENABLED"] = "0"
        crm_env["CC_COMMERCIAL_SALE_ARCHIVE_ENABLED"] = "0"
        crm_env["CC_SESSION_WATCHDOG_ENABLED"] = "0"
        crm_env["CC_FEATURED_PUSH_ENABLED"] = "0"
        crm_env["CC_QR_LOGIN_AUTO_START"] = "0"
        crm_env["CC_RENTAL_ARCHIVE_DB_PATH"] = str(rental_db)
        crm_env["CC_SALE_ARCHIVE_DB_PATH"] = str(sale_db)
        crm_env["CC_CLIENT_MAP_GEO_MASTER_DB_PATH"] = str(geo_db)
        crm_env["CC_CLIENT_MAP_INTERNAL_CODE_MAP_DB_PATH"] = str(icm_db)
        crm_env["CC_CLIENT_MAP_SHARE_DB_PATH"] = str(share_db)
        crm_env["CC_CLIENT_MAP_PUBLICATION_FILE"] = str(publication)
        crm_env["CC_LIVE_MAP_ENABLED"] = "1"
        crm_env["CC_LIVE_MAP_INTERNAL_TOKEN"] = INTERNAL_TOKEN
        crm_env["CC_LIVE_MAP_WINDOW_START"] = "09:00"
        crm_env["CC_LIVE_MAP_WINDOW_END"] = "21:00"
        crm_env["PYTHONPATH"] = str(CRM_ROOT)

        cmf_env = os.environ.copy()
        cmf_env["CMF_GEO_MASTER_DB_PATH"] = str(geo_db)
        cmf_env["CMF_PUBLIC_INDEX_DB_PATH"] = str(missing_idx)
        cmf_env["CMF_INTERNAL_CODE_MAP_DB_PATH"] = str(forbidden_icm_8030)
        cmf_env["CMF_SHARE_DB_PATH"] = str(share_db)
        cmf_env["CMF_LIVE_CRM_BASE_URL"] = crm_url
        cmf_env["CMF_LIVE_CRM_INTERNAL_TOKEN"] = INTERNAL_TOKEN
        cmf_env["CMF_RATE_LIMIT_ENABLED"] = "false"
        cmf_env["PYTHONPATH"] = str(SERVICE_ROOT)

        crm_proc = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--serve-crm",
                "--port",
                str(crm_port),
                "--clock-file",
                str(clock_path),
                "--call-log",
                str(call_log_path),
            ],
            cwd=str(CRM_ROOT),
            env=crm_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        cmf_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(cmf_port),
                "--log-level",
                "warning",
            ],
            cwd=str(SERVICE_ROOT),
            env=cmf_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        try:
            _wait_for_server(f"{crm_url}/api/v1/health", timeout_sec=25.0)
            _wait_for_server(f"{cmf_url}/api/v1/health", timeout_sec=25.0)

            health_day = httpx.get(f"{cmf_url}/api/v1/health", timeout=5.0).json()["data"]
            assert health_day["mode"] == "live_crm" and health_day["within_window"] is True

            with sync_playwright() as pw:
                browser = _launch_browser(pw)
                desktop_res = _run_desktop_day_and_night(
                    browser,
                    cmf_url=cmf_url,
                    clock_path=clock_path,
                    call_log_path=call_log_path,
                    rental_db=rental_db,
                    sale_db=sale_db,
                )
                mobile_res = _run_mobile_day_and_night(
                    browser,
                    cmf_url=cmf_url,
                    clock_path=clock_path,
                    call_log_path=call_log_path,
                    rental_db=rental_db,
                )
                browser.close()
        finally:
            for p in (cmf_proc, crm_proc):
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()

        all_calls = _read_crm_calls(call_log_path)
        assert not forbidden_icm_8030.exists(), "8030 must never create or touch internal_code_map.sqlite3"
        assert not missing_idx.exists(), "8030 Live Mode must never create or require public_map_index.sqlite3"

        overall_passed = bool(
            health_day.get("mode") == "live_crm"
            and desktop_res.get("passed")
            and mobile_res.get("passed")
        )
        report = {
            "phase": "client-map-live-mode-e2e",
            "verified_at_utc": datetime.now(UTC).isoformat(),
            "real_crm_requests_made": 0,
            "synthetic_crm_calls_total": len(all_calls),
            "synthetic_crm_detail_calls_total": _detail_crm_calls(all_calls),
            "client_map_health_day": {
                "mode": health_day.get("mode"),
                "status": health_day.get("status"),
                "within_window": health_day.get("within_window"),
                "public_index_ready": health_day.get("public_index_ready"),
                "geo_master_ready": health_day.get("geo_master_ready"),
            },
            "isolation_8030_zero_icm_touch": not forbidden_icm_8030.exists(),
            "desktop_1440x900": desktop_res,
            "mobile_390x844": mobile_res,
            "overall_passed": overall_passed,
        }

        sys.path.insert(0, str(SERVICE_ROOT))
        from app.domain.sanitize import scan_sensitive_leaks

        leaks = scan_sensitive_leaks(
            report,
            forbidden_literals=[INTERNAL_TOKEN, *RAW_SYNTHETIC_IDS],
        )
        assert leaks == [], f"Sensitive leak detected in acceptance report: {leaks}"

        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if overall_passed else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve-crm", action="store_true")
    parser.add_argument("--port", type=int, default=8020)
    parser.add_argument("--clock-file", type=str, default="")
    parser.add_argument("--call-log", type=str, default="")
    args = parser.parse_args()
    if args.serve_crm:
        return _run_synthetic_crm_server(args)
    return _run_e2e_main()


if __name__ == "__main__":
    raise SystemExit(main())
