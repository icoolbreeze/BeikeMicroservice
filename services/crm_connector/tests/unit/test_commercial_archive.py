from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from app.application.commercial_archive import (
    CommercialArchiveRunner,
    SKIP_AUTH_REQUIRED,
    SKIP_OUTSIDE_WINDOW,
    SKIP_RATE_LIMITED,
)
from app.domain.errors import AuthenticationRequiredError, UpstreamRateLimitedError
from app.domain.models import (
    COMMERCIAL_DEL_TYPE_BY_PAIR,
    CommercialListing,
    CommercialListingDetail,
    CommercialListingFilters,
    CommercialListingPage,
    CommercialPhoto,
    ConnectionState,
    ConnectionStatus,
)
from app.infrastructure.commercial_archive_plan import (
    CITYWIDE_SCOPE_ID,
    CommercialArchiveCursor,
    last_page,
)
from app.infrastructure.commercial_archive_store import (
    CommercialArchiveStore,
    DETAIL_STATUS_NONE,
)
from app.infrastructure.settings import Settings, load_settings


DAYTIME = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)  # 14:00 Asia/Shanghai
NIGHTTIME = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)  # 23:00 Asia/Shanghai


def _listing(
    raw_id: str,
    *,
    trade_type: str = "rental",
    property_type: str = "office",
    district_id: str | None = "23009111",
    area_sqm: float = 80.0,
    monthly_rent: float | None = 12000.0,
    total_price: float | None = None,
    community: str = "天府商业中心",
) -> CommercialListing:
    del_type = COMMERCIAL_DEL_TYPE_BY_PAIR[(trade_type, property_type)]
    return CommercialListing(
        listing_id=f"{trade_type}:{property_type}:{raw_id}",
        raw_listing_id=raw_id,
        trade_type=trade_type,
        property_type=property_type,
        del_type=del_type,
        district_id=district_id,
        community=community,
        area_sqm=area_sqm,
        monthly_rent_yuan=monthly_rent if trade_type == "rental" else None,
        total_price_yuan=total_price if trade_type == "sale" else None,
        title_image_url=f"https://img.ljcdn.com/{trade_type}/{raw_id}_cover.jpg",
        floor_plan_image_url=f"https://img.ljcdn.com/{trade_type}/{raw_id}_fp.jpg",
    )


class _StubCommercialService:
    def __init__(self) -> None:
        self.search_calls: list[CommercialListingFilters] = []
        self.detail_calls: list[tuple[str, str, str | None, int | None]] = []
        self.search_handler = None
        self.detail_handler = None
        self.connection_state = ConnectionState.READY

    def connection_status(self) -> ConnectionStatus:
        return ConnectionStatus(
            state=self.connection_state,
            message="ok",
            bound_employee_principal="emp-1",
            mcp_transport="http",
            checked_at=DAYTIME,
        )

    def search_commercial_listings(self, filters: CommercialListingFilters) -> CommercialListingPage:
        self.search_calls.append(filters)
        if self.search_handler is None:
            return CommercialListingPage((), filters.trade_type, filters.page, filters.page_size, 0, False, "req-0")
        return self.search_handler(filters)

    def get_commercial_listing_detail(
        self,
        listing_id: str,
        *,
        trade_type: str,
        property_type: str | None = None,
        del_type: int | None = None,
    ) -> CommercialListingDetail:
        self.detail_calls.append((trade_type, listing_id, property_type, del_type))
        if self.detail_handler is None:
            return CommercialListingDetail(
                listing_id=listing_id,
                raw_listing_id=listing_id.split(":")[-1],
                trade_type=trade_type,
                property_type=property_type or "office",
                del_type=del_type,
                photos=(
                    CommercialPhoto(url=f"https://img.ljcdn.com/{listing_id}.jpg", kind="real_photo", room_name="外景图"),
                ),
            )
        return self.detail_handler(
            listing_id, trade_type=trade_type, property_type=property_type, del_type=del_type
        )


