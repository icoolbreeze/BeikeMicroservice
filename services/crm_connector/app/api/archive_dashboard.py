"""Additive dashboard endpoints; legacy archive contracts remain unchanged."""

from __future__ import annotations

import hmac
import ipaddress
import os
import sqlite3
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints
from app.api.schemas import (
    ArchiveStatusResponse,
    CommercialArchiveStatusResponse,
    SaleArchiveStatusResponse,
)
from app.application.archive_dashboard import activity, archive_snapshot, issues, vision_status
from app.application.client_map_admin import (
    ClientMapUnavailableError,
    CollectionInputError,
    CollectionNotFoundError,
    RebuildFailedError,
    RebuildInProgressError,
    client_map_status,
    create_custom_collection,
    get_collection_qr,
    list_collections_page,
    rebuild_public_map_index,
    resolve_codes,
    update_collection,
)
from app.application.publication_manifest import (
    PublicationManifest,
    PublicationManifestError,
    load_publication_manifest,
    update_publication_listings,
    update_publication_scope,
)
from app.infrastructure.settings import load_settings

router = APIRouter(prefix="/api/v1/archive", tags=["archive-dashboard"])
Business = Literal["rental", "sale", "commercial_rental", "commercial_sale"]


def runner_for(request: Request, biz: Business):
    runner = getattr(request.app.state, "crm_" + biz + "_archive_runner", None)
    if runner is None:
        raise HTTPException(503, detail={"code": "ARCHIVE_NOT_CONFIGURED"})
    return runner


@router.get("/{biz}/dashboard")
def dashboard(request: Request, response: Response, biz: Business) -> dict:
    runner = runner_for(request, biz)
    if biz == "rental":
        schema = ArchiveStatusResponse
    elif biz == "sale":
        schema = SaleArchiveStatusResponse
    else:
        schema = CommercialArchiveStatusResponse
    response.headers["Cache-Control"] = "no-store"
    try:
        status = schema.from_domain(runner.status()).model_dump(mode="json")
        snapshot = archive_snapshot(runner.store.db_path, status["detail_ttl_days"])
    except sqlite3.Error:
        raise HTTPException(503, detail={"code": "ARCHIVE_DASHBOARD_UNAVAILABLE"}) from None
    snapshot = dict(snapshot)
    if biz in ("commercial_rental", "commercial_sale"):
        snapshot["coverage_note"] = (
            "商办按全城物业类型（写字楼/商铺，del_type 13/14/15/16）分页采集，"
            "不依赖住宅14区或返回北京数据的上游区域字典；触顶或中断仅记为 partial 且不做下架。"
        )
    snapshot["activity"] = activity(
        status, snapshot, getattr(runner._settings, biz + "_archive_pause_seconds_max", 360)
    )
    current = (status.get("cursor") or {}).get("district_id")
    by_id = {str(row["district_id"] or ""): row for row in snapshot["districts"]}
    zeros = {key: 0 for key in (snapshot.get("totals") or {})}
    snapshot["districts"] = [
        {
            **district,
            **by_id.get(str(district["district_id"] or ""), zeros),
            "scan_state": "scanning"
            if district["district_id"] == current
            and status.get("running")
            and status.get("within_window")
            and status.get("enabled")
            else "unknown",
        }
        for district in status.get("districts", [])
    ]
    known_ids = {str(row["district_id"] or "") for row in snapshot["districts"]}
    fallback_prefix = (
        "成都市区县 "
        if biz in ("commercial_rental", "commercial_sale")
        else "未配置分区 "
    )
    snapshot["districts"].extend(
        {
            **row,
            "district_id": str(row["district_id"] or ""),
            "district_name": (
                fallback_prefix + str(row["district_id"])
                if row["district_id"]
                else "未返回区县编号"
            ),
            "scan_state": "unknown",
        }
        for did, row in by_id.items()
        if did not in known_ids
    )
    return {**status, "dashboard": snapshot}


