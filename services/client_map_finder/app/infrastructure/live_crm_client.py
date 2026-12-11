"""HTTP client connecting client_map_finder (8030) to 8020 internal live-map APIs."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import httpx


class LiveMapUpstreamError(RuntimeError):
    """Structured error raised when the 8020 live-map bridge returns an error."""

    def __init__(self, message: str, *, status_code: int, code: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class LiveCrmMapClient:
    """Read-only HTTP adapter for `/api/v1/internal/live-map/*` endpoints."""

    def __init__(
        self,
        base_url: str,
        *,
        internal_token: str = "",
        timeout_seconds: float = 8.0,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        headers: dict[str, str] = {"Accept": "application/json"}
        if internal_token.strip():
            headers["X-Internal-Token"] = internal_token.strip()
        if client is not None:
            self._client = client
        else:
            self._client = httpx.Client(
                base_url=self._base_url,
                timeout=max(0.5, float(timeout_seconds)),
                headers=headers,
                transport=transport,
            )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def health(self) -> dict[str, Any]:
        return self._request_json("GET", "/api/v1/internal/live-map/health")

    def query_bubbles(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._request_json(
            "POST", "/api/v1/internal/live-map/bubbles", json_body=dict(payload)
        )

    def query_listings(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._request_json(
            "POST", "/api/v1/internal/live-map/listings", json_body=dict(payload)
        )

    def get_listing_detail(self, public_code: str) -> dict[str, Any] | None:
        try:
            return self._request_json(
                "POST",
                "/api/v1/internal/live-map/detail",
                json_body={"public_code": public_code},
            )
        except LiveMapUpstreamError as exc:
            if exc.status_code == 404 or exc.code == "NOT_FOUND":
                return None
            raise

    def get_listings_by_codes(
        self, public_codes: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        body = self._request_json(
            "POST",
            "/api/v1/internal/live-map/listings-by-codes",
            json_body={"public_codes": list(public_codes)},
        )
        items = body.get("items")
        return dict(items) if isinstance(items, Mapping) else {}

    def suggest(
        self,
        query: str,
        *,
        biz_type: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"q": query, "limit": limit}
        if biz_type in ("rental", "sale"):
            params["biz_type"] = biz_type
        return self._request_json(
            "GET", "/api/v1/internal/live-map/suggest", params=params
        )

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            resp = self._client.request(method, path, json=json_body, params=params)
        except httpx.TimeoutException as exc:
            raise LiveMapUpstreamError(
                f"Live CRM upstream timeout on {path}",
                status_code=503,
                code="CRM_UPSTREAM_UNAVAILABLE",
            ) from exc
        except httpx.HTTPError as exc:
            raise LiveMapUpstreamError(
                f"Live CRM transport error: {exc}",
                status_code=503,
                code="CRM_UPSTREAM_UNAVAILABLE",
            ) from exc

        if resp.status_code >= 400:
            code, msg = _extract_error_detail(resp)
            if resp.status_code == 404:
                raise LiveMapUpstreamError(msg or "Not found", status_code=404, code=code or "NOT_FOUND")
            if resp.status_code in (401, 403):
                mapped_code = code if code in ("CRM_AUTH_REQUIRED",) else "CRM_UPSTREAM_UNAVAILABLE"
                raise LiveMapUpstreamError(
                    msg or "Live CRM internal authentication failed",
                    status_code=503,
                    code=mapped_code,
                )
            if resp.status_code == 429:
                raise LiveMapUpstreamError(
                    msg or "实时查询过于频繁，请稍后重试",
                    status_code=429,
                    code=code or "CRM_UPSTREAM_RATE_LIMITED",
                )
            if resp.status_code == 400:
                raise LiveMapUpstreamError(
                    msg or "Invalid live map request",
                    status_code=400,
                    code=code or "INVALID_LIVE_MAP_INPUT",
                )
            mapped_status = resp.status_code if resp.status_code in (502, 503) else 502
            raise LiveMapUpstreamError(
                msg or f"Live CRM upstream error ({resp.status_code})",
                status_code=mapped_status,
                code=code or "CRM_UPSTREAM_UNAVAILABLE",
            )

        data = resp.json()
        if not isinstance(data, dict):
            raise LiveMapUpstreamError(
                "Invalid JSON response from Live CRM bridge",
                status_code=502,
                code="CRM_UPSTREAM_UNAVAILABLE",
            )
        return data


def _extract_error_detail(resp: httpx.Response) -> tuple[str | None, str | None]:
    try:
        body = resp.json()
    except Exception:
        return None, None
    if not isinstance(body, Mapping):
        return None, None
    detail = body.get("detail")
    if isinstance(detail, Mapping):
        raw_code = detail.get("code")
        raw_msg = detail.get("message")
        return (
            str(raw_code) if raw_code else None,
            str(raw_msg) if raw_msg else None,
        )
    if isinstance(detail, str):
        return (str(body.get("code")) if body.get("code") else None), detail
    return (
        str(body.get("code")) if body.get("code") else None,
        str(body.get("message")) if body.get("message") else None,
    )
