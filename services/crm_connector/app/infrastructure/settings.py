from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from app.infrastructure.browser_signature import detect_workbench_user_agent

# The workbench SPAs are desktop Chrome on the employee's Windows VM. The
# connector's outbound headers mirror that client so automated calls stay
# consistent with the employee's real browser session; a non-browser UA is
# the single most conspicuous automated-access signal for the upstream risk
# control. load_settings() rebuilds this from the installed browser's
# registry version when possible (browser_signature.py); the static value
# is only the last-resort fallback, and CC_HTTP_USER_AGENT overrides both.
DEFAULT_HTTP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)
DEFAULT_HTTP_ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9"
_DEFAULT_CLIENT_MAP_RUN_DIR = (
    Path(__file__).resolve().parents[3] / "client_map_finder" / "run"
)
_SERVICE_ROOT = Path(__file__).resolve().parents[2]


def _resolve_optional_path(raw: str | None) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    p = Path(val)
    if not p.is_absolute():
        p = _SERVICE_ROOT / p
    return str(p)


@dataclass(frozen=True)
class Settings:
    bound_employee_principal: str = ""
    mcp_transport: str = "stdio"
    upstream_profile: str = "kecom-prod"
    request_timeout_seconds: float = 15.0
    cors_origins: tuple[str, ...] = ()
    mcp_rate_limit_per_min: int = 30

    crm_login_base: str = "https://login.ke.com"
    crm_service_url: str = "https://lease-pz.link.lianjia.com/login?gotoURL=%252F"
    crm_business_origin: str = "https://lease-pz.link.lianjia.com"
    crm_map_origin: str = "https://map.ke.com"
    crm_house_origin: str = "https://house.link.lianjia.com"
    crm_trusteeship_origin: str = "https://trusteeship.link.lianjia.com"
    crm_haofang_origin: str = "https://haofang.lianjia.com"
    crm_commercial_origin: str = "https://listing-de.ke.com"
    crm_default_city_code: str = "510100"
    http_user_agent: str = DEFAULT_HTTP_USER_AGENT
    http_accept_language: str = DEFAULT_HTTP_ACCEPT_LANGUAGE
    credential_store_path: str = "./run/credential_store.bin"
    authd_listen_address: str = "127.0.0.1:8021"
    qr_login_auto_start: bool = True
    bootstrap_poll_interval_seconds: float = 3.0
    bootstrap_poll_timeout_seconds: float = 300.0
    bootstrap_qrcode_refresh_initial_delay_seconds: float = 1.0
    # 0 (default) = lazy validation: no periodic upstream probe. Session
    # liveness is proven by successful business calls (each rolls the local
    # expiry estimate forward) and recovered by the silent TGC renewal on
    # the next request. A positive value opts crm-authd serve back into the
    # classic periodic keepalive timer.
    refresh_keepalive_interval_seconds: float = 0.0
    # Service-mode session watchdog: a local-state monitor that re-triggers
    # QR login when the provider reports auth_required (a real call failed
    # and the silent TGC renewal could not recover it). It never probes the
    # upstream itself — lazy validation keeps idle time request-free.
    session_watchdog_enabled: bool = True
    session_watchdog_check_interval_seconds: float = 60.0
    featured_push_enabled: bool = False
    featured_push_interval_seconds: float = 3600.0
    featured_push_local_api_base_url: str = "http://127.0.0.1:8020"
    featured_push_remote_host: str = "beike-server"
    featured_push_remote_path: str = "/var/lib/store-media/featured_snapshot.json"

    # --- rental listing localization (本地房源库) -------------------------
    # On by default. Shares the employee's CRM account with the roughcast
    # crawler (which stays off unless SM_ROUGHCAST_CRAWL_ENABLED=1).
    rental_archive_enabled: bool = True
    rental_archive_db_path: str = "./run/rental_archive.sqlite3"
    # 0 = unlimited (no daily query / detail cap).
    rental_archive_daily_request_cap: int = 0
    rental_archive_detail_daily_cap: int = 0
    rental_archive_detail_ttl_days: int = 14
    # List pages keep a slower gap; each localized listing waits 2s after.
    rental_archive_list_delay_min_seconds: float = 8.0
    rental_archive_list_delay_max_seconds: float = 25.0
    rental_archive_detail_delay_min_seconds: float = 2.0
    rental_archive_detail_delay_max_seconds: float = 2.0
    rental_archive_pause_every_min: int = 8
    rental_archive_pause_every_max: int = 15
    rental_archive_pause_seconds_min: float = 120.0
    rental_archive_pause_seconds_max: float = 360.0
    # Asia/Shanghai. Default runs working hours only: 09:00–21:00 (pauses
    # 21:00–09:00).
    rental_archive_window_start: str = "09:00"
    rental_archive_window_end: str = "21:00"
    rental_archive_page_size: int = 50

    # --- 买卖 listing localization (same 14 districts as rental) ---------
    # Parallel to the rental archive: own runner/SQLite/cursor, same 09:00–
    # 21:00 window, sharing the employee's CRM account. On by default.
    sale_archive_enabled: bool = True
    sale_archive_db_path: str = "./run/sale_archive.sqlite3"
    # 0 = unlimited (no daily query / detail cap).
    sale_archive_daily_request_cap: int = 0
    sale_archive_detail_daily_cap: int = 0
    sale_archive_detail_ttl_days: int = 14
    # List pages keep a slower gap; each localized listing waits 2s after.
    sale_archive_list_delay_min_seconds: float = 8.0
    sale_archive_list_delay_max_seconds: float = 25.0
    sale_archive_detail_delay_min_seconds: float = 2.0
    sale_archive_detail_delay_max_seconds: float = 2.0
    sale_archive_pause_every_min: int = 8
    sale_archive_pause_every_max: int = 15
    sale_archive_pause_seconds_min: float = 120.0
    sale_archive_pause_seconds_max: float = 360.0
    # Asia/Shanghai. Default runs working hours only: 09:00–21:00.
    sale_archive_window_start: str = "09:00"
    sale_archive_window_end: str = "21:00"

    # --- 商办 / 商铺写字楼 localization (listing-de.ke.com, default off) ---
    # Separate DBs for rental and sale sharing the commercial archive runner/store/plan.
    # Default disabled so publishing never amplifies upstream requests without explicit verification.
    commercial_rental_archive_enabled: bool = False
    commercial_rental_archive_db_path: str = "./run/commercial_rental_archive.sqlite3"
    commercial_rental_archive_daily_request_cap: int = 0
    commercial_rental_archive_detail_daily_cap: int = 0
    commercial_rental_archive_detail_ttl_days: int = 14
    commercial_rental_archive_list_delay_min_seconds: float = 8.0
    commercial_rental_archive_list_delay_max_seconds: float = 25.0
    commercial_rental_archive_detail_delay_min_seconds: float = 2.0
    commercial_rental_archive_detail_delay_max_seconds: float = 2.0
    commercial_rental_archive_pause_every_min: int = 8
    commercial_rental_archive_pause_every_max: int = 15
    commercial_rental_archive_pause_seconds_min: float = 120.0
    commercial_rental_archive_pause_seconds_max: float = 360.0
    commercial_rental_archive_window_start: str = "09:00"
    commercial_rental_archive_window_end: str = "21:00"
    commercial_rental_archive_page_size: int = 50
    commercial_rental_archive_max_pages_per_unit: int = 0

    commercial_sale_archive_enabled: bool = False
    commercial_sale_archive_db_path: str = "./run/commercial_sale_archive.sqlite3"
    commercial_sale_archive_daily_request_cap: int = 0
    commercial_sale_archive_detail_daily_cap: int = 0
    commercial_sale_archive_detail_ttl_days: int = 14
    commercial_sale_archive_list_delay_min_seconds: float = 8.0
    commercial_sale_archive_list_delay_max_seconds: float = 25.0
    commercial_sale_archive_detail_delay_min_seconds: float = 2.0
    commercial_sale_archive_detail_delay_max_seconds: float = 2.0
    commercial_sale_archive_pause_every_min: int = 8
    commercial_sale_archive_pause_every_max: int = 15
    commercial_sale_archive_pause_seconds_min: float = 120.0
    commercial_sale_archive_pause_seconds_max: float = 360.0
    commercial_sale_archive_window_start: str = "09:00"
    commercial_sale_archive_window_end: str = "21:00"
    commercial_sale_archive_page_size: int = 50
    commercial_sale_archive_max_pages_per_unit: int = 0

    commercial_rate_limit_backoff_seconds: float = 300.0
    commercial_rate_limit_max_backoff_seconds: float = 1800.0

    # --- client_map_finder local admin bridge (8020 only) -----------------
    client_map_geo_master_db_path: str = str(
        _DEFAULT_CLIENT_MAP_RUN_DIR / "geo_master.sqlite3"
    )
    client_map_public_index_db_path: str = str(
        _DEFAULT_CLIENT_MAP_RUN_DIR / "public_map_index.sqlite3"
    )
    client_map_internal_code_map_db_path: str = str(
        _DEFAULT_CLIENT_MAP_RUN_DIR / "internal_code_map.sqlite3"
    )
    client_map_share_db_path: str = str(
        _DEFAULT_CLIENT_MAP_RUN_DIR / "share_collections.sqlite3"
    )
    client_map_public_base_url: str = "http://127.0.0.1:8030"
    client_map_admin_token: str = ""
    client_map_rebuild_script: str = ""
    client_map_publication_file: str = ""
    live_map_enabled: bool = True
    live_map_internal_token: str = ""
    live_map_window_start: str = ""
    live_map_window_end: str = ""
    live_map_upstream_map_rpm: int = 30
    live_map_upstream_detail_rpm: int = 15
    live_map_district_cache_seconds: int = 180
    live_map_bizcircle_cache_seconds: int = 120
    live_map_community_cache_seconds: int = 60
    live_map_listings_cache_seconds: int = 60