@router.get("/{biz}/issues")
def archive_issues(
    request: Request,
    response: Response,
    biz: Business,
    status: Literal["failed", "skipped_unsupported"] = "failed",
    district_id: str | None = Query(None, max_length=32),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        return issues(
            runner_for(request, biz).store.db_path,
            status=status,
            district_id=district_id,
            page=page,
            page_size=page_size,
        )
    except sqlite3.Error:
        raise HTTPException(503, detail={"code": "ARCHIVE_ISSUES_UNAVAILABLE"}) from None


@router.get("/vision/status")
def archive_vision_status(request: Request, response: Response) -> dict:
    rental = runner_for(request, "rental").store.db_path
    sale = runner_for(request, "sale").store.db_path
    path = os.getenv("CC_ARCHIVE_VISION_DB_PATH", "").strip() or str(
        Path(rental).with_name("archive_vision.sqlite3")
    )
    source_paths = {"rental": rental, "sale": sale}
    for biz in ("commercial_rental", "commercial_sale"):
        runner = getattr(request.app.state, "crm_" + biz + "_archive_runner", None)
        if runner is not None:
            source_paths[biz] = runner.store.db_path
    response.headers["Cache-Control"] = "no-store"
    try:
        return vision_status(path, source_paths)
    except sqlite3.Error:
        raise HTTPException(503, detail={"code": "VISION_DASHBOARD_UNAVAILABLE"}) from None


class ClientMapCollectionCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    subtitle: str | None = Field(default=None, max_length=200)
    default_biz: Literal["rental", "sale"] = "rental"
    config: dict[str, Any] = Field(default_factory=dict)
    pinned_inputs: list[str] | str = Field(default_factory=list)


class ClientMapCollectionUpdateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    subtitle: str | None = Field(default=None, max_length=200)
    default_biz: Literal["rental", "sale"] | None = None
    config: dict[str, Any] | None = None
    pinned_inputs: list[str] | str | None = None
    is_active: bool | None = None


PublicationListingId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]


class ClientMapPublicationRequest(BaseModel):
    biz_type: Literal["rental", "sale"]
    listing_ids: list[PublicationListingId] = Field(min_length=1, max_length=50)
    approved: bool


class ClientMapPublicationScopeRequest(BaseModel):
    all_active_biz_types: set[Literal["rental", "sale"]]


class ClientMapResolveRequest(BaseModel):
    text: str = Field(default="", max_length=20000)


def _resolve_settings(request: Request):
    svc = getattr(request.app.state, "crm_connector_service", None)
    rental_runner = getattr(request.app.state, "crm_rental_archive_runner", None)
    return (
        getattr(svc, "_settings", None)
        or getattr(rental_runner, "_settings", None)
        or load_settings()
    )


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    h = host.strip().lower().strip("[]")
    if h in ("localhost", "testclient"):
        return True
    try:
        ip = ipaddress.ip_address(h)
        if ip.is_loopback:
            return True
        mapped = getattr(ip, "ipv4_mapped", None)
        return bool(mapped and mapped.is_loopback)
    except ValueError:
        return False


