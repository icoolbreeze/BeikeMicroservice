"""Shared commercial (商铺/写字楼) rental & sale listing localization runner.

Parameterized by ``trade_type`` (``"rental"`` or ``"sale"``), driving two
independent SQLite databases and cursors via one shared implementation.
Each runner sweeps Chengdu citywide across ``PROPERTY_TYPES`` (``office`` and
``shop`` -> ``del_type`` 13/14/15/16) with full pagination (no 1000-row cap)
and strict integrity guards before any deactivation.
Defaults to disabled (``CC_COMMERCIAL_*_ARCHIVE_ENABLED=0``).
"""

from __future__ import annotations

import hashlib
import logging
import random
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from app.application.rental_archive import (
    RUN_ABORTED,
    RUN_COMPLETE,
    RUN_FAILED,
    SKIP_AUTH_REQUIRED,
    SKIP_DAILY_CAP,
    SKIP_DISABLED,
    SKIP_OUTSIDE_WINDOW,
    SKIP_UPSTREAM_ERROR,
    ArchiveDistrictStatus,
    _at_cap,
    _parse_clock,
)
from app.application.service import ConnectorService
from app.domain.errors import (
    AuthenticationRequiredError,
    ConnectorError,
    NetworkRequiredError,
    UpstreamInvalidInputError,
    UpstreamNotConfiguredError,
    UpstreamRateLimitedError,
)
from app.domain.models import (
    COMMERCIAL_DEL_TYPE_BY_PAIR,
    COMMERCIAL_SOURCE_ALIAS,
    COMMERCIAL_SOURCE_SYSTEM,
    CommercialListing,
    ConnectionState,
)
from app.infrastructure.commercial_adapter import resolve_commercial_del_type
from app.infrastructure.commercial_archive_partition import RESULT_WINDOW, split_unit
from app.infrastructure.commercial_archive_plan import (
    CommercialArchiveCursor,
    build_filters,
    clamp_page_size,
    is_virtual_scope_id,
    last_page,
    next_page,
    next_unit,
    unit_signature,
)
from app.infrastructure.commercial_archive_sanitize import (
    as_archive_dict,
    sanitize_commercial_archive_payload,
)
from app.infrastructure.commercial_archive_store import (
    DETAIL_STATUS_COMPLETE,
    DETAIL_STATUS_FAILED,
    DETAIL_STATUS_NONE,
    DETAIL_STATUS_SKIPPED,
    LOCALIZED_DETAIL_STATUSES,
    ArchiveRun,
    CommercialArchiveListingRow,
    CommercialArchiveStore,
    DailyCounters,
)
from app.infrastructure.settings import Settings

logger = logging.getLogger(__name__)

SHANGHAI = ZoneInfo("Asia/Shanghai")
SKIP_RATE_LIMITED = "rate_limited"
RUN_RUNNING_SENTINEL = "RUNNING"


@dataclass(frozen=True)
class CommercialArchiveTick:
    did_work: bool
    skipped_reason: str | None
    cursor: CommercialArchiveCursor
    counters: DailyCounters
    detail_listing_id: str | None = None
    pages_done: int = 0


@dataclass(frozen=True)
class CommercialArchiveStatus:
    trade_type: str
    source_system: str
    source_alias: str
    connection_state: str
    enabled: bool
    running: bool
    db_path: str
    window_start: str
    window_end: str
    within_window: bool
    local_date: str
    daily_request_cap: int
    daily_detail_cap: int
    detail_ttl_days: int
    cursor: CommercialArchiveCursor
    counters: DailyCounters
    listing_total: int
    listing_active: int
    listing_complete: int
    listing_pending: int
    listing_skipped: int
    listing_failed: int
    property_type_counts: dict[str, int]
    districts: tuple[ArchiveDistrictStatus, ...]
    last_run: ArchiveRun | None
    last_run_coverage_status: str | None = None


@dataclass(frozen=True)
class _TradeConfig:
    enabled: bool
    daily_request_cap: int
    daily_detail_cap: int
    detail_ttl_days: int
    list_delay_min: float
    list_delay_max: float
    detail_delay_min: float
    detail_delay_max: float
    pause_every_min: int
    pause_every_max: int
    pause_seconds_min: float
    pause_seconds_max: float
    window_start: str
    window_end: str
    page_size: int
    max_pages_per_unit: int


