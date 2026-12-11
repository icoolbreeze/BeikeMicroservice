"""FastAPI app factory for client_map_finder.

Run locally:
    uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8030
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.router import router
from app.application.map_service import MapFinderService
from app.infrastructure.geo_master_store import GeoMasterStore
from app.infrastructure.live_crm_client import LiveCrmMapClient
from app.infrastructure.public_index_store import PublicIndexStore
from app.infrastructure.rate_limiter import RateLimitMiddleware, SlidingWindowRateLimiter
from app.infrastructure.settings import Settings
from app.infrastructure.share_store import ShareRuntimeStore

STATIC_DIR = Path(__file__).resolve().parent / "static"


class NoCacheStaticFiles(StaticFiles):
    """Serve static frontend assets with Cache-Control: no-cache."""

    async def get_response(self, path: str, scope):  # type: ignore[override]
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(
    *,
    settings: Settings | None = None,
    now: Callable[[], datetime] | None = None,
    rate_clock: Callable[[], float] | None = None,
    suggest_fallback: Callable[[str, str | None], list[dict[str, Any]]] | None = None,
    live_crm_client: Any | None = None,
) -> FastAPI:
    """Create and configure the isolated read-only client_map_finder FastAPI app."""
    cfg = settings or Settings.from_env()
    geo_master = GeoMasterStore(cfg.geo_master_db_path, readonly=True)
    public_index = PublicIndexStore(
        cfg.public_index_db_path,
        require_publishable=cfg.app_env.strip().lower() in {"prod", "production"},
    )
    share_db_path = cfg.share_db_path or str(
        Path(cfg.geo_master_db_path).with_name("share_collections.sqlite3")
    )
    share_store = ShareRuntimeStore(
        share_db_path,
        flush_interval_sec=cfg.share_view_flush_interval_sec,
        flush_batch_size=cfg.share_view_flush_batch_size,
    )
    resolved_live_client = live_crm_client
    owns_live_client = False
    if resolved_live_client is None and cfg.live_crm_base_url:
        resolved_live_client = LiveCrmMapClient(
            cfg.live_crm_base_url,
            internal_token=cfg.live_crm_internal_token,
            timeout_seconds=cfg.live_crm_timeout_seconds,
        )
        owns_live_client = True

    map_service = MapFinderService(
        settings=cfg,
        geo_master=geo_master,
        public_index=public_index,
        share_store=share_store,
        now=now,
        suggest_fallback=suggest_fallback,
        live_crm_client=resolved_live_client,
    )
    limiter = SlidingWindowRateLimiter(
        limits_per_min={
            "bubbles": cfg.rate_limit_bubbles_per_min,
            "listings": cfg.rate_limit_listings_per_min,
            "detail": cfg.rate_limit_detail_per_min,
            "collections_post": cfg.rate_limit_collections_post_per_min,
            "suggest": cfg.rate_limit_suggest_per_min,
        },
        enabled=cfg.rate_limit_enabled,
        clock=rate_clock,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            share_store.ensure_schema()
            yield
        finally:
            share_store.flush_views()
            if owns_live_client and resolved_live_client is not None:
                resolved_live_client.close()

    app = FastAPI(
        title="client_map_finder",
        description="客户版地图找房只读后端服务（租房 + 二手房，BD-09 坐标系）",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.geo_master = geo_master
    app.state.public_index = public_index
    app.state.share_store = share_store
    app.state.map_service = map_service
    app.state.rate_limiter = limiter
    app.state.live_crm_client = resolved_live_client

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
    )
    app.add_middleware(RateLimitMiddleware, limiter=limiter)
    app.include_router(router)

    if STATIC_DIR.exists():
        app.mount("/static", NoCacheStaticFiles(directory=str(STATIC_DIR)), name="static")

    def _serve_map_html() -> FileResponse:
        map_file = STATIC_DIR / "map.html"
        if not map_file.exists():
            raise HTTPException(status_code=404, detail="map_frontend_not_found")
        return FileResponse(
            str(map_file),
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/", include_in_schema=False)
    def page_root() -> FileResponse:
        return _serve_map_html()

    @app.get("/map", include_in_schema=False)
    def page_map() -> FileResponse:
        return _serve_map_html()

    @app.get("/s/{short_id}", include_in_schema=False)
    def page_share(short_id: str) -> FileResponse:  # noqa: ARG001
        return _serve_map_html()

    return app