def load_settings() -> Settings:
    cors_raw = os.getenv("CC_CORS_ORIGINS", "")
    store_path = os.getenv("CC_CREDENTIAL_STORE_PATH", "").strip()
    archive_db_path = os.getenv("CC_RENTAL_ARCHIVE_DB_PATH", "").strip()
    sale_archive_db_path = os.getenv("CC_SALE_ARCHIVE_DB_PATH", "").strip()
    commercial_rental_db_path = os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_DB_PATH", "").strip()
    commercial_sale_db_path = os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_DB_PATH", "").strip()
    return Settings(
        bound_employee_principal=os.getenv("CC_BOUND_EMPLOYEE_PRINCIPAL", "").strip(),
        mcp_transport=os.getenv("CC_MCP_TRANSPORT", "stdio").strip() or "stdio",
        upstream_profile=os.getenv("CC_UPSTREAM_PROFILE", "kecom-prod").strip() or "kecom-prod",
        request_timeout_seconds=float(os.getenv("CC_REQUEST_TIMEOUT_SECONDS", "15")),
        cors_origins=tuple(
            origin.strip()
            for origin in cors_raw.split(",")
            if origin.strip()
        ),
        mcp_rate_limit_per_min=int(os.getenv("CC_MCP_RATE_LIMIT_PER_MIN", "30")),
        crm_login_base=os.getenv("CC_CRM_LOGIN_BASE", "https://login.ke.com").strip()
        or "https://login.ke.com",
        crm_service_url=os.getenv("CC_CRM_SERVICE_URL", "").strip()
        or "https://lease-pz.link.lianjia.com/login?gotoURL=%252F",
        crm_business_origin=os.getenv("CC_CRM_BUSINESS_ORIGIN", "").strip()
        or "https://lease-pz.link.lianjia.com",
        crm_map_origin=os.getenv("CC_CRM_MAP_ORIGIN", "").strip()
        or "https://map.ke.com",
        crm_house_origin=os.getenv("CC_CRM_HOUSE_ORIGIN", "").strip()
        or "https://house.link.lianjia.com",
        crm_trusteeship_origin=os.getenv("CC_CRM_TRUSTEESHIP_ORIGIN", "").strip()
        or "https://trusteeship.link.lianjia.com",
        crm_haofang_origin=os.getenv("CC_CRM_HAOFANG_ORIGIN", "").strip()
        or "https://haofang.lianjia.com",
        crm_commercial_origin=os.getenv("CC_CRM_COMMERCIAL_ORIGIN", "").strip()
        or "https://listing-de.ke.com",
        crm_default_city_code=os.getenv("CC_CRM_DEFAULT_CITY_CODE", "510100").strip()
        or "510100",
        http_user_agent=(
            os.getenv("CC_HTTP_USER_AGENT", "").strip()
            or detect_workbench_user_agent()
            or DEFAULT_HTTP_USER_AGENT
        ),
        http_accept_language=os.getenv("CC_HTTP_ACCEPT_LANGUAGE", "").strip()
        or DEFAULT_HTTP_ACCEPT_LANGUAGE,
        credential_store_path=store_path
        or str(Path("./run/credential_store.bin").resolve()),
        authd_listen_address=os.getenv("CC_AUTHD_LISTEN_ADDRESS", "127.0.0.1:8021").strip()
        or "127.0.0.1:8021",
        qr_login_auto_start=os.getenv("CC_QR_LOGIN_AUTO_START", "1").strip().lower()
        not in ("0", "false", "no", "off"),
        bootstrap_poll_interval_seconds=float(
            os.getenv("CC_BOOTSTRAP_POLL_INTERVAL_SECONDS", "3")
        ),
        bootstrap_poll_timeout_seconds=float(
            os.getenv("CC_BOOTSTRAP_POLL_TIMEOUT_SECONDS", "300")
        ),
        bootstrap_qrcode_refresh_initial_delay_seconds=float(
            os.getenv("CC_BOOTSTRAP_QRCODE_REFRESH_INITIAL_DELAY_SECONDS", "1")
        ),
        refresh_keepalive_interval_seconds=float(
            os.getenv("CC_KEEPALIVE_INTERVAL_SECONDS", "0")
        ),
        session_watchdog_enabled=os.getenv("CC_SESSION_WATCHDOG_ENABLED", "1").strip()
        .lower() not in ("0", "false", "no", "off"),
        session_watchdog_check_interval_seconds=float(
            os.getenv("CC_SESSION_WATCHDOG_CHECK_INTERVAL_SECONDS", "60")
        ),
        featured_push_enabled=os.getenv("CC_FEATURED_PUSH_ENABLED", "0").strip()
        .lower() in ("1", "true", "yes", "on"),
        featured_push_interval_seconds=max(
            60.0, float(os.getenv("CC_FEATURED_PUSH_INTERVAL_SECONDS", "3600"))
        ),
        featured_push_local_api_base_url=os.getenv(
            "CC_FEATURED_PUSH_LOCAL_API_BASE_URL", "http://127.0.0.1:8020"
        ).strip() or "http://127.0.0.1:8020",
        featured_push_remote_host=os.getenv(
            "CC_FEATURED_PUSH_REMOTE_HOST", "beike-server"
        ).strip() or "beike-server",
        featured_push_remote_path=os.getenv(
            "CC_FEATURED_PUSH_REMOTE_PATH",
            "/var/lib/store-media/featured_snapshot.json",
        ).strip() or "/var/lib/store-media/featured_snapshot.json",
        rental_archive_enabled=os.getenv("CC_RENTAL_ARCHIVE_ENABLED", "1").strip()
        .lower() in ("1", "true", "yes", "on"),
        rental_archive_db_path=archive_db_path
        or str(Path("./run/rental_archive.sqlite3").resolve()),
        rental_archive_daily_request_cap=int(
            os.getenv("CC_RENTAL_ARCHIVE_DAILY_REQUEST_CAP", "0")
        ),
        rental_archive_detail_daily_cap=int(
            os.getenv("CC_RENTAL_ARCHIVE_DETAIL_DAILY_CAP", "0")
        ),
        rental_archive_detail_ttl_days=int(
            os.getenv("CC_RENTAL_ARCHIVE_DETAIL_TTL_DAYS", "14")
        ),
        rental_archive_list_delay_min_seconds=float(
            os.getenv("CC_RENTAL_ARCHIVE_LIST_DELAY_MIN_SECONDS", "8")
        ),
        rental_archive_list_delay_max_seconds=float(
            os.getenv("CC_RENTAL_ARCHIVE_LIST_DELAY_MAX_SECONDS", "25")
        ),
        rental_archive_detail_delay_min_seconds=float(
            os.getenv("CC_RENTAL_ARCHIVE_DETAIL_DELAY_MIN_SECONDS", "2")
        ),
        rental_archive_detail_delay_max_seconds=float(
            os.getenv("CC_RENTAL_ARCHIVE_DETAIL_DELAY_MAX_SECONDS", "2")
        ),
        rental_archive_pause_every_min=int(
            os.getenv("CC_RENTAL_ARCHIVE_PAUSE_EVERY_MIN", "8")
        ),
        rental_archive_pause_every_max=int(
            os.getenv("CC_RENTAL_ARCHIVE_PAUSE_EVERY_MAX", "15")
        ),
        rental_archive_pause_seconds_min=float(
            os.getenv("CC_RENTAL_ARCHIVE_PAUSE_SECONDS_MIN", "120")
        ),
        rental_archive_pause_seconds_max=float(
            os.getenv("CC_RENTAL_ARCHIVE_PAUSE_SECONDS_MAX", "360")
        ),
        rental_archive_window_start=os.getenv(
            "CC_RENTAL_ARCHIVE_WINDOW_START", "09:00"
        ).strip() or "09:00",
        rental_archive_window_end=os.getenv(
            "CC_RENTAL_ARCHIVE_WINDOW_END", "21:00"
        ).strip() or "21:00",
        # The 房源列表 page never serves more than 50 rows per request.
        rental_archive_page_size=min(
            max(int(os.getenv("CC_RENTAL_ARCHIVE_PAGE_SIZE", "50")), 1), 50
        ),
        sale_archive_enabled=os.getenv("CC_SALE_ARCHIVE_ENABLED", "1").strip()
        .lower() in ("1", "true", "yes", "on"),
        sale_archive_db_path=sale_archive_db_path
        or str(Path("./run/sale_archive.sqlite3").resolve()),
        sale_archive_daily_request_cap=int(
            os.getenv("CC_SALE_ARCHIVE_DAILY_REQUEST_CAP", "0")
        ),
        sale_archive_detail_daily_cap=int(
            os.getenv("CC_SALE_ARCHIVE_DETAIL_DAILY_CAP", "0")
        ),
        sale_archive_detail_ttl_days=int(
            os.getenv("CC_SALE_ARCHIVE_DETAIL_TTL_DAYS", "14")
        ),
        sale_archive_list_delay_min_seconds=float(
            os.getenv("CC_SALE_ARCHIVE_LIST_DELAY_MIN_SECONDS", "8")
        ),
        sale_archive_list_delay_max_seconds=float(
            os.getenv("CC_SALE_ARCHIVE_LIST_DELAY_MAX_SECONDS", "25")
        ),
        sale_archive_detail_delay_min_seconds=float(
            os.getenv("CC_SALE_ARCHIVE_DETAIL_DELAY_MIN_SECONDS", "2")
        ),
        sale_archive_detail_delay_max_seconds=float(
            os.getenv("CC_SALE_ARCHIVE_DETAIL_DELAY_MAX_SECONDS", "2")
        ),
        sale_archive_pause_every_min=int(
            os.getenv("CC_SALE_ARCHIVE_PAUSE_EVERY_MIN", "8")
        ),
        sale_archive_pause_every_max=int(
            os.getenv("CC_SALE_ARCHIVE_PAUSE_EVERY_MAX", "15")
        ),
        sale_archive_pause_seconds_min=float(
            os.getenv("CC_SALE_ARCHIVE_PAUSE_SECONDS_MIN", "120")
        ),
        sale_archive_pause_seconds_max=float(
            os.getenv("CC_SALE_ARCHIVE_PAUSE_SECONDS_MAX", "360")
        ),
        sale_archive_window_start=os.getenv(
            "CC_SALE_ARCHIVE_WINDOW_START", "09:00"
        ).strip() or "09:00",
        sale_archive_window_end=os.getenv(
            "CC_SALE_ARCHIVE_WINDOW_END", "21:00"
        ).strip() or "21:00",
        commercial_rental_archive_enabled=os.getenv(
            "CC_COMMERCIAL_RENTAL_ARCHIVE_ENABLED", "0"
        ).strip().lower() in ("1", "true", "yes", "on"),
        commercial_rental_archive_db_path=commercial_rental_db_path
        or str(Path("./run/commercial_rental_archive.sqlite3").resolve()),
        commercial_rental_archive_daily_request_cap=int(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_DAILY_REQUEST_CAP", "0")
        ),
        commercial_rental_archive_detail_daily_cap=int(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_DETAIL_DAILY_CAP", "0")
        ),
        commercial_rental_archive_detail_ttl_days=int(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_DETAIL_TTL_DAYS", "14")
        ),
        commercial_rental_archive_list_delay_min_seconds=float(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_LIST_DELAY_MIN_SECONDS", "8")
        ),
        commercial_rental_archive_list_delay_max_seconds=float(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_LIST_DELAY_MAX_SECONDS", "25")
        ),
        commercial_rental_archive_detail_delay_min_seconds=float(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_DETAIL_DELAY_MIN_SECONDS", "2")
        ),
        commercial_rental_archive_detail_delay_max_seconds=float(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_DETAIL_DELAY_MAX_SECONDS", "2")
        ),
        commercial_rental_archive_pause_every_min=int(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_PAUSE_EVERY_MIN", "8")
        ),
        commercial_rental_archive_pause_every_max=int(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_PAUSE_EVERY_MAX", "15")
        ),
        commercial_rental_archive_pause_seconds_min=float(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_PAUSE_SECONDS_MIN", "120")
        ),
        commercial_rental_archive_pause_seconds_max=float(
            os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_PAUSE_SECONDS_MAX", "360")
        ),
        commercial_rental_archive_window_start=os.getenv(
            "CC_COMMERCIAL_RENTAL_ARCHIVE_WINDOW_START", "09:00"
        ).strip() or "09:00",
        commercial_rental_archive_window_end=os.getenv(
            "CC_COMMERCIAL_RENTAL_ARCHIVE_WINDOW_END", "21:00"
        ).strip() or "21:00",
        commercial_rental_archive_page_size=min(
            max(int(os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_PAGE_SIZE", "50")), 1), 50
        ),
        commercial_rental_archive_max_pages_per_unit=max(
            int(os.getenv("CC_COMMERCIAL_RENTAL_ARCHIVE_MAX_PAGES_PER_UNIT", "0")), 0
        ),
        commercial_sale_archive_enabled=os.getenv(
            "CC_COMMERCIAL_SALE_ARCHIVE_ENABLED", "0"
        ).strip().lower() in ("1", "true", "yes", "on"),
        commercial_sale_archive_db_path=commercial_sale_db_path
        or str(Path("./run/commercial_sale_archive.sqlite3").resolve()),
        commercial_sale_archive_daily_request_cap=int(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_DAILY_REQUEST_CAP", "0")
        ),
        commercial_sale_archive_detail_daily_cap=int(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_DETAIL_DAILY_CAP", "0")
        ),
        commercial_sale_archive_detail_ttl_days=int(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_DETAIL_TTL_DAYS", "14")
        ),
        commercial_sale_archive_list_delay_min_seconds=float(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_LIST_DELAY_MIN_SECONDS", "8")
        ),
        commercial_sale_archive_list_delay_max_seconds=float(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_LIST_DELAY_MAX_SECONDS", "25")
        ),
        commercial_sale_archive_detail_delay_min_seconds=float(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_DETAIL_DELAY_MIN_SECONDS", "2")
        ),
        commercial_sale_archive_detail_delay_max_seconds=float(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_DETAIL_DELAY_MAX_SECONDS", "2")
        ),
        commercial_sale_archive_pause_every_min=int(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_PAUSE_EVERY_MIN", "8")
        ),
        commercial_sale_archive_pause_every_max=int(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_PAUSE_EVERY_MAX", "15")
        ),
        commercial_sale_archive_pause_seconds_min=float(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_PAUSE_SECONDS_MIN", "120")
        ),
        commercial_sale_archive_pause_seconds_max=float(
            os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_PAUSE_SECONDS_MAX", "360")
        ),
        commercial_sale_archive_window_start=os.getenv(
            "CC_COMMERCIAL_SALE_ARCHIVE_WINDOW_START", "09:00"
        ).strip() or "09:00",
        commercial_sale_archive_window_end=os.getenv(
            "CC_COMMERCIAL_SALE_ARCHIVE_WINDOW_END", "21:00"
        ).strip() or "21:00",
        commercial_sale_archive_page_size=min(
            max(int(os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_PAGE_SIZE", "50")), 1), 50
        ),
        commercial_sale_archive_max_pages_per_unit=max(
            int(os.getenv("CC_COMMERCIAL_SALE_ARCHIVE_MAX_PAGES_PER_UNIT", "0")), 0
        ),
        commercial_rate_limit_backoff_seconds=max(
            1.0, float(os.getenv("CC_COMMERCIAL_RATE_LIMIT_BACKOFF_SECONDS", "300"))
        ),
        commercial_rate_limit_max_backoff_seconds=max(
            60.0, float(os.getenv("CC_COMMERCIAL_RATE_LIMIT_MAX_BACKOFF_SECONDS", "1800"))
        ),
        client_map_geo_master_db_path=(
            os.getenv("CC_CLIENT_MAP_GEO_MASTER_DB_PATH", "").strip()
            or str(_DEFAULT_CLIENT_MAP_RUN_DIR / "geo_master.sqlite3")
        ),
        client_map_public_index_db_path=(
            os.getenv("CC_CLIENT_MAP_PUBLIC_INDEX_DB_PATH", "").strip()
            or str(_DEFAULT_CLIENT_MAP_RUN_DIR / "public_map_index.sqlite3")
        ),
        client_map_internal_code_map_db_path=(
            os.getenv("CC_CLIENT_MAP_INTERNAL_CODE_MAP_DB_PATH", "").strip()
            or str(_DEFAULT_CLIENT_MAP_RUN_DIR / "internal_code_map.sqlite3")
        ),
        client_map_share_db_path=(
            os.getenv("CC_CLIENT_MAP_SHARE_DB_PATH", "").strip()
            or str(_DEFAULT_CLIENT_MAP_RUN_DIR / "share_collections.sqlite3")
        ),
        client_map_public_base_url=(
            os.getenv("CC_CLIENT_MAP_PUBLIC_BASE_URL", "").strip()
            or "http://127.0.0.1:8030"
        ).rstrip("/"),
        client_map_admin_token=os.getenv("CC_CLIENT_MAP_ADMIN_TOKEN", "").strip(),
        client_map_rebuild_script=os.getenv("CC_CLIENT_MAP_REBUILD_SCRIPT", "").strip(),
        client_map_publication_file=_resolve_optional_path(
            os.getenv("CC_CLIENT_MAP_PUBLICATION_FILE")
        ),
        live_map_enabled=os.getenv("CC_LIVE_MAP_ENABLED", "true")
        .strip()
        .lower()
        in ("1", "true", "yes", "on"),
        live_map_internal_token=os.getenv("CC_LIVE_MAP_INTERNAL_TOKEN", "").strip(),
        live_map_window_start=os.getenv("CC_LIVE_MAP_WINDOW_START", "").strip(),
        live_map_window_end=os.getenv("CC_LIVE_MAP_WINDOW_END", "").strip(),
        live_map_upstream_map_rpm=max(
            1, int(os.getenv("CC_LIVE_MAP_UPSTREAM_MAP_RPM", "30"))
        ),
        live_map_upstream_detail_rpm=max(
            1, int(os.getenv("CC_LIVE_MAP_UPSTREAM_DETAIL_RPM", "15"))
        ),
        live_map_district_cache_seconds=max(
            0, int(os.getenv("CC_LIVE_MAP_DISTRICT_CACHE_SECONDS", "180"))
        ),
        live_map_bizcircle_cache_seconds=max(
            0, int(os.getenv("CC_LIVE_MAP_BIZCIRCLE_CACHE_SECONDS", "120"))
        ),
        live_map_community_cache_seconds=max(
            0, int(os.getenv("CC_LIVE_MAP_COMMUNITY_CACHE_SECONDS", "60"))
        ),
        live_map_listings_cache_seconds=max(
            0, int(os.getenv("CC_LIVE_MAP_LISTINGS_CACHE_SECONDS", "60"))
        ),
    )