def _settings(
    tmp_path,
    *,
    enabled_rental: bool = True,
    enabled_sale: bool = True,
    ttl_days: int = 14,
    page_size: int = 2,
    max_pages: int = 0,
) -> Settings:
    return Settings(
        upstream_profile="kecom-prod",
        commercial_rental_archive_enabled=enabled_rental,
        commercial_rental_archive_db_path=str(tmp_path / "commercial_rental.sqlite3"),
        commercial_rental_archive_detail_ttl_days=ttl_days,
        commercial_rental_archive_list_delay_min_seconds=0.0,
        commercial_rental_archive_list_delay_max_seconds=0.0,
        commercial_rental_archive_detail_delay_min_seconds=0.0,
        commercial_rental_archive_detail_delay_max_seconds=0.0,
        commercial_rental_archive_pause_seconds_min=0.0,
        commercial_rental_archive_pause_seconds_max=0.0,
        commercial_rental_archive_page_size=page_size,
        commercial_rental_archive_max_pages_per_unit=max_pages,
        commercial_sale_archive_enabled=enabled_sale,
        commercial_sale_archive_db_path=str(tmp_path / "commercial_sale.sqlite3"),
        commercial_sale_archive_detail_ttl_days=ttl_days,
        commercial_sale_archive_list_delay_min_seconds=0.0,
        commercial_sale_archive_list_delay_max_seconds=0.0,
        commercial_sale_archive_detail_delay_min_seconds=0.0,
        commercial_sale_archive_detail_delay_max_seconds=0.0,
        commercial_sale_archive_pause_seconds_min=0.0,
        commercial_sale_archive_pause_seconds_max=0.0,
        commercial_sale_archive_page_size=page_size,
        commercial_sale_archive_max_pages_per_unit=max_pages,
        commercial_rate_limit_backoff_seconds=300.0,
        commercial_rate_limit_max_backoff_seconds=900.0,
    )


