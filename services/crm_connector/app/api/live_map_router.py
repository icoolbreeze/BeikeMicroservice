"""Internal HTTP API router exposing live CRM map endpoints on port 8020."""

from __future__ import annotations

import hmac
import ipaddress
import os
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.application.live_map_bridge import (
    MAX_LISTING_PAGES,
    LiveMapBridge,
    LiveMapBridgeError,
)
from app.domain.errors import (
    AuthenticationRequiredError,
    NetworkRequiredError,
    UpstreamChangedError,
    UpstreamInvalidInputError,
    UpstreamRateLimitedError,
)
from app.infrastructure.settings import Settings, load_settings


class _BoundsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_lat: float = Field(ge=-90.0, le=90.0)
    max_lat: float = Field(ge=-90.0, le=90.0)
    min_lng: float = Field(ge=-180.0, le=180.0)
    max_lng: float = Field(ge=-180.0, le=180.0)


class _CirclePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)
    radius_m: float = Field(gt=0.0, le=50000.0)


class _LatLngPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90.0, le=90.0)
    lng: float = Field(ge=-180.0, le=180.0)


class LiveMapBubblesRequest(BaseModel):
    biz_type: Literal["rental", "sale"]
    bounds: _BoundsPayload | None = None
    zoom: int = Field(default=12, ge=1, le=22)
    circle: _CirclePayload | None = None
    polygon: list[_LatLngPayload] | None = Field(default=None, min_length=3, max_length=200)
    district_id: str | None = None
    biz_circle: str | None = None
    community_key: str | None = None
    subway_line_id: str | None = None
    subway_station_id: str | None = None
    max_subway_distance_m: int = Field(default=1500, ge=100, le=5000)
    filters: dict[str, Any] = Field(default_factory=dict)


class LiveMapListingsRequest(BaseModel):
    biz_type: Literal["rental", "sale"]
    bounds: _BoundsPayload | None = None
    circle: _CirclePayload | None = None
    polygon: list[_LatLngPayload] | None = Field(default=None, min_length=3, max_length=200)
    subway_line_id: str | None = None
    subway_station_id: str | None = None
    max_subway_distance_m: int = Field(default=1500, ge=100, le=5000)
    district_id: str | None = None
    biz_circle: str | None = None
    community_key: str | None = None
    filters: dict[str, Any] = Field(default_factory=dict)
    sort: Literal["value_asc", "price_asc", "price_desc", "area_desc", "latest"] = "value_asc"
    page: int = Field(default=1, ge=1, le=MAX_LISTING_PAGES)
    page_size: int = Field(default=20, ge=1, le=30)


class LiveMapDetailRequest(BaseModel):
    public_code: str = Field(min_length=4, max_length=64)


class LiveMapCodesRequest(BaseModel):
    public_codes: list[str] = Field(default_factory=list, max_length=50)


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    h = host.strip().lower()
    if h in ("localhost", "testclient"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _require_live_map_internal(request: Request) -> None:
    """Protect /api/v1/internal/live-map/* via X-Internal-Token or direct loopback."""
    settings: Settings = getattr(request.app.state, "crm_settings", None) or load_settings()
    configured = (settings.live_map_internal_token or "").strip()
    if configured:
        token = (request.headers.get("X-Internal-Token") or "").strip()
        if not token:
            raise HTTPException(
                status_code=401,
                detail={"code": "INTERNAL_TOKEN_MISSING", "message": "缺少内部鉴权 Token"},
                headers={"Cache-Control": "no-store"},
            )
        if not hmac.compare_digest(token, configured):
            raise HTTPException(
                status_code=403,
                detail={"code": "INTERNAL_TOKEN_INVALID", "message": "内部鉴权 Token 无效"},
                headers={"Cache-Control": "no-store"},
            )
        return

    if os.getenv("APP_ENV", "").lower() in {"prod", "production"}:
        raise HTTPException(
            status_code=503,
            detail={"code": "INTERNAL_AUTH_UNCONFIGURED", "message": "实时地图通道认证尚未配置"},
            headers={"Cache-Control": "no-store"},
        )

    for header_name in ("x-forwarded-for", "x-real-ip", "forwarded"):
        if request.headers.get(header_name):
            raise HTTPException(
                status_code=403,
                detail={"code": "PROXY_FORBIDDEN", "message": "未配置内部 Token 时禁止经反代访问"},
                headers={"Cache-Control": "no-store"},
            )
    client_host = request.client.host if request.client else None
    if not _is_loopback_host(client_host):
        raise HTTPException(
            status_code=403,
            detail={"code": "NON_LOOPBACK_FORBIDDEN", "message": "仅允许本机回环直连访问"},
            headers={"Cache-Control": "no-store"},
        )


def _get_bridge(request: Request) -> LiveMapBridge:
    bridge = getattr(request.app.state, "crm_live_map_bridge", None)
    if bridge is None:
        raise HTTPException(
            status_code=503,
            detail={"code": "LIVE_MAP_UNINITIALIZED", "message": "实时地图桥接服务未初始化"},
            headers={"Cache-Control": "no-store"},
        )
    return bridge


def _run_bridge(call: Any) -> Any:
    try:
        return call()
    except LiveMapBridgeError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": str(exc)},
            headers={"Cache-Control": "no-store"},
        ) from exc
    except AuthenticationRequiredError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "CRM_AUTH_REQUIRED", "message": "CRM 会话未登录或已过期"},
            headers={"Cache-Control": "no-store"},
        ) from exc
    except UpstreamRateLimitedError as exc:
        raise HTTPException(
            status_code=429,
            detail={"code": "CRM_UPSTREAM_RATE_LIMITED", "message": str(exc)},
            headers={"Cache-Control": "no-store"},
        ) from exc
    except (NetworkRequiredError, UpstreamChangedError) as exc:
        raise HTTPException(
            status_code=502,
            detail={"code": "CRM_UPSTREAM_UNAVAILABLE", "message": str(exc)},
            headers={"Cache-Control": "no-store"},
        ) from exc
    except UpstreamInvalidInputError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_LIVE_MAP_INPUT", "message": str(exc)},
            headers={"Cache-Control": "no-store"},
        ) from exc