def _trade_config(settings: Settings, trade_type: str) -> _TradeConfig:
    prefix = "commercial_rental_archive_" if trade_type == "rental" else "commercial_sale_archive_"
    return _TradeConfig(
        enabled=bool(getattr(settings, prefix + "enabled")),
        daily_request_cap=int(getattr(settings, prefix + "daily_request_cap")),
        daily_detail_cap=int(getattr(settings, prefix + "detail_daily_cap")),
        detail_ttl_days=int(getattr(settings, prefix + "detail_ttl_days")),
        list_delay_min=float(getattr(settings, prefix + "list_delay_min_seconds")),
        list_delay_max=float(getattr(settings, prefix + "list_delay_max_seconds")),
        detail_delay_min=float(getattr(settings, prefix + "detail_delay_min_seconds")),
        detail_delay_max=float(getattr(settings, prefix + "detail_delay_max_seconds")),
        pause_every_min=int(getattr(settings, prefix + "pause_every_min")),
        pause_every_max=int(getattr(settings, prefix + "pause_every_max")),
        pause_seconds_min=float(getattr(settings, prefix + "pause_seconds_min")),
        pause_seconds_max=float(getattr(settings, prefix + "pause_seconds_max")),
        window_start=str(getattr(settings, prefix + "window_start")),
        window_end=str(getattr(settings, prefix + "window_end")),
        page_size=int(getattr(settings, prefix + "page_size")),
        max_pages_per_unit=max(int(getattr(settings, prefix + "max_pages_per_unit", 0)), 0),
    )


