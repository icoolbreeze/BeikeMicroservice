"""FastAPI routes for client_map_finder (7 core read-only & share collection endpoints)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.responses import JSONResponse

from app.api.dependencies import get_map_service
from app.api.schemas import (
    BubblesRequest,
    CreateCollectionRequest,
    ListingsRequest,
)
from app.application.map_service import CollectionValidationError, MapFinderService
from app.domain.models import LatLng, MapBounds
from app.domain.sanitize import PUBLIC_CODE_RE, normalize_public_code
from app.infrastructure.live_crm_client import LiveMapUpstreamError

router = APIRouter()


def _upstream_http_error(exc: LiveMapUpstreamError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code,
        detail={"code": exc.code, "message": str(exc)},
    )


@router.get("/api/v1/health")
def health(svc: MapFinderService = Depends(get_map_service)):
    data = svc.health()
    return {"code": 0, "message": data["status"], "data": data}


@router.get("/api/v1/ready")
def readiness(svc: MapFinderService = Depends(get_map_service)) -> JSONResponse:
    data = svc.health()
    ready = data["status"] == "ok"
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": data.get("availability", "ready" if ready else "degraded"),
            "mode": data["mode"],
            "degraded_reasons": data["degraded_reasons"],
        },
    )


@router.get("/api/map/init")
def map_init(
    include_biz_borders: bool = Query(default=False),
    svc: MapFinderService = Depends(get_map_service),
):
    return {
        "code": 0,
        "message": "ok",
        "data": svc.get_init_payload(include_biz_borders=include_biz_borders),
    }


@router.post("/api/map/bubbles")
def map_bubbles(
    body: BubblesRequest,
    svc: MapFinderService = Depends(get_map_service),
):
    bounds = (
        MapBounds(
            min_lat=body.bounds.min_lat,
            max_lat=body.bounds.max_lat,
            min_lng=body.bounds.min_lng,
            max_lng=body.bounds.max_lng,
        )
        if body.bounds
        else None
    )
    circle = (
        (body.circle.lat, body.circle.lng, body.circle.radius_m)
        if body.circle
        else None
    )
    polygon = (
        [LatLng(lat=p.lat, lng=p.lng) for p in body.polygon]
        if body.polygon
        else None
    )
    try:
        data = svc.query_bubbles(
            biz_type=body.biz_type,
            bounds=bounds,
            zoom=body.zoom,
            circle=circle,
            polygon=polygon,
            district_id=body.district_id,
            biz_circle=body.biz_circle,
            community_key=body.community_key,
            subway_line_id=body.subway_line_id,
            subway_station_id=body.subway_station_id,
            max_subway_distance_m=body.max_subway_distance_m,
            filters=body.filters.model_dump(exclude_none=True),
        )
    except LiveMapUpstreamError as exc:
        raise _upstream_http_error(exc) from exc
    return {"code": 0, "message": "ok", "data": data}


@router.post("/api/map/listings")
def map_listings(
    body: ListingsRequest,
    svc: MapFinderService = Depends(get_map_service),
):
    bounds = (
        MapBounds(
            min_lat=body.bounds.min_lat,
            max_lat=body.bounds.max_lat,
            min_lng=body.bounds.min_lng,
            max_lng=body.bounds.max_lng,
        )
        if body.bounds
        else None
    )
    circle = (
        (body.circle.lat, body.circle.lng, body.circle.radius_m)
        if body.circle
        else None
    )
    polygon = (
        [LatLng(lat=p.lat, lng=p.lng) for p in body.polygon]
        if body.polygon
        else None
    )
    try:
        data = svc.query_listings(
            biz_type=body.biz_type,
            bounds=bounds,
            circle=circle,
            polygon=polygon,
            subway_line_id=body.subway_line_id,
            subway_station_id=body.subway_station_id,
            max_subway_distance_m=body.max_subway_distance_m,
            district_id=body.district_id,
            biz_circle=body.biz_circle,
            community_key=body.community_key,
            filters=body.filters.model_dump(exclude_none=True),
            sort=body.sort,
            page=body.page,
            page_size=body.page_size,
        )
    except LiveMapUpstreamError as exc:
        raise _upstream_http_error(exc) from exc
    return {"code": 0, "message": "ok", "data": data}


@router.get("/api/map/listings/{public_code}")
def map_listing_detail(
    public_code: str,
    svc: MapFinderService = Depends(get_map_service),
):
    normalized_code = normalize_public_code(public_code)
    if not PUBLIC_CODE_RE.match(normalized_code):
        raise HTTPException(status_code=404, detail="listing_not_found")
    try:
        detail = svc.get_listing_detail(normalized_code)
    except LiveMapUpstreamError as exc:
        raise _upstream_http_error(exc) from exc
    if detail is None:
        raise HTTPException(status_code=404, detail="listing_not_found")
    return {"code": 0, "message": "ok", "data": detail}


@router.get("/api/map/suggest")
def map_suggest(
    q: str = Query(min_length=1, max_length=64),
    biz_type: Literal["rental", "sale"] | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=20),
    svc: MapFinderService = Depends(get_map_service),
):
    try:
        data = svc.suggest(query=q, biz_type=biz_type, limit=limit)
    except LiveMapUpstreamError as exc:
        raise _upstream_http_error(exc) from exc
    return {"code": 0, "message": "ok", "data": data}


@router.post("/api/map/collections", status_code=201)
def create_collection(
    body: CreateCollectionRequest,
    svc: MapFinderService = Depends(get_map_service),
):
    try:
        data = svc.create_collection(
            kind=body.kind,
            title=body.title,
            subtitle=body.subtitle,
            default_biz=body.default_biz,
            config=body.config.model_dump(exclude_none=True),
            pinned_codes=body.pinned_codes,
        )
    except CollectionValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LiveMapUpstreamError as exc:
        raise _upstream_http_error(exc) from exc
    return {"code": 0, "message": "ok", "data": data}


@router.get("/api/map/collections/{short_id}")
def get_collection(
    short_id: str,
    svc: MapFinderService = Depends(get_map_service),
):
    try:
        data = svc.get_collection(short_id)
    except LiveMapUpstreamError as exc:
        raise _upstream_http_error(exc) from exc
    if data is None:
        raise HTTPException(status_code=404, detail="collection_not_found")
    return {"code": 0, "message": "ok", "data": data}