router = APIRouter(
    prefix="/api/v1/internal/live-map",
    tags=["live_map_internal"],
    dependencies=[Depends(_require_live_map_internal)],
)


@router.get("/health")
def live_map_health(request: Request, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    bridge = _get_bridge(request)
    return _run_bridge(bridge.health)


@router.post("/bubbles")
def live_map_bubbles(
    body: LiveMapBubblesRequest, request: Request, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    bridge = _get_bridge(request)
    return _run_bridge(
        lambda: bridge.query_bubbles(
            biz_type=body.biz_type,
            bounds=body.bounds.model_dump() if body.bounds else None,
            zoom=body.zoom,
            circle=body.circle.model_dump() if body.circle else None,
            polygon=[p.model_dump() for p in body.polygon] if body.polygon else None,
            district_id=body.district_id,
            biz_circle=body.biz_circle,
            community_key=body.community_key,
            subway_line_id=body.subway_line_id,
            subway_station_id=body.subway_station_id,
            max_subway_distance_m=body.max_subway_distance_m,
            filters=body.filters,
        )
    )


@router.post("/listings")
def live_map_listings(
    body: LiveMapListingsRequest, request: Request, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    bridge = _get_bridge(request)
    return _run_bridge(
        lambda: bridge.query_listings(
            biz_type=body.biz_type,
            bounds=body.bounds.model_dump() if body.bounds else None,
            circle=body.circle.model_dump() if body.circle else None,
            polygon=[p.model_dump() for p in body.polygon] if body.polygon else None,
            subway_line_id=body.subway_line_id,
            subway_station_id=body.subway_station_id,
            max_subway_distance_m=body.max_subway_distance_m,
            district_id=body.district_id,
            biz_circle=body.biz_circle,
            community_key=body.community_key,
            filters=body.filters,
            sort=body.sort,
            page=body.page,
            page_size=body.page_size,
        )
    )


@router.post("/detail")
def live_map_detail(
    body: LiveMapDetailRequest, request: Request, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    bridge = _get_bridge(request)
    detail = _run_bridge(lambda: bridge.get_listing_detail(body.public_code))
    if detail is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "NOT_FOUND", "message": "未找到房源"},
            headers={"Cache-Control": "no-store"},
        )
    return detail


@router.post("/listings-by-codes")
def live_map_listings_by_codes(
    body: LiveMapCodesRequest, request: Request, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    bridge = _get_bridge(request)
    items = _run_bridge(lambda: bridge.get_listings_by_codes(body.public_codes))
    return {"items": items}


@router.get("/suggest")
def live_map_suggest(
    request: Request,
    response: Response,
    q: str = Query(min_length=1, max_length=80),
    biz_type: Literal["rental", "sale"] | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=20),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    bridge = _get_bridge(request)
    return _run_bridge(
        lambda: bridge.suggest_live(query=q, biz_type=biz_type, limit=limit)
    )