def _require_client_map_admin(request: Request) -> None:
    settings = _resolve_settings(request)
    admin_token = (getattr(settings, "client_map_admin_token", "") or "").strip()

    if admin_token:
        x_token = request.headers.get("x-admin-token")
        auth_header = request.headers.get("authorization")
        provided: str | None = None
        if x_token is not None and x_token.strip():
            provided = x_token.strip()
        elif auth_header is not None and auth_header.strip():
            parts = auth_header.strip().split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
                provided = parts[1].strip()
            else:
                raise HTTPException(
                    403,
                    detail={"code": "ADMIN_FORBIDDEN", "message": "无效的认证头格式"},
                )
        if not provided:
            raise HTTPException(
                401,
                detail={"code": "ADMIN_UNAUTHORIZED", "message": "缺少管理访问令牌"},
            )
        if not hmac.compare_digest(provided.encode("utf-8"), admin_token.encode("utf-8")):
            raise HTTPException(
                403,
                detail={"code": "ADMIN_FORBIDDEN", "message": "管理访问令牌错误"},
            )
        return

    if os.getenv("APP_ENV", "").lower() in {"prod", "production"}:
        raise HTTPException(503, detail={"code": "ADMIN_AUTH_UNCONFIGURED"})

    for proxy_hdr in ("x-forwarded-for", "x-real-ip", "forwarded"):
        if proxy_hdr in request.headers:
            raise HTTPException(
                403,
                detail={
                    "code": "ADMIN_PROXY_FORBIDDEN",
                    "message": "未配置管理令牌时禁止通过代理转发头访问",
                },
            )

    client_host = request.client.host if request.client else ""
    if not _is_loopback_host(client_host):
        raise HTTPException(
            403,
            detail={
                "code": "ADMIN_NON_LOOPBACK_FORBIDDEN",
                "message": "仅限本机回环直连访问",
            },
        )

    origin = request.headers.get("origin")
    if origin is not None:
        parsed = urlparse(origin.strip())
        if parsed.scheme not in ("http", "https") or not _is_loopback_host(parsed.hostname):
            raise HTTPException(
                403,
                detail={
                    "code": "ADMIN_ORIGIN_FORBIDDEN",
                    "message": "禁止非回环 Origin 访问",
                },
            )


def _client_map_context(request: Request) -> dict[str, str]:
    rental_runner = getattr(request.app.state, "crm_rental_archive_runner", None)
    sale_runner = getattr(request.app.state, "crm_sale_archive_runner", None)
    settings = _resolve_settings(request)
    rental_db = (
        rental_runner.store.db_path
        if rental_runner is not None
        else settings.rental_archive_db_path
    )
    sale_db = (
        sale_runner.store.db_path
        if sale_runner is not None
        else settings.sale_archive_db_path
    )
    vision_db = os.getenv("CC_ARCHIVE_VISION_DB_PATH", "").strip() or str(
        Path(rental_db).with_name("archive_vision.sqlite3")
    )
    return {
        "geo_db": settings.client_map_geo_master_db_path,
        "idx_db": settings.client_map_public_index_db_path,
        "icm_db": settings.client_map_internal_code_map_db_path,
        "share_db": settings.client_map_share_db_path,
        "base_url": settings.client_map_public_base_url,
        "rebuild_script": settings.client_map_rebuild_script,
        "publication_file": settings.client_map_publication_file,
        "rental_db": rental_db,
        "sale_db": sale_db,
        "vision_db": vision_db,
    }


def _publications_payload(manifest: PublicationManifest) -> dict[str, Any]:
    if not manifest.available:
        raise HTTPException(
            503, detail={"code": "PUBLICATION_UNAVAILABLE", "message": "公开房源清单不可用"}
        )
    return {
        "all_active_biz_types": sorted(manifest.all_active_biz_types),
        "items": [
            {
                "biz_type": biz_type,
                "listing_id": listing_id,
                "approved_at": manifest.listings[(biz_type, listing_id)].approved_at,
            }
            for biz_type, listing_id in sorted(manifest.listings)
            if manifest.is_listing_approved(biz_type, listing_id)
        ],
    }