def test_commercial_defaults_and_citywide_plan_no_1000_cap(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("CC_COMMERCIAL_RENTAL_ARCHIVE_ENABLED", raising=False)
    monkeypatch.delenv("CC_COMMERCIAL_SALE_ARCHIVE_ENABLED", raising=False)
    defaults = load_settings()
    assert defaults.commercial_rental_archive_enabled is False
    assert defaults.commercial_sale_archive_enabled is False
    assert defaults.commercial_rental_archive_page_size == 50
    assert defaults.commercial_sale_archive_page_size == 50
    assert defaults.commercial_rental_archive_max_pages_per_unit == 0

    # Repro #4: no 1000 cap -> 12530 items at 20/page needs 627 pages (> page 50), at 50/page needs 251 pages
    assert last_page(12530, 20) == 627
    assert last_page(12530, 50) == 251

    svc = _StubCommercialService()
    runner = CommercialArchiveRunner(
        _settings(tmp_path, enabled_rental=True),
        svc,
        CommercialArchiveStore(tmp_path / "commercial_rental.sqlite3", trade_type="rental"),
        trade_type="rental",
        sleep=lambda _: None,
        now=lambda: NIGHTTIME,
    )
    tick = runner.run_tick()
    assert tick.did_work is False
    assert tick.skipped_reason == SKIP_OUTSIDE_WINDOW
    assert svc.search_calls == []


def test_commercial_citywide_four_types_ttl_and_detail_rescan(tmp_path) -> None:
    clock = [DAYTIME]
    svc = _StubCommercialService()
    rent_value = 12000.0

    def search_handler(filters: CommercialListingFilters) -> CommercialListingPage:
        assert filters.district_id is None  # citywide crawl never sends fake residential/Beijing district
        if filters.property_type == "office":
            rows = [
                _listing("90001", trade_type="rental", property_type="office", monthly_rent=rent_value),
                _listing("90002", trade_type="rental", property_type="office", monthly_rent=22000.0),
                _listing("90003", trade_type="rental", property_type="office", monthly_rent=9000.0),
            ]
        else:
            rows = [
                _listing("90001", trade_type="rental", property_type="shop", monthly_rent=18000.0),
            ]
        start = (filters.page - 1) * filters.page_size
        chunk = tuple(rows[start : start + filters.page_size])
        return CommercialListingPage(
            items=chunk,
            trade_type="rental",
            page=filters.page,
            page_size=filters.page_size,
            total=len(rows),
            has_more=start + len(chunk) < len(rows),
            request_id=f"req-p{filters.page}",
        )

    def detail_handler(listing_id: str, *, trade_type: str, property_type: str | None, del_type: int | None) -> CommercialListingDetail:
        return CommercialListingDetail(
            listing_id=listing_id,
            raw_listing_id=listing_id.split(":")[-1],
            trade_type=trade_type,
            property_type=property_type or "office",
            del_type=del_type,
            photos=(CommercialPhoto(url=f"https://img.ljcdn.com/{listing_id}.jpg", kind="real_photo", room_name="门头"),),
            floor_plan_image_url=f"https://img.ljcdn.com/{listing_id}_fp.jpg",
        )

    svc.search_handler = search_handler
    svc.detail_handler = detail_handler

    store = CommercialArchiveStore(tmp_path / "commercial_rental.sqlite3", trade_type="rental")
    runner = CommercialArchiveRunner(
        _settings(tmp_path, ttl_days=14),
        svc,
        store,
        trade_type="rental",
        sleep=lambda _: None,
        now=lambda: clock[0],
        uniform=lambda lo, _: lo,
    )

    # Office page 1 -> 2 details -> Office page 2 -> 1 detail -> cursor moves to shop!
    t1 = runner.run_tick()
    assert t1.pages_done == 1
    assert t1.cursor.resolved_property_type == "office"
    assert t1.cursor.page == 2
    assert t1.cursor.pending_detail_ids == ("rental:office:90001", "rental:office:90002")

    assert runner.run_tick().detail_listing_id == "rental:office:90001"
    assert runner.run_tick().detail_listing_id == "rental:office:90002"
    t4 = runner.run_tick()  # Office page 2 completes office unit -> switches to shop
    assert t4.cursor.resolved_property_type == "shop"
    assert t4.cursor.pending_detail_ids == ("rental:office:90003",)
    assert runner.run_tick().detail_listing_id == "rental:office:90003"

    # Now shop page 1 (same raw_listing_id 90001, different property_type="shop") -> cycles back to office
    t6 = runner.run_tick()
    assert t6.cursor.resolved_property_type == "office"
    assert t6.cursor.pending_detail_ids == ("rental:shop:90001",)
    assert runner.run_tick().detail_listing_id == "rental:shop:90001"

    # Both office 90001 and shop 90001 co-exist cleanly in store with real district_id (not city:510100)
    assert store.counts() == (4, 4)
    assert store.property_type_counts() == {"office": 3, "shop": 1}
    assert store.get_listing("rental:office:90001").district_id == "23009111"
    assert store.get_listing("rental:shop:90001").district_id == "23009111"

    # Re-scan office within TTL & unchanged -> ZERO detail calls
    svc.detail_calls.clear()
    clock[0] = clock[0] + timedelta(days=2)
    runner.run_tick()
    runner.run_tick()
    assert svc.detail_calls == []

    # Price change on office 90001 triggers only its detail re-fetch
    rent_value = 15000.0
    clock[0] = clock[0] + timedelta(days=5)
    store.save_cursor(CommercialArchiveCursor(trade_type="rental", property_type="office"), clock[0])
    runner3 = CommercialArchiveRunner(
        _settings(tmp_path, ttl_days=14),
        svc,
        store,
        trade_type="rental",
        sleep=lambda _: None,
        now=lambda: clock[0],
        uniform=lambda lo, _: lo,
    )
    runner3.run_tick()
    assert runner3.run_tick().detail_listing_id == "rental:office:90001"
    assert svc.detail_calls == [("rental", "rental:office:90001", "office", 13)]


def test_commercial_integrity_guards_prevent_wrong_deactivation_and_scope_correctly(tmp_path) -> None:
    svc = _StubCommercialService()
    store = CommercialArchiveStore(tmp_path / "commercial_sale.sqlite3", trade_type="sale")
    runner = CommercialArchiveRunner(
        _settings(tmp_path, page_size=2),
        svc,
        store,
        trade_type="sale",
        sleep=lambda _: None,
        now=lambda: DAYTIME,
        uniform=lambda lo, _: lo,
    )

    # Seed active office (S1, S2) and shop (SH1) with real Chengdu district IDs
    def seed_search(f: CommercialListingFilters) -> CommercialListingPage:
        if f.property_type == "office":
            return CommercialListingPage(
                items=(
                    _listing("S1", trade_type="sale", property_type="office", district_id="23009111", total_price=3000000.0),
                    _listing("S2", trade_type="sale", property_type="office", district_id="23009112", total_price=5000000.0),
                ),
                trade_type="sale",
                page=1,
                page_size=2,
                total=2,
                has_more=False,
                request_id="seed-off",
            )
        return CommercialListingPage(
            items=(
                _listing("SH1", trade_type="sale", property_type="shop", district_id="23009113", total_price=2000000.0),
            ),
            trade_type="sale",
            page=1,
            page_size=2,
            total=1,
            has_more=False,
            request_id="seed-shop",
        )

    svc.search_handler = seed_search
    runner.run_tick()  # office page 1
    runner.run_tick()  # detail S1
    runner.run_tick()  # detail S2
    runner.run_tick()  # shop page 1
    runner.run_tick()  # detail SH1
    assert store.counts() == (3, 3)

    def reset_office_runner(*, max_pages: int = 0) -> CommercialArchiveRunner:
        store.save_cursor(CommercialArchiveCursor(trade_type="sale", property_type="office"), DAYTIME)
        return CommercialArchiveRunner(
            _settings(tmp_path, page_size=2, max_pages=max_pages),
            svc,
            store,
            trade_type="sale",
            sleep=lambda _: None,
            now=lambda: DAYTIME,
            uniform=lambda lo, _: lo,
        )

    # 1) Empty scan -> no deactivate
    r = reset_office_runner()
    svc.search_handler = lambda f: CommercialListingPage((), "sale", 1, 2, 0, False, "empty")
    r.run_tick()
    assert store.counts() == (3, 3)
    assert store.latest_run().abort_reason == "empty_scan_no_deactivate"
    assert store.latest_run_coverage_status() == "partial"

    # 2) Early empty page (page 1 has items, page 2 is empty despite total=4) -> no deactivate
    r = reset_office_runner()
    svc.search_handler = lambda f: (
        CommercialListingPage((_listing("S1", trade_type="sale", property_type="office", total_price=3000000.0),), "sale", 1, 2, 4, True, "p1")
        if f.page == 1
        else CommercialListingPage((), "sale", 2, 2, 4, False, "p2-empty")
    )
    r.run_tick()  # page 1
    r.run_tick()  # page 2 (empty)
    assert store.counts() == (3, 3)
    assert store.latest_run().abort_reason == "early_empty_page_no_deactivate"
    assert store.latest_run_coverage_status() == "partial"

    # 3) Duplicate page (page 2 repeats S1, S2 from page 1) -> stops advancing, partial, no deactivate
    r = reset_office_runner()
    svc.search_handler = lambda f: CommercialListingPage(
        (
            _listing("S1", trade_type="sale", property_type="office", total_price=3000000.0),
            _listing("S2", trade_type="sale", property_type="office", total_price=5000000.0),
        ),
        "sale",
        f.page,
        2,
        4,
        f.page == 1,
        f"dup-p{f.page}",
    )
    r.run_tick()
    t_dup = r.run_tick()
    assert t_dup.cursor.resolved_property_type == "shop"  # stopped loop and moved on
    assert store.counts() == (3, 3)
    assert store.latest_run().abort_reason == "duplicate_page_no_deactivate"
    assert store.latest_run_coverage_status() == "partial"

    # 4) Total changed across pages (total=3 on p1 -> total=4 on p2) -> partial, no deactivate
    r = reset_office_runner()
    svc.search_handler = lambda f: (
        CommercialListingPage(
            (
                _listing("S1", trade_type="sale", property_type="office", total_price=3000000.0),
                _listing("S2", trade_type="sale", property_type="office", total_price=5000000.0),
            ),
            "sale",
            1,
            2,
            3,
            True,
            "tc-1",
        )
        if f.page == 1
        else CommercialListingPage(
            (_listing("S3", trade_type="sale", property_type="office", total_price=4000000.0),),
            "sale",
            2,
            2,
            4,
            False,
            "tc-2",
        )
    )
    r.run_tick()  # p1
    r.run_tick()  # p2
    assert store.counts() == (4, 4)
    assert store.latest_run().abort_reason == "total_changed_no_deactivate"
    assert store.latest_run_coverage_status() == "partial"

    # 5) Unique IDs shortfall (total=3, p1=S1,S1; p2=S2 -> 2 unique < 3)
    r = reset_office_runner()
    svc.search_handler = lambda f: (
        CommercialListingPage(
            (
                _listing("S1", trade_type="sale", property_type="office", total_price=3000000.0),
                _listing("S1", trade_type="sale", property_type="office", total_price=3000000.0),
            ),
            "sale",
            1,
            2,
            3,
            True,
            "sf-1",
        )
        if f.page == 1
        else CommercialListingPage(
            (_listing("S2", trade_type="sale", property_type="office", total_price=5000000.0),),
            "sale",
            2,
            2,
            3,
            False,
            "sf-2",
        )
    )
    r.run_tick()
    r.run_tick()
    assert store.counts() == (4, 4)
    assert store.latest_run().abort_reason == "incomplete_unique_ids_no_deactivate"
    assert store.latest_run_coverage_status() == "partial"

    # 6) Configurable scan cap marks partial and never deactivates
    r = reset_office_runner(max_pages=1)
    svc.search_handler = lambda f: CommercialListingPage(
        (
            _listing("S1", trade_type="sale", property_type="office", total_price=3000000.0),
            _listing("S2", trade_type="sale", property_type="office", total_price=5000000.0),
        ),
        "sale",
        1,
        2,
        10,
        True,
        "cap-1",
    )
    r.run_tick()
    assert store.counts() == (4, 4)
    assert store.latest_run().abort_reason == "scan_cap_partial_no_deactivate"
    assert store.latest_run_coverage_status() == "partial"

    # 7) Interrupted/restarted mid-unit -> load_cursor marks unit_resumed=True -> no deactivate
    r = reset_office_runner()
    svc.search_handler = lambda f: (
        CommercialListingPage(
            (
                _listing("S1", trade_type="sale", property_type="office", total_price=3000000.0),
                _listing("S2", trade_type="sale", property_type="office", total_price=5000000.0),
            ),
            "sale",
            1,
            2,
            3,
            True,
            "resume-p1",
        )
        if f.page == 1
        else CommercialListingPage(
            (_listing("S3", trade_type="sale", property_type="office", total_price=4000000.0),),
            "sale",
            2,
            2,
            3,
            False,
            "resume-p2",
        )
    )
    r.run_tick()  # page 1 leaves run_id open
    restarted_runner = CommercialArchiveRunner(
        _settings(tmp_path, page_size=2),
        svc,
        store,
        trade_type="sale",
        sleep=lambda _: None,
        now=lambda: DAYTIME,
        uniform=lambda lo, _: lo,
    )
    restarted_runner.run_tick()  # page 2 completes after restart
    assert store.counts() == (4, 4)
    assert store.latest_run().abort_reason == "resumed_no_deactivate"
    assert store.latest_run_coverage_status() == "partial"

    # 8) Genuinely complete citywide office scan with ONLY S1 deactivates S2 & S3 (despite real district_id != city:510100),
    #    and NEVER touches shop listing SH1!
    r = reset_office_runner()
    svc.search_handler = lambda f: CommercialListingPage(
        (_listing("S1", trade_type="sale", property_type="office", district_id="23009111", total_price=3000000.0),),
        "sale",
        1,
        2,
        1,
        False,
        "full-office-1",
    )
    r.run_tick()
    assert store.latest_run().abort_reason is None
    assert store.latest_run_coverage_status() == "full"
    assert store.get_listing("sale:office:S1").is_active is True
    assert store.get_listing("sale:office:S2").is_active is False
    assert store.get_listing("sale:office:S3").is_active is False
    assert store.get_listing("sale:shop:SH1").is_active is True


def test_commercial_rate_limit_backoff_and_legacy_db_migration(tmp_path) -> None:
    # Create a legacy pre-fix SQLite DB missing coverage_status / unit_total_changed and with legacy cursor
    db_path = tmp_path / "commercial_rental.sqlite3"
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE listing_current (
                listing_id TEXT PRIMARY KEY, raw_listing_id TEXT NOT NULL, trade_type TEXT NOT NULL,
                property_type TEXT, source_system TEXT NOT NULL DEFAULT 'listing-de.ke.com',
                district_id TEXT, price_band TEXT, community TEXT,
                payload_json TEXT NOT NULL, content_hash TEXT NOT NULL,
                detail_status TEXT NOT NULL DEFAULT 'none', detail_captured_at TEXT,
                first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
                last_seen_run_id INTEGER, is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE listing_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT, listing_id TEXT NOT NULL, raw_listing_id TEXT NOT NULL,
                trade_type TEXT NOT NULL, source_system TEXT NOT NULL DEFAULT 'listing-de.ke.com',
                captured_at TEXT NOT NULL, captured_run_id INTEGER, content_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );
            CREATE TABLE crawl_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, trade_type TEXT NOT NULL,
                source_system TEXT NOT NULL DEFAULT 'listing-de.ke.com', status TEXT NOT NULL,
                district_id TEXT, price_band TEXT, started_at TEXT NOT NULL, finished_at TEXT,
                pages_done INTEGER NOT NULL DEFAULT 0, items_seen INTEGER NOT NULL DEFAULT 0,
                request_count INTEGER NOT NULL DEFAULT 0, detail_count INTEGER NOT NULL DEFAULT 0,
                abort_reason TEXT
            );
            CREATE TABLE crawl_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, requested_at TEXT NOT NULL,
                kind TEXT NOT NULL, listing_id TEXT, status TEXT NOT NULL, note TEXT
            );
            CREATE TABLE district_cursor (
                id INTEGER PRIMARY KEY CHECK (id = 1), trade_type TEXT NOT NULL, district_index INTEGER NOT NULL,
                property_type TEXT, price_band TEXT, area_band TEXT, extra_filters TEXT NOT NULL DEFAULT '[]',
                pending_units TEXT NOT NULL DEFAULT '[]', page INTEGER NOT NULL, run_id INTEGER,
                seen_ids TEXT NOT NULL DEFAULT '[]', pending_detail_ids TEXT NOT NULL DEFAULT '[]',
                detail_run_id INTEGER, unit_total INTEGER, unit_resumed INTEGER NOT NULL DEFAULT 0,
                paused_until TEXT, consecutive_errors INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL
            );
            CREATE TABLE daily_counters (
                local_date TEXT PRIMARY KEY, request_count INTEGER NOT NULL DEFAULT 0, detail_count INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO district_cursor (id, trade_type, district_index, property_type, price_band, page, run_id, updated_at)
            VALUES (1, 'rental', 5, NULL, '0:3000', 3, 99, '2026-11-30T00:00:00Z');
            """
        )

    store = CommercialArchiveStore(str(db_path), trade_type="rental")
    migrated_cursor = store.load_cursor()
    assert migrated_cursor is not None
    assert migrated_cursor.resolved_property_type == "office"
    assert migrated_cursor.page == 1
    assert migrated_cursor.district_id == CITYWIDE_SCOPE_ID
    assert migrated_cursor.unit_resumed is True

    svc = _StubCommercialService()
    clock = [DAYTIME]
    runner = CommercialArchiveRunner(
        _settings(tmp_path), svc, store, trade_type="rental", sleep=lambda _: None, now=lambda: clock[0]
    )
    svc.search_handler = lambda _: (_ for _ in ()).throw(
        UpstreamRateLimitedError("429", retry_after_seconds=420.0)
    )
    t_429 = runner.run_tick()
    assert t_429.did_work is False
    assert t_429.skipped_reason == SKIP_RATE_LIMITED
    assert t_429.cursor.consecutive_errors == 1
    assert t_429.cursor.paused_until == (DAYTIME + timedelta(seconds=420.0)).isoformat()

    calls_before = len(svc.search_calls)
    clock[0] = DAYTIME + timedelta(seconds=60)
    t_paused = runner.run_tick()
    assert t_paused.skipped_reason == SKIP_RATE_LIMITED
    assert len(svc.search_calls) == calls_before

    clock[0] = DAYTIME + timedelta(seconds=421)
    svc.search_handler = lambda _: (_ for _ in ()).throw(
        UpstreamRateLimitedError("429", retry_after_seconds=10.0)
    )
    t_429_2 = runner.run_tick()
    assert t_429_2.skipped_reason == SKIP_RATE_LIMITED
    assert t_429_2.cursor.consecutive_errors == 2
    assert t_429_2.cursor.paused_until == (clock[0] + timedelta(seconds=600.0)).isoformat()

    clock[0] = clock[0] + timedelta(seconds=601)
    svc.search_handler = lambda _: (_ for _ in ()).throw(AuthenticationRequiredError("401"))
    t_auth = runner.run_tick()
    assert t_auth.skipped_reason == SKIP_AUTH_REQUIRED
    assert t_auth.cursor.unit_resumed is True


def test_commercial_partitions_real_clamped_window_and_continues_after_restart(tmp_path):
    """A server repeating row 951..1000 on page 21 must still archive later rows."""
    from dataclasses import replace
    rows = [_listing(str(i), monthly_rent=float((i * 7919) % 1800 + 1)) for i in range(1800)]
    service = _StubCommercialService()
    def search(filters):
        selected = rows
        if filters.price_band:
            lo, hi = map(float, filters.price_band.split("-"))
            selected = [r for r in selected if lo <= r.monthly_rent_yuan <= hi]
        offset = min((filters.page - 1) * filters.page_size, 1000 - filters.page_size)
        chunk = tuple(selected[offset:offset + filters.page_size])
        return CommercialListingPage(chunk, "rental", filters.page, filters.page_size, len(selected),
                                     offset + len(chunk) < len(selected), "request")
    service.search_handler = search
    cfg = replace(_settings(tmp_path, page_size=50), commercial_rental_archive_detail_daily_cap=1)
    store = CommercialArchiveStore(tmp_path / "partition.sqlite3", trade_type="rental")
    def create():
        return CommercialArchiveRunner(cfg, service, store, trade_type="rental",
                                       now=lambda: DAYTIME, sleep=lambda _:None, uniform=lambda a,b:0)
    runner = create()
    for tick in range(400):
        result = runner.run_tick()
        if tick == 4:
            runner = create()  # persisted child queue survives a process restart
        if result.cursor.resolved_property_type == "shop":
            break
    else:
        pytest.fail("partition tree did not finish within bounded requests")
    assert store.counts() == (1800, 1800)
    assert store.get_listing("rental:office:1799") is not None
    assert any(f.price_band for f in service.search_calls)
    assert max(f.page for f in service.search_calls) <= 20
    with sqlite3.connect(store.db_path) as conn:
        parent = conn.execute("select coverage_status,abort_reason from crawl_runs where id=1").fetchone()
        assert parent == ("partial", "partitioned_result_window_no_deactivate")


def test_commercial_dense_price_uses_area_and_split_boundaries_have_no_gaps():
    from decimal import Decimal
    from app.infrastructure.commercial_archive_plan import CommercialArchiveUnit
    from app.infrastructure.commercial_archive_partition import split_unit
    unit = CommercialArchiveUnit(property_type="shop", price_band="5000-5000.01")
    children = split_unit(unit, [_listing("x", monthly_rent=5000, area_sqm=88.75)], trade_type="rental")
    assert len(children) == 2
    assert all(child.price_band == unit.price_band for child in children)
    a, b = [tuple(map(Decimal, child.area_band.split("-"))) for child in children]
    assert a[0] == 0 and a[1] == b[0] and b[1] == Decimal("999999999999")
    assert all(any(lo <= v <= hi for lo,hi in (a,b)) for v in [Decimal(0), a[1], Decimal("88.751")])
    assert split_unit(CommercialArchiveUnit(price_band="1-1.01", area_band="2-2.01"), (), trade_type="rental") == ()


def test_commercial_verified_range_query_keys():
    from app.infrastructure.commercial_adapter import build_commercial_search_request
    req = build_commercial_search_request(CommercialListingFilters(
        trade_type="sale", property_type="shop", price_band="500000-900000", area_band="10-20"))
    assert req.query["total_price[0]"] == "500000-900000"
    assert req.query["area[0]"] == "10-20"