class CommercialArchiveRunner:
    """Shared commercial archive daemon & tick executor for rental and sale."""

    def __init__(
        self,
        settings: Settings,
        service: ConnectorService,
        store: CommercialArchiveStore,
        *,
        trade_type: Literal["rental", "sale"],
        sleep: Callable[[float], None] | None = None,
        now: Callable[[], datetime] | None = None,
        uniform: Callable[[float, float], float] | None = None,
    ) -> None:
        if trade_type not in ("rental", "sale"):
            raise ValueError(f"unsupported commercial trade_type={trade_type!r}")
        if store.trade_type != trade_type:
            raise ValueError(
                f"store trade_type {store.trade_type!r} != runner trade_type {trade_type!r}"
            )
        self._settings = settings
        self._service = service
        self._store = store
        self._trade_type: Literal["rental", "sale"] = trade_type
        self._now = now or (lambda: datetime.now(UTC))
        self._uniform = uniform or random.uniform
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._cursor: CommercialArchiveCursor | None = None
        self._calls_since_pause = 0
        self._calls_until_pause = 0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        thread = threading.Thread(
            target=self._loop,
            name=f"crm-commercial-{self._trade_type}-archive",
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=5.0)
        self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def store(self) -> CommercialArchiveStore:
        return self._store

    @property
    def trade_type(self) -> str:
        return self._trade_type

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                tick = self.run_tick()
            except Exception as exc:
                logger.exception(
                    "commercial archive (%s) tick failed class=%s",
                    self._trade_type,
                    exc.__class__.__name__,
                )
                self._stop.wait(60.0)
                continue
            if not tick.did_work:
                self._stop.wait(60.0)

    def status(self) -> CommercialArchiveStatus:
        cfg = _trade_config(self._settings, self._trade_type)
        moment = self._now()
        counters = self._store.daily_counters(self._local_date(moment))
        total, active = self._store.counts()
        details = self._store.detail_counts()
        districts = tuple(
            ArchiveDistrictStatus(
                district_id=stat.district_id,
                district_name=(
                    f"成都市区县 {stat.district_id}" if stat.district_id else "未返回区县编号"
                ),
                total=stat.total,
                active=stat.active,
                complete=stat.complete,
                pending=stat.pending,
                skipped=stat.skipped,
                failed=stat.failed,
            )
            for stat in self._store.district_stats()
        )
        return CommercialArchiveStatus(
            trade_type=self._trade_type,
            source_system=COMMERCIAL_SOURCE_SYSTEM,
            source_alias=COMMERCIAL_SOURCE_ALIAS,
            connection_state=self._service.connection_status().state.value,
            enabled=cfg.enabled,
            running=self.running,
            db_path=self._store.db_path,
            window_start=cfg.window_start,
            window_end=cfg.window_end,
            within_window=self._within_window(moment, cfg),
            local_date=self._local_date(moment),
            daily_request_cap=cfg.daily_request_cap,
            daily_detail_cap=cfg.daily_detail_cap,
            detail_ttl_days=cfg.detail_ttl_days,
            cursor=self._load_cursor(),
            counters=counters,
            listing_total=total,
            listing_active=active,
            listing_complete=details.get(DETAIL_STATUS_COMPLETE, 0),
            listing_pending=details.get(DETAIL_STATUS_NONE, 0),
            listing_skipped=details.get(DETAIL_STATUS_SKIPPED, 0),
            listing_failed=details.get(DETAIL_STATUS_FAILED, 0),
            property_type_counts=self._store.property_type_counts(),
            districts=districts,
            last_run=self._store.latest_run(),
            last_run_coverage_status=self._store.latest_run_coverage_status(),
        )

    def run_tick(self) -> CommercialArchiveTick:
        with self._lock:
            cfg = _trade_config(self._settings, self._trade_type)
            moment = self._now()
            local_date = self._local_date(moment)
            counters = self._store.daily_counters(local_date)
            cursor = self._load_cursor()

            if not cfg.enabled:
                return CommercialArchiveTick(False, SKIP_DISABLED, cursor, counters)
            if _at_cap(cfg.daily_request_cap, counters.request_count):
                return CommercialArchiveTick(False, SKIP_DAILY_CAP, cursor, counters)
            if not self._within_window(moment, cfg):
                return CommercialArchiveTick(False, SKIP_OUTSIDE_WINDOW, cursor, counters)
            paused_until = _parse_iso(cursor.paused_until)
            if paused_until is not None and moment < paused_until:
                return CommercialArchiveTick(False, SKIP_RATE_LIMITED, cursor, counters)
            if not self._session_ready():
                self._abort_open_run(cursor, SKIP_AUTH_REQUIRED, moment)
                cursor = self._mark_resumed(cursor, moment)
                self._store.log_call(
                    run_id=cursor.run_id,
                    kind="list",
                    listing_id=None,
                    status="skipped",
                    note=SKIP_AUTH_REQUIRED,
                    requested_at=moment,
                )
                return CommercialArchiveTick(False, SKIP_AUTH_REQUIRED, cursor, counters)

            try:
                if cursor.pending_detail_ids:
                    return self._tick_detail(cursor, cfg, moment, local_date)
                return self._tick_list_page(cursor, cfg, moment, local_date)
            except ConnectorError as exc:
                return self._fail_tick(cursor, exc, moment, local_date)

    def _tick_list_page(
        self,
        cursor: CommercialArchiveCursor,
        cfg: _TradeConfig,
        moment: datetime,
        local_date: str,
    ) -> CommercialArchiveTick:
        ptype = cursor.resolved_property_type
        del_type = COMMERCIAL_DEL_TYPE_BY_PAIR.get((self._trade_type, ptype))
        sig = unit_signature(
            ptype,
            cursor.price_band,
            cursor.area_band,
            cursor.extra_filters,
            del_type=del_type,
        )
        run_id = cursor.run_id
        if run_id is None:
            run_id = self._store.start_run(
                district_id=cursor.district_id,
                unit_key=sig,
                started_at=moment,
            )
            cursor = replace(cursor, run_id=run_id)

        page_size = clamp_page_size(cfg.page_size)
        filters = build_filters(
            trade_type=self._trade_type,
            city_code=self._settings.crm_default_city_code,
            district_id=None,
            property_type=ptype,
            price_band=cursor.price_band,
            area_band=cursor.area_band,
            page=cursor.page,
            page_size=page_size,
            extra_filters=cursor.extra_filters,
        )
        page = self._service.search_commercial_listings(filters)
        self._count_request(local_date, run_id, kind="list", listing_id=None)

        # The upstream clamps oversized result windows to the last reachable page.
        # Split before fetching details; never mistake repeated first-1000 data for a full city.
        if (
            page.total > RESULT_WINDOW
            and cfg.max_pages_per_unit == 0
            and (cursor.page == 1 or not (cursor.price_band or cursor.area_band))
        ):
            children = split_unit(cursor.current_unit, page.items, trade_type=self._trade_type)
            if children:
                self._store.bump_run(run_id, pages=1, items=len(page.items))
                self._store.finish_run(
                    run_id, status=RUN_COMPLETE, finished_at=moment,
                    abort_reason="partitioned_result_window_no_deactivate", coverage_status="partial",
                )
                cursor = next_unit(replace(
                    cursor, pending_units=(*children, *cursor.pending_units),
                    pending_detail_ids=(), detail_run_id=None,
                ))
                self._save_cursor(cursor, moment)
                self._pace("list", cfg)
                return CommercialArchiveTick(
                    True, None, cursor, self._store.daily_counters(local_date), pages_done=1,
                )

        prior_seen = set(cursor.seen_ids)
        page_ids = [listing.listing_id for listing in page.items if listing.listing_id]
        duplicate_page = bool(page_ids) and all(lid in prior_seen for lid in page_ids)
        total_changed = cursor.unit_total_changed or (
            cursor.unit_total is not None and page.total != cursor.unit_total
        )

        expected_last = last_page(page.total, page_size)
        hit_scan_cap = (
            cfg.max_pages_per_unit > 0
            and cursor.page >= cfg.max_pages_per_unit
            and (cursor.page < expected_last or page.has_more)
        )
        early_empty_page = (not page.items) and (
            page.total > 0 or cursor.page < expected_last or bool(cursor.seen_ids)
        )
        incomplete_pagination = (
            early_empty_page
            or (page.has_more and cursor.page >= expected_last and not hit_scan_cap and not duplicate_page)
        )

        seen = list(cursor.seen_ids)
        pending: list[str] = []
        if not duplicate_page:
            for listing in page.items:
                if not listing.listing_id:
                    continue
                seen.append(listing.listing_id)
                outcome = self._store.upsert_list_row(
                    self._build_row(listing, cursor, sig),
                    run_id=run_id,
                    now=moment,
                )
                if self._needs_detail(outcome, cfg, moment):
                    pending.append(listing.listing_id)

        self._store.bump_run(run_id, pages=1, items=len(page.items))
        self._store.log_call(
            run_id=run_id,
            kind="list",
            listing_id=None,
            status="ok",
            note=(
                f"trade={self._trade_type} ptype={ptype} del_type={del_type}"
                f" page={cursor.page} rows={len(page.items)}"
            ),
            requested_at=moment,
        )

        deduped_seen = tuple(dict.fromkeys(seen))
        cursor = replace(
            cursor,
            property_type=ptype,
            seen_ids=deduped_seen,
            pending_detail_ids=tuple(dict.fromkeys(pending)),
            detail_run_id=run_id,
            unit_total=page.total,
            unit_total_changed=total_changed,
            unit_resumed=cursor.unit_resumed or incomplete_pagination or hit_scan_cap,
            paused_until=None,
            consecutive_errors=0,
        )

        unit_done = (
            cursor.page >= expected_last
            or not page.items
            or duplicate_page
            or hit_scan_cap
        )
        if unit_done:
            cursor = self._complete_unit(
                cursor,
                run_id,
                moment,
                property_type=ptype,
                del_type=del_type,
                unit_key=sig,
                early_empty_page=early_empty_page,
                duplicate_page=duplicate_page,
                total_changed=total_changed,
                hit_scan_cap=hit_scan_cap,
                incomplete_pagination=incomplete_pagination,
                total_reported=page.total,
                has_more=page.has_more,
                expected_last=expected_last,
            )
        else:
            cursor = next_page(cursor)
        self._save_cursor(cursor, moment)
        self._pace("list", cfg)
        return CommercialArchiveTick(
            True,
            None,
            cursor,
            self._store.daily_counters(local_date),
            pages_done=1,
        )

    def _complete_unit(
        self,
        cursor: CommercialArchiveCursor,
        run_id: int,
        moment: datetime,
        *,
        property_type: str,
        del_type: int | None,
        unit_key: str,
        early_empty_page: bool,
        duplicate_page: bool,
        total_changed: bool,
        hit_scan_cap: bool,
        incomplete_pagination: bool,
        total_reported: int,
        has_more: bool,
        expected_last: int,
    ) -> CommercialArchiveCursor:
        empty_scan = not cursor.seen_ids
        unique_shortfall = total_reported > 0 and len(cursor.seen_ids) < total_reported
        stopped_before_end = cursor.page < expected_last and not duplicate_page and not hit_scan_cap
        unsafe_to_deactivate = (
            empty_scan
            or early_empty_page
            or duplicate_page
            or total_changed
            or hit_scan_cap
            or incomplete_pagination
            or has_more
            or stopped_before_end
            or unique_shortfall
            or cursor.unit_resumed
        )
        if unsafe_to_deactivate:
            if empty_scan:
                reason = "empty_scan_no_deactivate"
            elif duplicate_page:
                reason = "duplicate_page_no_deactivate"
            elif total_changed:
                reason = "total_changed_no_deactivate"
            elif hit_scan_cap:
                reason = "scan_cap_partial_no_deactivate"
            elif early_empty_page:
                reason = "early_empty_page_no_deactivate"
            elif incomplete_pagination or has_more or stopped_before_end:
                reason = "incomplete_pagination_no_deactivate"
            elif unique_shortfall:
                reason = "incomplete_unique_ids_no_deactivate"
            else:
                reason = "resumed_no_deactivate"
            self._store.finish_run(
                run_id,
                status=RUN_COMPLETE,
                finished_at=moment,
                abort_reason=reason,
                coverage_status="partial",
            )
        else:
            self._store.finish_run(
                run_id,
                status=RUN_COMPLETE,
                finished_at=moment,
                abort_reason=None,
                coverage_status="full",
            )
            sub_sliced = bool(cursor.price_band or cursor.area_band or cursor.extra_filters)
            self._store.deactivate_unseen(
                scope_district_id=None,
                property_type=property_type,
                del_type=del_type,
                unit_key=unit_key if sub_sliced else None,
                run_id=run_id,
            )

        advanced = next_unit(cursor)
        if not cursor.pending_detail_ids:
            return advanced
        return replace(
            advanced,
            pending_detail_ids=cursor.pending_detail_ids,
            detail_run_id=cursor.detail_run_id,
        )

    def _tick_detail(
        self,
        cursor: CommercialArchiveCursor,
        cfg: _TradeConfig,
        moment: datetime,
        local_date: str,
    ) -> CommercialArchiveTick:
        counters = self._store.daily_counters(local_date)
        if _at_cap(cfg.daily_detail_cap, counters.detail_count):
            cursor = replace(cursor, pending_detail_ids=())
            self._save_cursor(cursor, moment)
            return self._tick_list_page(cursor, cfg, moment, local_date)

        listing_id = cursor.pending_detail_ids[0]
        remaining = cursor.pending_detail_ids[1:]
        run_id = cursor.detail_run_id
        stored = self._store.get_listing(listing_id)
        property_type = stored.property_type if stored is not None else None
        del_type = stored.del_type if stored is not None else None

        try:
            detail_obj = self._service.get_commercial_listing_detail(
                listing_id,
                trade_type=self._trade_type,
                property_type=property_type,
                del_type=del_type,
            )
            self._count_request(local_date, run_id, kind="detail", listing_id=listing_id)
            detail_payload = _clean(as_archive_dict(detail_obj))
            self._store.mark_detail(
                listing_id,
                status=DETAIL_STATUS_COMPLETE,
                detail=detail_payload,
                captured_at=moment,
            )
            self._store.bump_daily(local_date, details=1)
            self._store.bump_run(run_id, details=1)
            self._pace("detail", cfg)
        except UpstreamNotConfiguredError:
            self._store.mark_detail(
                listing_id,
                status=DETAIL_STATUS_SKIPPED,
                detail=None,
                captured_at=moment,
            )
            self._store.log_call(
                run_id=run_id,
                kind="detail",
                listing_id=listing_id,
                status="skipped",
                note="detail_contract_unconfigured",
                requested_at=moment,
            )
        except UpstreamInvalidInputError as exc:
            self._store.mark_detail(
                listing_id,
                status=DETAIL_STATUS_FAILED,
                detail=None,
                captured_at=moment,
            )
            self._store.log_call(
                run_id=run_id,
                kind="detail",
                listing_id=listing_id,
                status="error",
                note=exc.code,
                requested_at=moment,
            )

        cursor = replace(
            cursor,
            pending_detail_ids=remaining,
            paused_until=None,
            consecutive_errors=0,
        )
        self._save_cursor(cursor, moment)
        return CommercialArchiveTick(
            True,
            None,
            cursor,
            self._store.daily_counters(local_date),
            detail_listing_id=listing_id,
        )

    def _needs_detail(self, outcome, cfg: _TradeConfig, moment: datetime) -> bool:
        if outcome.detail_status not in LOCALIZED_DETAIL_STATUSES:
            return True
        if outcome.detail_captured_at is None:
            return True
        ttl = timedelta(days=cfg.detail_ttl_days)
        if moment - outcome.detail_captured_at >= ttl:
            return True
        return outcome.content_changed

    def _fail_tick(
        self,
        cursor: CommercialArchiveCursor,
        exc: ConnectorError,
        moment: datetime,
        local_date: str,
    ) -> CommercialArchiveTick:
        reason = exc.code
        errors = cursor.consecutive_errors + 1

        if isinstance(exc, UpstreamRateLimitedError):
            if cursor.run_id is not None:
                self._store.finish_run(
                    cursor.run_id,
                    status=RUN_ABORTED,
                    finished_at=moment,
                    abort_reason="rate_limited",
                    coverage_status="partial",
                )
            base = self._settings.commercial_rate_limit_backoff_seconds
            cap = self._settings.commercial_rate_limit_max_backoff_seconds
            backoff = min(base * (2 ** max(errors - 1, 0)), cap)
            wait_seconds = max(exc.retry_after_seconds or 0.0, backoff)
            paused_until = (moment + timedelta(seconds=wait_seconds)).isoformat()
            self._store.log_call(
                run_id=cursor.run_id,
                kind="list",
                listing_id=None,
                status="error",
                note=reason,
                requested_at=moment,
            )
            cursor = replace(
                cursor,
                run_id=None,
                unit_resumed=True,
                paused_until=paused_until,
                consecutive_errors=errors,
            )
            self._save_cursor(cursor, moment)
            return CommercialArchiveTick(
                False, SKIP_RATE_LIMITED, cursor, self._store.daily_counters(local_date)
            )

        if isinstance(exc, NetworkRequiredError):
            paused_until = None
            if errors >= 3:
                wait_seconds = min(
                    60.0 * (2 ** (errors - 3)),
                    self._settings.commercial_rate_limit_max_backoff_seconds,
                )
                paused_until = (moment + timedelta(seconds=wait_seconds)).isoformat()
            self._store.log_call(
                run_id=cursor.run_id,
                kind="list",
                listing_id=None,
                status="error",
                note=reason,
                requested_at=moment,
            )
            cursor = replace(cursor, consecutive_errors=errors, paused_until=paused_until)
            self._save_cursor(cursor, moment)
            return CommercialArchiveTick(
                False, SKIP_UPSTREAM_ERROR, cursor, self._store.daily_counters(local_date)
            )

        status = (
            RUN_ABORTED
            if isinstance(exc, AuthenticationRequiredError) or exc.status_code in (401, 503)
            else RUN_FAILED
        )
        if cursor.run_id is not None:
            self._store.finish_run(
                cursor.run_id,
                status=status,
                finished_at=moment,
                abort_reason=reason,
                coverage_status="partial",
            )
        self._store.log_call(
            run_id=cursor.run_id,
            kind="list",
            listing_id=None,
            status="error",
            note=reason,
            requested_at=moment,
        )
        cursor = replace(
            self._mark_resumed(cursor, moment),
            consecutive_errors=errors,
        )
        self._save_cursor(cursor, moment)
        skipped = (
            SKIP_AUTH_REQUIRED
            if isinstance(exc, AuthenticationRequiredError) or exc.status_code == 401
            else SKIP_UPSTREAM_ERROR
        )
        return CommercialArchiveTick(
            False, skipped, cursor, self._store.daily_counters(local_date)
        )

    def _abort_open_run(
        self, cursor: CommercialArchiveCursor, reason: str, moment: datetime
    ) -> None:
        if cursor.run_id is None:
            return
        run = self._store.get_run(cursor.run_id)
        if run is not None and run.status == RUN_RUNNING_SENTINEL:
            self._store.finish_run(
                cursor.run_id,
                status=RUN_ABORTED,
                finished_at=moment,
                abort_reason=reason,
                coverage_status="partial",
            )

    def _mark_resumed(
        self, cursor: CommercialArchiveCursor, moment: datetime
    ) -> CommercialArchiveCursor:
        resumed = replace(cursor, run_id=None, unit_resumed=True)
        self._save_cursor(resumed, moment)
        return resumed

    def _build_row(
        self,
        listing: CommercialListing,
        cursor: CommercialArchiveCursor,
        unit_key: str | None,
    ) -> CommercialArchiveListingRow:
        row_del_type = listing.del_type or resolve_commercial_del_type(
            trade_type=self._trade_type, property_type=listing.property_type
        )
        real_district = None if is_virtual_scope_id(listing.district_id) else listing.district_id
        payload = _clean(
            {
                "listing_id": listing.listing_id,
                "raw_listing_id": listing.raw_listing_id or listing.listing_id,
                "trade_type": self._trade_type,
                "property_type": listing.property_type,
                "del_type": row_del_type,
                "source_system": listing.source_system,
                "source_alias": listing.source_alias,
                "list": as_archive_dict(listing),
            }
        )
        return CommercialArchiveListingRow(
            listing_id=listing.listing_id,
            raw_listing_id=listing.raw_listing_id or listing.listing_id,
            trade_type=self._trade_type,
            property_type=listing.property_type,
            source_system=listing.source_system,
            district_id=real_district,
            price_band=cursor.price_band,
            unit_key=unit_key,
            community=listing.community or None,
            payload=payload,
            content_hash=_content_hash(listing, trade_type=self._trade_type),
            del_type=row_del_type,
        )

    def _count_request(
        self, local_date: str, run_id: int | None, *, kind: str, listing_id: str | None
    ) -> None:
        self._store.bump_daily(local_date, requests=1)
        self._store.bump_run(run_id, requests=1)
        self._store.log_call(
            run_id=run_id,
            kind=kind,
            listing_id=listing_id,
            status="ok",
            note=None,
            requested_at=self._now(),
        )

    def _pace(self, kind: str, cfg: _TradeConfig) -> None:
        if kind == "detail":
            self._sleep(max(self._uniform(cfg.detail_delay_min, cfg.detail_delay_max), 0.0))
            return
        self._sleep(max(self._uniform(cfg.list_delay_min, cfg.list_delay_max), 0.0))
        self._calls_since_pause += 1
        if self._calls_until_pause <= 0:
            self._calls_until_pause = int(
                self._uniform(cfg.pause_every_min, cfg.pause_every_max)
            )
        if self._calls_since_pause >= max(self._calls_until_pause, 1):
            self._calls_since_pause = 0
            self._calls_until_pause = 0
            self._sleep(
                max(self._uniform(cfg.pause_seconds_min, cfg.pause_seconds_max), 0.0)
            )

    def _session_ready(self) -> bool:
        state = self._service.connection_status().state
        return state in (ConnectionState.READY, ConnectionState.EXPIRING)

    def _load_cursor(self) -> CommercialArchiveCursor:
        if self._cursor is None:
            self._cursor = self._store.load_cursor() or CommercialArchiveCursor(
                trade_type=self._trade_type
            )
        return self._cursor

    def _save_cursor(self, cursor: CommercialArchiveCursor, moment: datetime) -> None:
        self._cursor = cursor
        self._store.save_cursor(cursor, moment)

    def _local_date(self, moment: datetime) -> str:
        return moment.astimezone(SHANGHAI).date().isoformat()

    def _within_window(self, moment: datetime, cfg: _TradeConfig) -> bool:
        local = moment.astimezone(SHANGHAI).time()
        start = _parse_clock(cfg.window_start, time(9, 0))
        end = _parse_clock(cfg.window_end, time(21, 0))
        if start <= end:
            return start <= local <= end
        return local >= start or local < end


def _clean(payload: dict[str, object]) -> dict[str, object]:
    cleaned = sanitize_commercial_archive_payload(payload)
    return cleaned if isinstance(cleaned, dict) else {}


def _content_hash(listing: CommercialListing, *, trade_type: str) -> str:
    price = listing.monthly_rent_yuan if trade_type == "rental" else listing.total_price_yuan
    parts = (
        trade_type,
        listing.property_type,
        listing.del_type,
        price,
        listing.unit_price_yuan,
        listing.month_price_yuan_per_sqm,
        listing.area_sqm,
        listing.del_status_text,
        listing.title_image_url,
        listing.floor_plan_image_url,
        listing.community,
    )
    joined = "|".join("" if part is None else str(part) for part in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None
