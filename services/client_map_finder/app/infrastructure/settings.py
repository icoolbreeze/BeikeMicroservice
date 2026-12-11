"""Environment configuration for client_map_finder (prefixed with CMF_)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parent.parent.parent

DEFAULT_TILE_URL_TEMPLATE = (
    "https://maponline{s}.bdimg.com/tile/?qt=vtile&x={x}&y={y}&z={z}&styles=pl&scaler=1&udt=20261204"
)
DEFAULT_TILE_SUBDOMAINS = "0123"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return float(raw)


def _env_csv_tuple(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    items = tuple(part.strip().lower() for part in raw.split(",") if part.strip())
    return items or default


def _resolve_path(raw: str | None, default_rel: str) -> str:
    val = (raw or "").strip() or default_rel
    p = Path(val)
    if not p.is_absolute():
        p = SERVICE_ROOT / p
    return str(p)


def _resolve_optional_path(raw: str | None) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    p = Path(val)
    if not p.is_absolute():
        p = SERVICE_ROOT / p
    return str(p)


@dataclass(frozen=True)
class Settings:
    app_env: str = "dev"
    log_level: str = "INFO"
    host: str = "127.0.0.1"
    port: int = 8030
    geo_master_db_path: str = ""
    public_index_db_path: str = ""
    internal_code_map_db_path: str = ""
    share_db_path: str = ""
    rental_archive_db_path: str = ""
    sale_archive_db_path: str = ""
    vision_archive_db_path: str = ""
    publication_file_path: str = ""
    crm_connector_base_url: str = ""
    suggest_fallback_url: str = ""
    live_crm_base_url: str = ""
    live_crm_internal_token: str = ""
    live_crm_timeout_seconds: float = 8.0
    required_businesses: tuple[str, ...] = ("rental",)
    max_index_age_seconds: int = 86400
    client_share_ttl_days: int = 90
    share_view_flush_interval_sec: float = 30.0
    share_view_flush_batch_size: int = 10
    tile_url_template: str = DEFAULT_TILE_URL_TEMPLATE
    tile_subdomains: str = DEFAULT_TILE_SUBDOMAINS
    tile_attribution: str = "© 百度地图"
    rate_limit_enabled: bool = True
    rate_limit_bubbles_per_min: int = 60
    rate_limit_listings_per_min: int = 60
    rate_limit_detail_per_min: int = 30
    rate_limit_collections_post_per_min: int = 15
    rate_limit_suggest_per_min: int = 60
    sync_window_start: str = "09:00"
    sync_jitter_min_sec: float = 8.0
    sync_jitter_max_sec: float = 25.0
    sync_window_end: str = "21:00"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            app_env=os.getenv("APP_ENV", "dev"),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            host=os.getenv("CMF_HOST", "127.0.0.1"),
            port=_env_int("CMF_PORT", 8030),
            geo_master_db_path=_resolve_path(
                os.getenv("CMF_GEO_MASTER_DB_PATH"), "run/geo_master.sqlite3"
            ),
            public_index_db_path=_resolve_path(
                os.getenv("CMF_PUBLIC_INDEX_DB_PATH"), "run/public_map_index.sqlite3"
            ),
            internal_code_map_db_path=_resolve_path(
                os.getenv("CMF_INTERNAL_CODE_MAP_DB_PATH"), "run/internal_code_map.sqlite3"
            ),
            share_db_path=_resolve_path(
                os.getenv("CMF_SHARE_DB_PATH"), "run/share_collections.sqlite3"
            ),
            rental_archive_db_path=os.getenv("CMF_RENTAL_ARCHIVE_DB_PATH", "").strip(),
            sale_archive_db_path=os.getenv("CMF_SALE_ARCHIVE_DB_PATH", "").strip(),
            vision_archive_db_path=os.getenv("CMF_VISION_ARCHIVE_DB_PATH", "").strip(),
            publication_file_path=_resolve_optional_path(
                os.getenv("CMF_PUBLICATION_FILE")
            ),
            crm_connector_base_url=os.getenv("CMF_CRM_CONNECTOR_BASE_URL", "").strip().rstrip("/"),
            suggest_fallback_url=os.getenv("CMF_SUGGEST_FALLBACK_URL", "").strip(),
            live_crm_base_url=os.getenv("CMF_LIVE_CRM_BASE_URL", "").strip().rstrip("/"),
            live_crm_internal_token=os.getenv("CMF_LIVE_CRM_INTERNAL_TOKEN", "").strip(),
            live_crm_timeout_seconds=max(
                0.5, float(os.getenv("CMF_LIVE_CRM_TIMEOUT_SECONDS", "8.0"))
            ),
            required_businesses=_env_csv_tuple("CMF_REQUIRED_BUSINESSES", ("rental",)),
            max_index_age_seconds=max(1, _env_int("CMF_MAX_INDEX_AGE_SECONDS", 86400)),
            client_share_ttl_days=max(1, _env_int("CMF_CLIENT_SHARE_TTL_DAYS", 90)),
            share_view_flush_interval_sec=max(
                0.0, _env_float("CMF_SHARE_VIEW_FLUSH_INTERVAL_SEC", 30.0)
            ),
            share_view_flush_batch_size=max(
                1, _env_int("CMF_SHARE_VIEW_FLUSH_BATCH_SIZE", 10)
            ),
            tile_url_template=(
                os.getenv("CMF_TILE_URL_TEMPLATE", "").strip() or DEFAULT_TILE_URL_TEMPLATE
            ),
            tile_subdomains=(
                os.getenv("CMF_TILE_SUBDOMAINS", "").strip() or DEFAULT_TILE_SUBDOMAINS
            ),
            tile_attribution=os.getenv("CMF_TILE_ATTRIBUTION", "© 百度地图").strip(),
            rate_limit_enabled=_env_bool("CMF_RATE_LIMIT_ENABLED", True),
            rate_limit_bubbles_per_min=_env_int("CMF_RATE_LIMIT_BUBBLES_PER_MIN", 60),
            rate_limit_listings_per_min=_env_int("CMF_RATE_LIMIT_LISTINGS_PER_MIN", 60),
            rate_limit_detail_per_min=_env_int("CMF_RATE_LIMIT_DETAIL_PER_MIN", 30),
            rate_limit_collections_post_per_min=_env_int(
                "CMF_RATE_LIMIT_COLLECTIONS_POST_PER_MIN", 15
            ),
            rate_limit_suggest_per_min=_env_int("CMF_RATE_LIMIT_SUGGEST_PER_MIN", 60),
            sync_window_start=os.getenv("CMF_SYNC_WINDOW_START", "09:00").strip(),
            sync_window_end=os.getenv("CMF_SYNC_WINDOW_END", "21:00").strip(),
            sync_jitter_min_sec=_env_float("CMF_SYNC_JITTER_MIN_SEC", 8.0),
            sync_jitter_max_sec=_env_float("CMF_SYNC_JITTER_MAX_SEC", 25.0),
        )