@router.get("/client-map/publication-candidates", dependencies=[Depends(_require_client_map_admin)])
def client_map_publication_candidates(
    biz_type: Literal["rental", "sale"],
    request: Request,
    response: Response,
    q: str = Query(default="", max_length=100),
    page: int = Query(default=1, ge=1, le=100000),
    page_size: int = Query(default=12, ge=1, le=30),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    try:
        rows, total = runner_for(request, biz_type).store.list_listings(
            active=True, page=page, page_size=page_size, community_query=q,
            order_by_listing_id=True,
        )
    except sqlite3.Error:
        raise HTTPException(
            503, detail={"code": "ARCHIVE_UNAVAILABLE", "message": "归档房源暂不可用"}
        ) from None

    def number(value: Any) -> int | float | None:
        if type(value) in (int, float) and 0 < value < float("inf"):
            return value
        return None

    price_field = "monthly_rent_yuan" if biz_type == "rental" else "total_price_yuan"
    manifest = load_publication_manifest(_resolve_settings(request).client_map_publication_file)
    items = []
    for row in rows:
        payload = row.payload if isinstance(row.payload, dict) else {}
        archived = payload.get("list")
        listing = archived if isinstance(archived, dict) else payload
        layout = listing.get("layout")
        items.append({
            "listing_id": row.listing_id,
            "community": row.community,
            "layout": layout if isinstance(layout, str) else None,
            "area_sqm": number(listing.get("area_sqm")),
            "price_yuan": number(listing.get(price_field)),
            "is_public": manifest.is_listing_approved(biz_type, row.listing_id, active=True),
        })
    return {"items": items, "page": page, "page_size": page_size, "total": total}


@router.get("/client-map/publications", dependencies=[Depends(_require_client_map_admin)])
def client_map_list_publications(request: Request, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    return _publications_payload(
        load_publication_manifest(_resolve_settings(request).client_map_publication_file)
    )


@router.put("/client-map/publications", dependencies=[Depends(_require_client_map_admin)])
def client_map_update_publications(
    body: ClientMapPublicationRequest, request: Request, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    if body.approved and any(
        not listing_id.isascii() or not listing_id.isalnum()
        for listing_id in body.listing_ids
    ):
        raise HTTPException(
            400,
            detail={"code": "INVALID_LISTING_ID", "message": "请输入原始 CRM 房源编号"},
        )
    try:
        manifest = update_publication_listings(
            _resolve_settings(request).client_map_publication_file,
            body.biz_type,
            body.listing_ids,
            approved=body.approved,
        )
    except (OSError, ValueError, PublicationManifestError):
        raise HTTPException(
            503, detail={"code": "PUBLICATION_WRITE_FAILED", "message": "公开房源清单保存失败"}
        ) from None
    return _publications_payload(manifest)


@router.put("/client-map/publication-scope", dependencies=[Depends(_require_client_map_admin)])
def client_map_update_publication_scope(
    body: ClientMapPublicationScopeRequest, request: Request, response: Response,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    try:
        manifest = update_publication_scope(
            _resolve_settings(request).client_map_publication_file, body.all_active_biz_types,
        )
    except (OSError, ValueError, PublicationManifestError):
        raise HTTPException(
            503, detail={"code": "PUBLICATION_WRITE_FAILED", "message": "公开范围保存失败"}
        ) from None
    return _publications_payload(manifest)


@router.get("/client-map/status", dependencies=[Depends(_require_client_map_admin)])
def client_map_dashboard_status(request: Request, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    ctx = _client_map_context(request)
    try:
        return client_map_status(
            ctx["geo_db"],
            ctx["idx_db"],
            ctx["base_url"],
            internal_code_map_path=ctx["icm_db"],
            share_db_path=ctx["share_db"],
        )
    except sqlite3.Error:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_DB_ERROR"}) from None


@router.post("/client-map/rebuild-index", dependencies=[Depends(_require_client_map_admin)])
def client_map_rebuild_index(request: Request, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    ctx = _client_map_context(request)
    try:
        return rebuild_public_map_index(
            geo_master_path=ctx["geo_db"],
            public_index_path=ctx["idx_db"],
            internal_code_map_path=ctx["icm_db"],
            share_db_path=ctx["share_db"],
            rental_db_path=ctx["rental_db"],
            sale_db_path=ctx["sale_db"],
            vision_db_path=ctx["vision_db"],
            public_base_url=ctx["base_url"],
            script_path=ctx["rebuild_script"] or None,
            publication_file=ctx["publication_file"] or None,
        )
    except RebuildInProgressError as exc:
        raise HTTPException(409, detail={"code": "REBUILD_IN_PROGRESS", "message": str(exc)}) from exc
    except ClientMapUnavailableError as exc:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_UNAVAILABLE", "message": str(exc)}) from exc
    except RebuildFailedError as exc:
        raise HTTPException(500, detail={"code": "REBUILD_FAILED", "message": str(exc)}) from exc


@router.get("/client-map/collections", dependencies=[Depends(_require_client_map_admin)])
def client_map_list_collections(
    request: Request,
    response: Response,
    kind: Literal["agent_custom", "client_wishlist"] | None = Query(default=None),
    include_inactive: bool = Query(default=True),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    include_qr: bool = Query(default=False),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    ctx = _client_map_context(request)
    try:
        return list_collections_page(
            ctx["share_db"],
            ctx["base_url"],
            kind=kind,
            include_inactive=include_inactive,
            include_qr=include_qr,
            page=page,
            page_size=page_size,
        )
    except sqlite3.Error:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_DB_ERROR"}) from None


@router.get("/client-map/collections/{short_id}/qr", dependencies=[Depends(_require_client_map_admin)])
def client_map_collection_qr(
    short_id: str,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    ctx = _client_map_context(request)
    try:
        return get_collection_qr(
            ctx["share_db"],
            ctx["base_url"],
            short_id=short_id,
        )
    except CollectionNotFoundError as exc:
        raise HTTPException(404, detail={"code": "COLLECTION_NOT_FOUND", "message": str(exc)}) from exc
    except sqlite3.Error:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_DB_ERROR"}) from None


@router.post("/client-map/collections", status_code=201, dependencies=[Depends(_require_client_map_admin)])
def client_map_create_collection(
    body: ClientMapCollectionCreateRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    ctx = _client_map_context(request)
    try:
        return create_custom_collection(
            ctx["geo_db"],
            ctx["idx_db"],
            ctx["base_url"],
            internal_code_map_path=ctx["icm_db"],
            share_db_path=ctx["share_db"],
            title=body.title,
            subtitle=body.subtitle,
            default_biz=body.default_biz,
            config=body.config,
            pinned_inputs=body.pinned_inputs,
        )
    except CollectionInputError as exc:
        raise HTTPException(
            400,
            detail={
                "code": "INVALID_COLLECTION_INPUT",
                "message": str(exc),
                "missing_inputs": exc.missing_inputs,
            },
        ) from exc
    except ClientMapUnavailableError as exc:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_UNAVAILABLE", "message": str(exc)}) from exc
    except sqlite3.Error:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_DB_ERROR"}) from None


@router.patch("/client-map/collections/{short_id}", dependencies=[Depends(_require_client_map_admin)])
def client_map_update_collection(
    short_id: str,
    body: ClientMapCollectionUpdateRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    ctx = _client_map_context(request)
    try:
        return update_collection(
            ctx["geo_db"],
            ctx["idx_db"],
            ctx["base_url"],
            internal_code_map_path=ctx["icm_db"],
            share_db_path=ctx["share_db"],
            short_id=short_id,
            title=body.title,
            subtitle=body.subtitle,
            default_biz=body.default_biz,
            config=body.config,
            pinned_inputs=body.pinned_inputs,
            is_active=body.is_active,
        )
    except CollectionNotFoundError as exc:
        raise HTTPException(404, detail={"code": "COLLECTION_NOT_FOUND", "message": str(exc)}) from exc
    except CollectionInputError as exc:
        raise HTTPException(
            400,
            detail={
                "code": "INVALID_COLLECTION_INPUT",
                "message": str(exc),
                "missing_inputs": exc.missing_inputs,
            },
        ) from exc
    except ClientMapUnavailableError as exc:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_UNAVAILABLE", "message": str(exc)}) from exc
    except sqlite3.Error:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_DB_ERROR"}) from None


@router.post("/client-map/resolve-codes", dependencies=[Depends(_require_client_map_admin)])
def client_map_resolve_codes(
    body: ClientMapResolveRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    ctx = _client_map_context(request)
    try:
        return resolve_codes(
            ctx["geo_db"],
            ctx["idx_db"],
            ctx["rental_db"],
            ctx["sale_db"],
            body.text,
            internal_code_map_path=ctx["icm_db"],
            share_db_path=ctx["share_db"],
        )
    except ClientMapUnavailableError as exc:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_UNAVAILABLE", "message": str(exc)}) from exc
    except sqlite3.Error:
        raise HTTPException(503, detail={"code": "CLIENT_MAP_DB_ERROR"}) from None
