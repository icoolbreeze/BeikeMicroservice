"""In-memory per-IP sliding-window rate limiter & ASGI middleware."""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable


class SlidingWindowRateLimiter:
    """Thread-safe per-(ip, bucket) 60-second sliding window rate limiter."""

    def __init__(
        self,
        *,
        limits_per_min: dict[str, int],
        enabled: bool = True,
        window_sec: float = 60.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._limits = dict(limits_per_min)
        self._enabled = enabled
        self._window = window_sec
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    def check(self, client_ip: str, bucket: str) -> tuple[bool, int, int]:
        """Record request if under threshold.

        Returns `(allowed, limit, retry_after_sec)`.
        """
        if not self._enabled:
            return True, 0, 0
        limit = self._limits.get(bucket, 0)
        if limit <= 0:
            return True, 0, 0

        now = self._clock()
        cutoff = now - self._window
        key = (client_ip or "unknown", bucket)

        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry_after = max(1, int(self._window - (now - q[0])) + 1)
                return False, limit, retry_after
            q.append(now)
            return True, limit, 0


def classify_rate_bucket(method: str, path: str) -> str | None:
    m = method.upper()
    if m == "POST" and path == "/api/map/bubbles":
        return "bubbles"
    if m == "POST" and path == "/api/map/listings":
        return "listings"
    if m == "GET" and path.startswith("/api/map/listings/"):
        return "detail"
    if m == "POST" and path == "/api/map/collections":
        return "collections_post"
    if m == "GET" and path == "/api/map/suggest":
        return "suggest"
    return None


class RateLimitMiddleware:
    """Pure ASGI sliding-window rate limiter middleware."""

    def __init__(self, app, limiter: SlidingWindowRateLimiter) -> None:
        self.app = app
        self.limiter = limiter

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET")
        bucket = classify_rate_bucket(method, path)
        if bucket is None:
            await self.app(scope, receive, send)
            return

        client = scope.get("client")
        client_ip = client[0] if client else "unknown"
        allowed, limit, retry_after = self.limiter.check(client_ip, bucket)
        if allowed:
            await self.app(scope, receive, send)
            return

        body = json.dumps(
            {
                "code": 429,
                "message": "rate_limit_exceeded",
                "detail": f"Rate limit exceeded for {bucket} ({limit}/min)",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        headers = [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"retry-after", str(retry_after).encode("ascii")),
            (b"content-length", str(len(body)).encode("ascii")),
        ]
        await send({"type": "http.response.start", "status": 429, "headers": headers})
        await send({"type": "http.response.body", "body": body})
