#!/usr/bin/env python3
"""Local single-user launcher for allowlisted enterprise entries.

Listens only on 127.0.0.1:18025 and lets the offline architecture
dashboard open allowlisted entries directly into an authenticated headed
browser window without persisting credentials on local disk.

Key guarantees:
- Strict static allowlist imported from crm_connector's enterprise_entries.
- Credentials stay strictly in memory (local DPAPI store first, then read-only
  SSH fetch from beike-server when local store is absent).
- Office-network entries automatically route through a managed local SSH
  SOCKS5 tunnel when local YunShu VPN is not running.
- Runs async_playwright on a dedicated continuously-pumping asyncio event loop
  thread, and never attaches lingering per-page CDP Debugger sessions, so
  opening popups / new tabs / document viewers never freezes the browser.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import concurrent.futures
import datetime as dt
import ipaddress
import json
import logging
import os
import posixpath
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Coroutine, Mapping, TypeVar
from urllib.parse import unquote, urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
CRM_ROOT = REPO_ROOT / "services" / "crm_connector"
if str(CRM_ROOT) not in sys.path:
    sys.path.insert(0, str(CRM_ROOT))

from app.application.enterprise_entries import (  # noqa: E402
    ENTERPRISE_SSO_ENTRIES,
    MOMA_APP_AUTH_MODE,
    MOMA_EXCHANGE_TIMEOUT_SECONDS,
    MOMA_SSO_BUTTON_TEXT,
    MOMA_USER_PATH_MARKER,
    EnterpriseSsoEntry,
    moma_session_storage_key,
    resolve_enterprise_entry,
)
from app.application.workbench_browser import looks_like_login_url  # noqa: E402
from app.domain.errors import (  # noqa: E402
    AuthenticationRequiredError,
    ConnectorError,
    UpstreamInvalidInputError,
)
from app.infrastructure.kecom_session_provider import _decode_material  # noqa: E402
from app.infrastructure.windows_dpapi_credential_store import (  # noqa: E402
    WindowsDpapiCredentialStore,
)

logger = logging.getLogger("enterprise_launcher")

T = TypeVar("T")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18025
DEFAULT_SSH_HOST = "beike-server"
DEFAULT_REMOTE_CRED_PATH = "/var/lib/crm-connector/credential_store.bin"
LOGIN_HOST = "login.ke.com"
TGC_ONLY_HOSTS = frozenset({"moma.ke.com", "app-moma.ke.com", "mknow.ke.com"})
WANDOU_AUTH_MODE = "wandou_localstorage"
WANDOU_ME_PATH_RE = re.compile(r"/api/v\d+/users/me(?:\?|$)")
MAX_OPEN_PAGES = 10
GOTO_TIMEOUT_MS = 35_000
CAS_SETTLE_SECONDS = 10.0
CRED_CACHE_TTL_SECONDS = 120.0
_OPEN_PATH_RE = re.compile(r"^/api/v1/workbench/enterprise/([^/]+)/open$")
_LOOPBACK_HOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_DASHBOARD_PATH = REPO_ROOT / "docs" / "architecture-dashboard.html"
DEFAULT_SERVICE_PORTS: dict[str, int] = {
    "crm_primary": 8020,
    "crm_fallback": 18020,
    "store_local": 8010,
    "store_proxy": 8080,
    "store_tunnel": 18080,
    "client_map_public": 8030,
    "property_verification": 8000,
}
_FORBIDDEN_SERVE_PARTS = frozenset(
    {".git", ".venv", ".ssh", ".claude", ".agents", "run", "storage", "__pycache__", "node_modules"}
)
_FORBIDDEN_SERVE_SUFFIXES = frozenset({".bin", ".sqlite", ".sqlite3", ".db", ".pem", ".key"})
_ALLOWED_TEXT_SUFFIXES = frozenset(
    {".md", ".py", ".yaml", ".yml", ".json", ".ps1", ".vbs", ".service", ".conf", ".example", ".txt", ".html"}
)
_DATA_JSON_RE = re.compile(r"const DATA = (\{.*?\});\s*\n", re.S)


@dataclass(frozen=True)
class CredentialBundle:
    business: dict[str, str]
    refresh: dict[str, str]
    source: str
    loaded_at: float

    @property
    def authenticated(self) -> bool:
        return bool(self.business or self.refresh)

    @property
    def has_sso_ticket(self) -> bool:
        return bool(self.refresh.get("TGC") or self.refresh.get("TGC_Secure"))


def parent_domains_for_host(host: str) -> list[str]:
    clean = (host or "").strip().lower()
    if not clean:
        return []
    parts = clean.split(".")
    domains: list[str] = [clean]
    if len(parts) >= 3:
        domains.append("." + ".".join(parts[-3:]))
    if len(parts) >= 2:
        domains.append("." + ".".join(parts[-2:]))
    out: list[str] = []
    for d in domains:
        if d not in out:
            out.append(d)
    return out


def build_entry_cookies(
    business: dict[str, str],
    refresh: dict[str, str],
    target_host: str,
    *,
    include_business: bool = True,
) -> list[dict[str, Any]]:
    cookies: list[dict[str, Any]] = []
    host_lower = (target_host or "").strip().lower()
    if include_business and host_lower not in TGC_ONLY_HOSTS:
        domains = parent_domains_for_host(host_lower)
        for name, val in business.items():
            if not val:
                continue
            for domain in domains:
                cookies.append(
                    {
                        "name": name,
                        "value": val,
                        "domain": domain,
                        "path": "/",
                        "secure": False,
                        "httpOnly": False,
                        "sameSite": "Lax",
                    }
                )
    for name, val in refresh.items():
        if not val:
            continue
        is_tgc = name in ("TGC", "TGC_Secure")
        cookies.append(
            {
                "name": name,
                "value": val,
                "domain": LOGIN_HOST,
                "path": "/",
                "secure": True,
                "httpOnly": is_tgc,
                "sameSite": "Lax",
            }
        )
    return cookies


def is_cas_transition_url(url: str) -> bool:
    if not url:
        return True
    if looks_like_login_url(url):
        return True
    lower = url.lower()
    return "ticket=st-" in lower or "/shiro-cas" in lower


def is_wandou_me_url(url: str) -> bool:
    return bool(WANDOU_ME_PATH_RE.search(url or ""))


is_wandou_user_me_url = is_wandou_me_url


def _is_yunshu_running() -> bool:
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq YunShu.exe", "/NH"],
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "yunshu.exe" in out.lower()
    except Exception:
        return False


class CredentialResolver:
    """Resolve active CRM/SSO cookies in memory (local DPAPI first, then remote SSH)."""

    def __init__(
        self,
        *,
        local_store_path: Path | None = None,
        ssh_host: str = DEFAULT_SSH_HOST,
        remote_cred_path: str = DEFAULT_REMOTE_CRED_PATH,
        cache_ttl: float = CRED_CACHE_TTL_SECONDS,
        remote_fetcher: Callable[[], bytes | None] | None = None,
    ) -> None:
        self._local_path = local_store_path or (CRM_ROOT / "run" / "credential_store.bin")
        self._ssh_host = ssh_host
        self._remote_cred_path = remote_cred_path
        self._cache_ttl = cache_ttl
        self._remote_fetcher = remote_fetcher
        self._lock = threading.Lock()
        self._cached: CredentialBundle | None = None

    def get(self, *, force_refresh: bool = False) -> CredentialBundle:
        with self._lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self._cached is not None
                and self._cached.authenticated
                and (now - self._cached.loaded_at) < self._cache_ttl
            ):
                return self._cached

            local = self._load_local()
            if local is not None and local.authenticated:
                self._cached = local
                return local

            remote = self._load_remote()
            if remote is not None and remote.authenticated:
                self._cached = remote
                return remote

            empty = CredentialBundle(business={}, refresh={}, source="none", loaded_at=now)
            self._cached = empty
            return empty

    def _load_local(self) -> CredentialBundle | None:
        if not self._local_path.is_file():
            return None
        try:
            store = WindowsDpapiCredentialStore(self._local_path)
            active = store.load_active()
            if active is None:
                return None
            business = _decode_material(active.credential_material)
            refresh = _decode_material(active.refresh_material)
            if not business and not refresh:
                return None
            return CredentialBundle(
                business=business,
                refresh=refresh,
                source="local",
                loaded_at=time.monotonic(),
            )
        except Exception as exc:
            logger.warning("local credential load failed: %s", exc.__class__.__name__)
            return None

    def _load_remote(self) -> CredentialBundle | None:
        raw: bytes | None
        if self._remote_fetcher is not None:
            raw = self._remote_fetcher()
        else:
            raw = self._fetch_remote_via_ssh()
        if not raw:
            return None
        try:
            payload = json.loads(raw.decode("utf-8"))
            cred_b64 = payload.get("credential_material_b64") or ""
            ref_b64 = payload.get("refresh_material_b64") or ""
            business = _decode_material(base64.b64decode(cred_b64.encode("ascii"))) if cred_b64 else {}
            refresh = _decode_material(base64.b64decode(ref_b64.encode("ascii"))) if ref_b64 else {}
            if not business and not refresh:
                return None
            return CredentialBundle(
                business=business,
                refresh=refresh,
                source=self._ssh_host,
                loaded_at=time.monotonic(),
            )
        except Exception as exc:
            logger.warning("remote credential parse failed: %s", exc.__class__.__name__)
            return None

    def _fetch_remote_via_ssh(self) -> bytes | None:
        if not self._ssh_host:
            return None
        cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "-o",
            "LogLevel=ERROR",
            self._ssh_host,
            f"cat {self._remote_cred_path}",
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=12,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode != 0 or not proc.stdout:
                logger.warning("ssh credential fetch exited code=%s", proc.returncode)
                return None
            return proc.stdout
        except Exception as exc:
            logger.warning("ssh credential fetch failed: %s", exc.__class__.__name__)
            return None


class PersistentSocksTunnel:
    """Lazy, auto-reconnecting local SSH SOCKS5 tunnel for office-network entries."""

    def __init__(self, host_alias: str = DEFAULT_SSH_HOST) -> None:
        self._host_alias = host_alias
        self._port: int | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=16)
        self._lock = threading.Lock()

    @staticmethod
    def _pick_free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    def is_healthy(self, timeout: float = 1.5) -> bool:
        if self._proc is None or self._proc.poll() is not None or self._port is None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", self._port), timeout=timeout) as sock:
                sock.settimeout(timeout)
                sock.sendall(b"\x05\x01\x00")
                reply = sock.recv(2)
                return len(reply) == 2 and reply[0] == 5
        except OSError:
            return False

    def ensure_started(self) -> int:
        with self._lock:
            if self.is_healthy():
                assert self._port is not None
                return self._port
            self._stop_locked()
            port = self._pick_free_port()
            cmd = [
                "ssh",
                "-N",
                "-D",
                f"127.0.0.1:{port}",
                "-o",
                "ExitOnForwardFailure=yes",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=10",
                "-o",
                "ServerAliveInterval=15",
                "-o",
                "ServerAliveCountMax=3",
                "-o",
                "LogLevel=ERROR",
                self._host_alias,
            ]
            self._stderr_tail.clear()
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._proc = proc
            self._port = port
            threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    detail = " | ".join(self._stderr_tail)[-160:]
                    self._stop_locked()
                    raise ConnectorError(f"办公网隧道启动失败 (code={proc.returncode}): {detail}")
                if self.is_healthy(timeout=0.8):
                    logger.info("office socks5 tunnel ready port=%s", port)
                    return port
                time.sleep(0.2)
            self._stop_locked()
            raise ConnectorError("办公网隧道启动超时，请检查 SSH 到 beike-server 连接")

    def _drain_stderr(self, proc: subprocess.Popen[bytes]) -> None:
        if proc.stderr is None:
            return
        try:
            for chunk in iter(proc.stderr.readline, b""):
                self._stderr_tail.append(chunk.decode("utf-8", "replace").strip())
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._port = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def _is_browser_closed_error(exc: Exception) -> bool:
    if not type(exc).__module__.startswith("playwright."):
        return False
    return type(exc).__name__ == "TargetClosedError" or any(
        marker in str(exc)
        for marker in (
            "Target page, context or browser has been closed",
            "Connection closed while reading from the driver",
        )
    )


class _BrowserSlot:
    """One headed async Playwright browser + context (direct / office / wandou)."""

    def __init__(self, name: str, *, headless: bool = False) -> None:
        self.name = name
        self.headless = headless
        self.browser: Any = None
        self.context: Any = None
        self.proxy_port: int | None = None
        self.wandou_seeded_token: str | None = None

    def is_alive(self, *, expected_proxy_port: int | None) -> bool:
        if self.browser is None or self.context is None:
            return False
        if self.proxy_port != expected_proxy_port:
            return False
        try:
            return bool(self.browser.is_connected())
        except Exception:
            return False

    async def aclose(self) -> None:
        ctx, br = self.context, self.browser
        self.context = None
        self.browser = None
        self.proxy_port = None
        self.wandou_seeded_token = None
        if ctx is not None:
            try:
                await ctx.close()
            except Exception:
                pass
        if br is not None:
            try:
                await br.close()
            except Exception:
                pass


class EnterpriseLauncher:
    """Thread-safe facade running async_playwright on a continuously pumping event loop.

    Using an always-running asyncio loop avoids the sync_playwright event-pump
    starvation that occurred while waiting on a blocking queue, and removing
    lingering per-page CDP Debugger sessions prevents Chromium's
    'Debugger paused in another tab' freeze when users click links or open
    document previews.
    """

    def __init__(
        self,
        resolver: CredentialResolver,
        tunnel: PersistentSocksTunnel,
        *,
        headless: bool = False,
        navigator: Callable[[EnterpriseSsoEntry, CredentialBundle, str], str] | None = None,
    ) -> None:
        self._resolver = resolver
        self._tunnel = tunnel
        self._headless = headless
        self._navigator = navigator
        self._closed = False
        self._playwright: Any = None
        self._direct_slot = _BrowserSlot("direct", headless=headless)
        self._office_slot = _BrowserSlot("office", headless=headless)
        self._wandou_slot = _BrowserSlot("wandou", headless=headless)
        self._op_lock: asyncio.Lock | None = None

        self._loop = asyncio.new_event_loop()
        self._loop_ready = threading.Event()
        self._worker = threading.Thread(
            target=self._run_loop, name="enterprise-playwright-loop", daemon=True
        )
        self._worker.start()
        self._loop_ready.wait(timeout=5.0)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._op_lock = asyncio.Lock()
        self._loop_ready.set()
        try:
            self._loop.run_forever()
        finally:
            try:
                self._loop.close()
            except Exception:
                pass

    def _submit(self, coro: Coroutine[Any, Any, T], *, timeout: float = 60.0) -> T:
        if self._closed or self._loop.is_closed():
            raise ConnectorError("enterprise launcher 已关闭")
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout)

    def status(self) -> dict[str, Any]:
        bundle = self._resolver.get(force_refresh=False)
        return {
            "available": True,
            "authenticated": bundle.authenticated,
            "has_sso_ticket": bundle.has_sso_ticket,
            "state": "ready" if bundle.authenticated else "auth_required",
            "entry_count": len(ENTERPRISE_SSO_ENTRIES),
            "credential_source": bundle.source,
            "office_tunnel_ready": self._tunnel.is_healthy(),
            "login_path": "http://127.0.0.1:8020/login",
        }

    def open_entry(self, entry_id: str) -> dict[str, Any]:
        entry = resolve_enterprise_entry(entry_id)
        bundle = self._resolver.get(force_refresh=False)
        if not bundle.authenticated:
            bundle = self._resolver.get(force_refresh=True)
        if not bundle.authenticated:
            raise AuthenticationRequiredError(
                "未取得有效的企业统一登录会话（本机与 beike-server 均无可用凭据）"
            )
        needs_tunnel = entry.network != "direct" and not _is_yunshu_running()
        mode = "office_tunnel" if needs_tunnel else "direct"
        if self._navigator is not None:
            final_url = self._navigator(entry, bundle, mode)
            if looks_like_login_url(final_url):
                raise AuthenticationRequiredError("目标站点跳转回登录页，企业会话可能已失效")
            return {
                "entry_id": entry.entry_id,
                "name": entry.name,
                "url": final_url,
                "opened": True,
                "mode": mode,
                "credential_source": bundle.source,
            }
        return self._submit(self._open_async(entry, bundle, needs_tunnel), timeout=60.0)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if not self._loop.is_closed():
                fut = asyncio.run_coroutine_threadsafe(self._shutdown_async(), self._loop)
                fut.result(timeout=10.0)
                self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass
        self._tunnel.close()

    async def _shutdown_async(self) -> None:
        await self._direct_slot.aclose()
        await self._office_slot.aclose()
        await self._wandou_slot.aclose()
        pw = self._playwright
        self._playwright = None
        if pw is not None:
            try:
                await pw.stop()
            except Exception:
                pass

    async def _ensure_playwright(self) -> Any:
        if self._playwright is not None:
            return self._playwright
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise ConnectorError("当前 Python 环境未安装 Playwright") from exc
        self._playwright = await async_playwright().start()
        return self._playwright

    async def _ensure_slot(self, slot: _BrowserSlot, *, proxy_port: int | None) -> Any:
        if slot.is_alive(expected_proxy_port=proxy_port):
            return slot.context
        await slot.aclose()
        args = ["--disable-features=Translate", "--no-first-run"]
        launch_kwargs: dict[str, Any] = {"headless": self._headless, "args": args}
        if proxy_port is not None:
            launch_kwargs["proxy"] = {"server": f"socks5://127.0.0.1:{proxy_port}"}
            args.append(
                "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1, EXCLUDE localhost"
            )
        try:
            browser = await self._launch_browser(launch_kwargs)
        except Exception as exc:
            if not _is_browser_closed_error(exc):
                raise
            logger.warning("Playwright driver disconnected; restarting browser runtime")
            await self._shutdown_async()
            browser = await self._launch_browser(launch_kwargs)

        # Chromium runs without attached page debugger sessions.
        try:
            context = await browser.new_context(no_viewport=True)
        except Exception:
            try:
                await browser.close()
            except Exception:
                pass
            raise
        slot.browser = browser
        slot.context = context
        slot.proxy_port = proxy_port
        slot.wandou_seeded_token = None
        return context

    async def _launch_browser(self, launch_kwargs: dict[str, Any]) -> Any:
        pw = await self._ensure_playwright()
        closed_error = None
        for channel in ("msedge", "chrome", None):
            kwargs = dict(launch_kwargs)
            if channel is not None:
                kwargs["channel"] = channel
            try:
                return await pw.chromium.launch(**kwargs)
            except Exception as exc:
                if _is_browser_closed_error(exc):
                    closed_error = exc
        if closed_error is not None:
            raise closed_error
        raise ConnectorError("无法启动本机 Edge/Chromium 浏览器")

    @staticmethod
    async def _bring_page_to_front(page: Any) -> None:
        try:
            await page.bring_to_front()
        except Exception as exc:
            if _is_browser_closed_error(exc):
                raise

    @staticmethod
    def _existing_page(
        context: Any,
        url: str,
        *,
        match_host_only_non_login: bool = False,
    ) -> Any | None:
        target = urlparse(url)
        target_host = (target.hostname or "").lower()
        target_key = (target_host, target.path.rstrip("/"))
        host_fallback = None
        for page in list(context.pages):
            try:
                if page.is_closed():
                    continue
                cur_url = page.url
                parsed = urlparse(cur_url)
                cur_host = (parsed.hostname or "").lower()
                current_key = (cur_host, parsed.path.rstrip("/"))
            except Exception:
                continue
            if current_key == target_key:
                return page
            if (
                match_host_only_non_login
                and cur_host == target_host
                and not looks_like_login_url(cur_url)
                and host_fallback is None
            ):
                host_fallback = page
        return host_fallback

    @staticmethod
    async def _trim_pages(context: Any, keep: Any) -> None:
        live = []
        for page in list(context.pages):
            try:
                if not page.is_closed():
                    live.append(page)
            except Exception:
                continue
        overflow = len(live) - MAX_OPEN_PAGES
        for page in live:
            if overflow <= 0:
                break
            if page is keep:
                continue
            try:
                await page.close()
            except Exception:
                pass
            overflow -= 1

    @staticmethod
    async def _wait_cas_settle(page: Any) -> str:
        deadline = time.monotonic() + CAS_SETTLE_SECONDS
        final = page.url
        while time.monotonic() < deadline and is_cas_transition_url(final):
            try:
                await page.wait_for_load_state("networkidle", timeout=1500)
            except Exception:
                pass
            await asyncio.sleep(0.35)
            final = page.url
        return final

    async def _navigate_once(
        self,
        slot: _BrowserSlot,
        proxy_port: int | None,
        entry: EnterpriseSsoEntry,
        bundle: CredentialBundle,
        *,
        include_business: bool,
    ) -> tuple[Any, str]:
        context = await self._ensure_slot(slot, proxy_port=proxy_port)
        host = urlparse(entry.url).hostname or ""
        cookies = build_entry_cookies(
            bundle.business, bundle.refresh, host, include_business=include_business
        )
        if cookies:
            await context.add_cookies(cookies)
        page = self._existing_page(context, entry.url)
        if page is None:
            page = await context.new_page()
            await self._trim_pages(context, keep=page)
        await page.goto(entry.url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
        final = await self._wait_cas_settle(page)
        await self._bring_page_to_front(page)
        return page, final

    async def _navigate_wandou_once(
        self,
        entry: EnterpriseSsoEntry,
        puzu_token: str,
    ) -> tuple[Any, str, bool | None]:
        context = await self._ensure_slot(self._wandou_slot, proxy_port=None)
        parsed = urlparse(entry.url)
        target_origin = f"{parsed.scheme}://{parsed.netloc}"

        # Reuse an already-authenticated Wandou tab (e.g. user navigated to /knowledge)
        # without clobbering their current page or spawning duplicate tabs.
        existing = self._existing_page(context, entry.url, match_host_only_non_login=True)
        if (
            existing is not None
            and self._wandou_slot.wandou_seeded_token == puzu_token
            and not looks_like_login_url(existing.url)
        ):
            try:
                await existing.evaluate(
                    "(arg) => { if (window.location.origin === arg.origin) window.localStorage.setItem('token', arg.token); }",
                    {"origin": target_origin, "token": puzu_token},
                )
            except Exception as exc:
                if _is_browser_closed_error(exc):
                    raise
            await self._bring_page_to_front(existing)
            return existing, existing.url, True

        # Seed context-level init script once per token value (never stack per-page scripts).
        if self._wandou_slot.wandou_seeded_token != puzu_token:
            init_js = (
                f"(() => {{ if (window.location.origin === {json.dumps(target_origin)}) {{ "
                f"try {{ window.localStorage.setItem('token', {json.dumps(puzu_token)}); }} catch (e) {{}} "
                f"}} }})();"
            )
            await context.add_init_script(init_js)
            self._wandou_slot.wandou_seeded_token = puzu_token

        page = existing
        if page is None:
            page = await context.new_page()
            await self._trim_pages(context, keep=page)

        me_ok: bool | None = None

        def _on_resp(resp: Any) -> None:
            nonlocal me_ok
            if is_wandou_me_url(getattr(resp, "url", "")):
                me_ok = (resp.status == 200)

        page.on("response", _on_resp)
        try:
            await page.goto(target_origin + "/", wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
            try:
                await page.evaluate(
                    "(arg) => { if (window.location.origin === arg.origin) window.localStorage.setItem('token', arg.token); }",
                    {"origin": target_origin, "token": puzu_token},
                )
            except Exception:
                pass
            await page.goto(entry.url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline and (looks_like_login_url(page.url) or me_ok is None):
                try:
                    await page.wait_for_load_state("networkidle", timeout=1500)
                except Exception:
                    pass
                await asyncio.sleep(0.25)
            await self._bring_page_to_front(page)
            final = page.url
        finally:
            try:
                page.remove_listener("response", _on_resp)
            except Exception:
                pass
        return page, final, me_ok

    async def _open_wandou_async(
        self,
        entry: EnterpriseSsoEntry,
        bundle: CredentialBundle,
    ) -> dict[str, Any]:
        puzu_token = (bundle.business.get("puzu_lease_token") or "").strip()
        if not puzu_token:
            bundle = await asyncio.to_thread(self._resolver.get, force_refresh=True)
            puzu_token = (bundle.business.get("puzu_lease_token") or "").strip()
        if not puzu_token:
            raise AuthenticationRequiredError(
                "未取得有效的 CRM puzu_lease_token，无法免登录进入豌豆"
            )

        page, final, me_ok = await self._navigate_wandou_once(entry, puzu_token)
        failed = looks_like_login_url(final) or me_ok is False
        if failed:
            fresh = await asyncio.to_thread(self._resolver.get, force_refresh=True)
            fresh_tok = (fresh.business.get("puzu_lease_token") or "").strip()
            if fresh_tok:
                bundle = fresh
                self._wandou_slot.wandou_seeded_token = None
                page, final, me_ok = await self._navigate_wandou_once(entry, fresh_tok)
                failed = looks_like_login_url(final) or me_ok is False

        if failed:
            raise AuthenticationRequiredError(
                "豌豆令牌校验失败或跳转回登录页，请先在 crm_connector 扫码刷新会话"
            )
        logger.info("opened wandou entry=%s final_host=%s me_ok=%s", entry.entry_id, urlparse(final).hostname, me_ok)
        return {
            "entry_id": entry.entry_id,
            "name": entry.name,
            "url": final,
            "opened": True,
            "mode": "wandou_token",
            "credential_source": bundle.source,
        }

    async def _open_moma_app_async(
        self,
        entry: EnterpriseSsoEntry,
        bundle: CredentialBundle,
    ) -> dict[str, Any]:
        app_id = entry.moma_app_id
        if not app_id:
            raise ConnectorError("文案 App 入口缺少 falcon App ID")
        storage_key = moma_session_storage_key(app_id)
        if not bundle.has_sso_ticket:
            bundle = await asyncio.to_thread(self._resolver.get, force_refresh=True)
        if not bundle.has_sso_ticket:
            raise AuthenticationRequiredError(
                "未取得有效的统一登录 TGC，无法为文案 App 换取 Supabase 会话"
            )

        context = await self._ensure_slot(self._direct_slot, proxy_port=None)
        cookies = build_entry_cookies(
            bundle.business, bundle.refresh, "app-moma.ke.com", include_business=False
        )
        if cookies:
            await context.add_cookies(cookies)
        page = self._existing_page(context, entry.url, match_host_only_non_login=True)
        if page is None:
            page = await context.new_page()
            await self._trim_pages(context, keep=page)

        await page.goto(entry.url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
        session_ready = await self._ensure_moma_app_session(page, storage_key)
        if not session_ready:
            # Retry once with a force-refreshed bundle and a clean cookie jar.
            fresh = await asyncio.to_thread(self._resolver.get, force_refresh=True)
            if fresh.has_sso_ticket:
                bundle = fresh
                try:
                    await context.clear_cookies()
                except Exception:
                    pass
                fresh_cookies = build_entry_cookies(
                    fresh.business, fresh.refresh, "app-moma.ke.com", include_business=False
                )
                if fresh_cookies:
                    await context.add_cookies(fresh_cookies)
                await page.goto(entry.url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
                session_ready = await self._ensure_moma_app_session(page, storage_key)

        if not session_ready:
            raise AuthenticationRequiredError(
                "文案 App 统一登录换票未完成（#/login 未建立 Supabase 会话），"
                "请先在 crm_connector 扫码刷新 TGC 后重试"
            )
        await self._bring_page_to_front(page)
        final = page.url
        logger.info("opened moma app entry=%s final_host=%s", entry.entry_id, urlparse(final).hostname)
        return {
            "entry_id": entry.entry_id,
            "name": entry.name,
            "url": final,
            "opened": True,
            "mode": MOMA_APP_AUTH_MODE,
            "credential_source": bundle.source,
        }

    async def _ensure_moma_app_session(self, page: Any, storage_key: str) -> bool:
        """Drive the #/login SSO button and wait for the Supabase session to install."""
        user_ok = False

        def _on_response(resp: Any) -> None:
            nonlocal user_ok
            if MOMA_USER_PATH_MARKER in (getattr(resp, "url", "") or ""):
                user_ok = user_ok or getattr(resp, "status", 0) == 200

        page.on("response", _on_response)
        try:
            token = await self._read_moma_session_token(page, storage_key)
            # An existing tab / persistent context may already hold the session:
            # give the SDK a short grace window before touching the login button.
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline:
                if token or user_ok:
                    return True
                if looks_like_login_url(page.url):
                    break
                await asyncio.sleep(0.4)
                token = await self._read_moma_session_token(page, storage_key)

            if not token and not user_ok:
                clicked = await self._click_moma_sso_login(page)
                if not clicked:
                    return False
                deadline = time.monotonic() + MOMA_EXCHANGE_TIMEOUT_SECONDS
                while time.monotonic() < deadline:
                    await asyncio.sleep(0.4)
                    token = await self._read_moma_session_token(page, storage_key)
                    if token or user_ok:
                        return True
                    try:
                        await page.wait_for_load_state("networkidle", timeout=800)
                    except Exception:
                        pass
            return bool(token or user_ok)
        finally:
            try:
                page.remove_listener("response", _on_response)
            except Exception:
                pass

    @staticmethod
    async def _read_moma_session_token(page: Any, storage_key: str) -> str | None:
        try:
            return await page.evaluate(
                "(arg) => { try { return window.localStorage.getItem(arg.key); } "
                "catch (e) { return null; } }",
                {"key": storage_key},
            )
        except Exception as exc:
            if _is_browser_closed_error(exc):
                raise
            return None

    @staticmethod
    async def _click_moma_sso_login(page: Any) -> bool:
        text_pattern = re.compile(re.escape(MOMA_SSO_BUTTON_TEXT).replace(" ", r"\s*"))
        locator_builders = (
            lambda: page.get_by_role("button", name=re.compile(r"SSO", re.IGNORECASE)),
            lambda: page.get_by_text(text_pattern),
            lambda: page.locator(
                "button:has-text('SSO'), a:has-text('SSO'), [role='button']:has-text('SSO')"
            ),
        )
        for build in locator_builders:
            try:
                locator = build().first
                if await locator.count() > 0 and await locator.is_visible():
                    await locator.click(timeout=3000)
                    return True
            except Exception as exc:
                if _is_browser_closed_error(exc):
                    raise
        return False

    async def _open_async(
        self,
        entry: EnterpriseSsoEntry,
        bundle: CredentialBundle,
        needs_tunnel: bool,
    ) -> dict[str, Any]:
        auth_mode = getattr(entry, "auth_mode", "cas_sso")
        if auth_mode == WANDOU_AUTH_MODE:
            slot = self._wandou_slot
        elif auth_mode == MOMA_APP_AUTH_MODE or not needs_tunnel:
            slot = self._direct_slot
        else:
            slot = self._office_slot

        assert self._op_lock is not None
        async with self._op_lock:
            try:
                return await self._open_once(entry, bundle, needs_tunnel)
            except Exception as exc:
                if not _is_browser_closed_error(exc):
                    raise
                logger.info("reopening browser for entry=%s after closure", entry.entry_id)
                await slot.aclose()
                return await self._open_once(entry, bundle, needs_tunnel)

    async def _open_once(
        self,
        entry: EnterpriseSsoEntry,
        bundle: CredentialBundle,
        needs_tunnel: bool,
    ) -> dict[str, Any]:
        if getattr(entry, "auth_mode", "cas_sso") == WANDOU_AUTH_MODE:
            return await self._open_wandou_async(entry, bundle)
        if getattr(entry, "auth_mode", "cas_sso") == MOMA_APP_AUTH_MODE:
            return await self._open_moma_app_async(entry, bundle)

        slot = self._office_slot if needs_tunnel else self._direct_slot
        proxy_port = await asyncio.to_thread(self._tunnel.ensure_started) if needs_tunnel else None
        mode = "office_tunnel" if needs_tunnel else "direct"
        host = (urlparse(entry.url).hostname or "").lower()
        include_business = host not in TGC_ONLY_HOSTS

        if not include_business and slot.context is not None:
            for stale_name in bundle.business.keys():
                try:
                    await slot.context.clear_cookies(domain=".ke.com", name=stale_name)
                except Exception:
                    break

        page, final = await self._navigate_once(
            slot, proxy_port, entry, bundle, include_business=include_business
        )

        # Retry 1: if stale business cookies caused a CAS loop, clear target cookies and retry with TGC-only
        if looks_like_login_url(final) and include_business:
            logger.info("retrying entry=%s with TGC-only after login redirect", entry.entry_id)
            try:
                await slot.context.clear_cookies()
            except Exception:
                pass
            page, final = await self._navigate_once(
                slot, proxy_port, entry, bundle, include_business=False
            )

        # Retry 2: force refresh credential bundle from beike-server / local store once
        if looks_like_login_url(final):
            fresh = await asyncio.to_thread(self._resolver.get, force_refresh=True)
            if fresh.authenticated:
                bundle = fresh
                try:
                    await slot.context.clear_cookies()
                except Exception:
                    pass
                page, final = await self._navigate_once(
                    slot, proxy_port, entry, bundle, include_business=False
                )

        if looks_like_login_url(final):
            raise AuthenticationRequiredError(
                "企业统一登录会话已过期或未完成自动跳转，请先在 crm_connector 扫码刷新会话"
            )

        logger.info("opened entry=%s mode=%s final_host=%s", entry.entry_id, mode, urlparse(final).hostname)
        return {
            "entry_id": entry.entry_id,
            "name": entry.name,
            "url": final,
            "opened": True,
            "mode": mode,
            "credential_source": bundle.source,
        }


def is_loopback_ip(host: str | None) -> bool:
    clean = (host or "").strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
    if "%" in clean:
        clean = clean.split("%", 1)[0]
    if not clean:
        return False
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_loopback)


def is_loopback_listener_host(host: str | None) -> bool:
    clean = (host or "").strip().lower()
    if clean == "localhost":
        return True
    return is_loopback_ip(clean)


def _parse_host_header(raw_host: str | None) -> tuple[str, int | None] | None:
    if not raw_host:
        return None
    clean = raw_host.strip()
    if not clean or any(ch in clean for ch in ("@", "/", "\\", " ", "\t", "\r", "\n")):
        return None
    if clean.startswith("["):
        end = clean.find("]")
        if end <= 1:
            return None
        hostname = clean[1:end].lower()
        rest = clean[end + 1 :]
        if not rest:
            port = None
        elif rest.startswith(":") and rest[1:].isdigit():
            port = int(rest[1:])
        else:
            return None
    elif clean.count(":") == 1:
        host_part, port_part = clean.split(":", 1)
        if not port_part.isdigit():
            return None
        hostname = host_part.lower()
        port = int(port_part)
    elif ":" in clean:
        return None
    else:
        hostname = clean.lower()
        port = None

    if hostname not in _LOOPBACK_HOST_NAMES:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    return hostname, port


def _is_valid_loopback_request_host(
    raw_hosts: list[str] | None, *, actual_port: int
) -> tuple[str, int | None] | None:
    if not raw_hosts or len(raw_hosts) != 1:
        return None
    parsed = _parse_host_header(raw_hosts[0])
    if parsed is None:
        return None
    hostname, port = parsed
    if port is not None and port != actual_port:
        return None
    return hostname, port


def _is_same_origin(
    origin: str | None, *, actual_port: int, host_name: str | None = None
) -> bool:
    if not origin or origin == "null":
        return False
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    if (
        parsed.scheme != "http"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        return False
    ohost = (parsed.hostname or "").lower()
    if ohost not in _LOOPBACK_HOST_NAMES:
        return False
    if host_name is not None and ohost != host_name:
        return False
    oport = parsed.port
    return oport == actual_port or (oport is None and actual_port == 80)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def _loopback_http_get(url: str, timeout: float) -> tuple[int, bytes]:
    parsed = urlparse(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port is None
    ):
        raise ValueError("only fixed 127.0.0.1 loopback URLs may be probed")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    req = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(65536)
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read(16384)
        except Exception:
            pass
        return int(exc.code), body


class ServiceStatusProber:
    """Probe strictly fixed local loopback ports for workbench navigation & status."""

    def __init__(
        self,
        *,
        port_overrides: Mapping[str, int] | None = None,
        timeout: float = 0.8,
        fetcher: Callable[[str, float], tuple[int, bytes]] | None = None,
    ) -> None:
        ports = dict(DEFAULT_SERVICE_PORTS)
        if port_overrides:
            for key, raw_port in port_overrides.items():
                if key not in DEFAULT_SERVICE_PORTS:
                    raise ValueError(f"unknown service key: {key}")
                port = int(raw_port)
                if not (1 <= port <= 65535):
                    raise ValueError(f"invalid port for {key}: {port}")
                ports[key] = port
        self._ports = ports
        self._timeout = float(timeout)
        self._fetcher = fetcher or _loopback_http_get

    @property
    def ports(self) -> dict[str, int]:
        return dict(self._ports)

    def _base(self, key: str) -> str:
        return f"http://127.0.0.1:{self._ports[key]}"

    def _probe_port(self, key: str) -> dict[str, Any]:
        base = self._base(key)
        port = self._ports[key]
        url = f"{base}/api/v1/health"
        entry: dict[str, Any] = {
            "key": key,
            "port": port,
            "base_url": base,
            "reachable": False,
            "service": None,
            "occupied": False,
        }
        try:
            status_code, raw = self._fetcher(url, self._timeout)
        except Exception:
            return entry

        if status_code != 200:
            entry["http_status"] = status_code
            entry["occupied"] = True
            return entry

        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            entry["occupied"] = True
            return entry

        if not isinstance(payload, dict):
            entry["occupied"] = True
            return entry

        if key.startswith("crm_"):
            if payload.get("service") == "crm_connector":
                entry["reachable"] = True
                entry["service"] = "crm_connector"
                entry["connection_state"] = payload.get("connection_state")
                entry["credential_valid"] = payload.get("credential_valid")
                entry["credential_expires_at"] = payload.get("credential_expires_at")
            else:
                entry["occupied"] = True
                entry["wrong_service"] = payload.get("service")
        elif key.startswith("store_"):
            if payload.get("service") == "store_media":
                entry["reachable"] = True
                entry["service"] = "store_media"
            else:
                entry["occupied"] = True
                entry["wrong_service"] = payload.get("service")
        elif key == "client_map_public":
            data = payload.get("data")
            if payload.get("code") == 0 and isinstance(data, dict):
                entry["reachable"] = True
                entry["service"] = "client_map_finder"
                entry["map_status"] = data.get("status")
                entry["mode"] = data.get("mode")
                entry["availability"] = data.get("availability")
            else:
                entry["occupied"] = True
                entry["wrong_service"] = payload.get("service")
        elif key == "property_verification":
            if payload.get("service") == "property_verification":
                entry["reachable"] = True
                entry["service"] = "property_verification"
                entry["env"] = payload.get("env")
            else:
                entry["occupied"] = True
                entry["wrong_service"] = payload.get("service")
        return entry

    def _probe_store_crm_proxy(self, store_base: str) -> bool:
        try:
            status_code, raw = self._fetcher(
                f"{store_base}/api/v1/archive/rental/status",
                self._timeout,
            )
            if status_code != 200:
                return False
            payload = json.loads(raw.decode("utf-8"))
            return isinstance(payload, dict) and ("enabled" in payload or "listing_total" in payload)
        except Exception:
            return False

    def probe_all(self) -> dict[str, Any]:
        keys = tuple(DEFAULT_SERVICE_PORTS.keys())
        ports_status: dict[str, dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(keys)) as pool:
            futs = {key: pool.submit(self._probe_port, key) for key in keys}
            for key, fut in futs.items():
                ports_status[key] = fut.result()

        crm_primary = ports_status["crm_primary"]
        crm_fallback = ports_status["crm_fallback"]
        if crm_primary["reachable"]:
            crm_direct = crm_primary
            crm_kind = "primary_8020"
        elif crm_fallback["reachable"]:
            crm_direct = crm_fallback
            crm_kind = "fallback_18020"
        else:
            crm_direct = None
            crm_kind = None

        store_local = ports_status["store_local"]
        store_proxy = ports_status["store_proxy"]
        store_tunnel = ports_status["store_tunnel"]
        if store_local["reachable"]:
            store_entry = store_local
            store_kind = "local_8010"
        elif store_proxy["reachable"]:
            store_entry = store_proxy
            store_kind = "proxy_8080"
        elif store_tunnel["reachable"]:
            store_entry = store_tunnel
            store_kind = "tunnel_18080"
        else:
            store_entry = None
            store_kind = None

        # Only probe store_media's /archive proxy readiness when direct crm_connector
        # is unavailable. Never use store_media as a client-map admin entrance.
        store_crm_proxy_ready = False
        if crm_direct is None and store_entry is not None:
            store_crm_proxy_ready = self._probe_store_crm_proxy(store_entry["base_url"])

        crm_direct_base = crm_direct["base_url"] if crm_direct else None
        store_media_base = store_entry["base_url"] if store_entry else None
        archive_embed_base = (
            crm_direct_base
            if crm_direct_base
            else (store_media_base if store_crm_proxy_ready else None)
        )
        crm_login_base = (
            crm_direct_base
            if crm_direct_base
            else (store_media_base if store_crm_proxy_ready else None)
        )
        client_map_public = ports_status["client_map_public"]
        pv_entry = ports_status["property_verification"]

        return {
            "checked_at": dt.datetime.now(dt.UTC).isoformat(),
            "ports": ports_status,
            "resolved": {
                "crm_direct_base": crm_direct_base,
                "crm_direct_kind": crm_kind,
                "crm_connection_state": crm_direct.get("connection_state") if crm_direct else None,
                "crm_credential_valid": crm_direct.get("credential_valid") if crm_direct else None,
                "crm_credential_expires_at": crm_direct.get("credential_expires_at") if crm_direct else None,
                "archive_embed_base": archive_embed_base,
                "archive_via_proxy": bool(crm_direct_base is None and archive_embed_base is not None),
                "client_map_admin_base": crm_direct_base,
                "crm_login_base": crm_login_base,
                "crm_login_via_proxy": bool(crm_direct_base is None and crm_login_base is not None),
                "store_media_base": store_media_base,
                "store_media_kind": store_kind,
                "store_crm_proxy_ready": store_crm_proxy_ready,
                "client_map_public_base": client_map_public["base_url"] if client_map_public["reachable"] else None,
                "client_map_public_status": client_map_public.get("map_status") if client_map_public["reachable"] else None,
                "property_verification_base": pv_entry["base_url"] if pv_entry["reachable"] else None,
            },
        }


def _collect_allowed_repo_paths_from_dashboard(html_text: str) -> frozenset[str]:
    m = _DATA_JSON_RE.search(html_text)
    if not m:
        return frozenset()
    try:
        data = json.loads(m.group(1).replace("<\\/", "</"))
    except Exception:
        return frozenset()
    if not isinstance(data, dict):
        return frozenset()

    candidates: set[str] = set()

    def _add_link_obj(obj: Any) -> None:
        if isinstance(obj, dict) and isinstance(obj.get("path"), str):
            candidates.add(obj["path"])

    for key in ("nodes", "deploy_units", "capabilities"):
        for item in data.get(key) or []:
            if isinstance(item, dict):
                for src in item.get("sources") or []:
                    _add_link_obj(src)
    for key in ("edges", "improvements"):
        for item in data.get(key) or []:
            if isinstance(item, dict):
                for ev in item.get("evidence") or []:
                    _add_link_obj(ev)
    for key in ("research_hub", "packages", "skeletons", "services", "boundary_rules"):
        for item in data.get(key) or []:
            if isinstance(item, dict):
                _add_link_obj(item.get("source"))
    for pl in (data.get("production") or {}).get("pipelines") or []:
        if isinstance(pl, dict) and isinstance(pl.get("source_path"), str):
            candidates.add(pl["source_path"])
    prod_doc = (data.get("production") or {}).get("source_doc")
    if isinstance(prod_doc, str):
        candidates.add(prod_doc)
    for sec in ("architecture", "security"):
        for src in ((data.get("enterprise") or {}).get(sec) or {}).get("sources") or []:
            _add_link_obj(src)
    for route in data.get("routes") or []:
        if isinstance(route, dict) and isinstance(route.get("file"), str):
            candidates.add(route["file"])
    for tool in data.get("mcp_tools") or []:
        if isinstance(tool, dict) and isinstance(tool.get("source"), str):
            candidates.add(tool["source"])
    for key in ("catalog_link", "generator_link"):
        _add_link_obj(data.get(key))

    safe: set[str] = set()
    for raw_rel in candidates:
        clean = raw_rel.replace("\\", "/").lstrip("/")
        if not clean or ".." in clean.split("/"):
            continue
        p = Path(clean)
        if any(part in _FORBIDDEN_SERVE_PARTS or part.startswith(".env") for part in p.parts):
            continue
        if p.suffix.lower() in _FORBIDDEN_SERVE_SUFFIXES or p.suffix.lower() not in _ALLOWED_TEXT_SUFFIXES:
            continue
        safe.add(clean)
    return frozenset(safe)


class _DashboardAssetCache:
    """Thread-safe cache for the generated workbench HTML and its allowlisted repo links."""

    def __init__(self, dashboard_path: Path, repo_root: Path = REPO_ROOT) -> None:
        self._dashboard_path = dashboard_path
        self._repo_root = repo_root.resolve()
        self._lock = threading.Lock()
        self._mtime_ns: int | None = None
        self._html_bytes: bytes | None = None
        self._allowed_paths: frozenset[str] = frozenset()

    def _refresh_locked(self) -> None:
        if not self._dashboard_path.is_file():
            self._mtime_ns = None
            self._html_bytes = None
            self._allowed_paths = frozenset()
            return
        stat = self._dashboard_path.stat()
        if self._mtime_ns == stat.st_mtime_ns and self._html_bytes is not None:
            return
        raw = self._dashboard_path.read_bytes()
        text = raw.decode("utf-8", errors="replace")
        self._html_bytes = raw
        self._mtime_ns = stat.st_mtime_ns
        self._allowed_paths = _collect_allowed_repo_paths_from_dashboard(text)

    def get_dashboard_html(self) -> bytes | None:
        with self._lock:
            self._refresh_locked()
            return self._html_bytes

    def resolve_allowlisted_file(self, url_path: str) -> Path | None:
        raw_path = unquote(url_path)
        if "\\" in raw_path or any(seg == ".." for seg in raw_path.split("/")):
            return None
        norm = posixpath.normpath("/" + raw_path).lstrip("/")
        if not norm or norm == "." or ".." in norm.split("/"):
            return None
        with self._lock:
            self._refresh_locked()
            allowed = self._allowed_paths
        if norm not in allowed:
            return None
        target = (self._repo_root / norm).resolve()
        try:
            target.relative_to(self._repo_root)
        except ValueError:
            return None
        if not target.is_file():
            return None
        return target


def make_handler(
    launcher: EnterpriseLauncher,
    *,
    dashboard_path: Path | None = None,
    prober: ServiceStatusProber | None = None,
    workbench_port: int = DEFAULT_PORT,
) -> type[BaseHTTPRequestHandler]:
    resolved_dashboard = (dashboard_path or DEFAULT_DASHBOARD_PATH).resolve()
    assets = _DashboardAssetCache(resolved_dashboard, repo_root=REPO_ROOT)
    status_prober = prober or ServiceStatusProber()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            logger.info("http %s - " + fmt, self.address_string(), *args)

        def _actual_port(self) -> int:
            try:
                return int(self.connection.getsockname()[1])
            except Exception:
                try:
                    return int(self.server.server_address[1])
                except Exception:
                    return workbench_port

        def _check_loopback_and_host(self) -> tuple[str, int] | None:
            try:
                listener_ip = str(self.server.server_address[0])
                sock_ip = str(self.connection.getsockname()[0])
                peer_ip = str(self.client_address[0])
            except Exception:
                return None
            if not (
                is_loopback_ip(listener_ip)
                and is_loopback_ip(sock_ip)
                and is_loopback_ip(peer_ip)
            ):
                return None
            actual_port = self._actual_port()
            raw_hosts = self.headers.get_all("Host")
            parsed_host = _is_valid_loopback_request_host(raw_hosts, actual_port=actual_port)
            if parsed_host is None:
                return None
            return parsed_host[0], actual_port

        def _send_security_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "no-referrer")

        def _write_cors(self, *, host_name: str, actual_port: int) -> bool:
            origin = self.headers.get("Origin")
            allowed = _is_same_origin(origin, actual_port=actual_port, host_name=host_name)
            if origin is not None:
                self.send_header("Vary", "Origin")
            if allowed and origin is not None:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
            return allowed

        def _send_json(
            self,
            status: int,
            payload: dict[str, Any],
            *,
            cors_ctx: tuple[str, int] | None = None,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            if cors_ctx is not None:
                self._write_cors(host_name=cors_ctx[0], actual_port=cors_ctx[1])
            self._send_security_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self._send_security_headers()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_redirect(self, location: str) -> None:
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", location)
            self._send_security_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _reject_forbidden(self, code: str = "FORBIDDEN_HOST", message: str = "forbidden host or non-loopback listener") -> None:
            self._send_json(403, {"detail": {"code": code, "message": message}}, cors_ctx=None)

        def do_OPTIONS(self) -> None:  # noqa: N802
            ctx = self._check_loopback_and_host()
            if ctx is None:
                self._reject_forbidden()
                return
            host_name, actual_port = ctx
            origin = self.headers.get("Origin")
            allowed = _is_same_origin(origin, actual_port=actual_port, host_name=host_name)
            self.send_response(HTTPStatus.NO_CONTENT if allowed else HTTPStatus.FORBIDDEN)
            if allowed:
                self._write_cors(host_name=host_name, actual_port=actual_port)
            elif origin is not None:
                self.send_header("Vary", "Origin")
            self._send_security_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            ctx = self._check_loopback_and_host()
            if ctx is None:
                self._reject_forbidden()
                return
            host_name, actual_port = ctx
            cors_ctx = (host_name, actual_port)
            path = urlparse(self.path).path
            if path == "/health":
                self._send_json(
                    200,
                    {"ok": True, "service": "enterprise-launcher", "workbench": True},
                    cors_ctx=cors_ctx,
                )
                return
            if path == "/api/v1/workbench/enterprise/status":
                self._send_json(200, launcher.status(), cors_ctx=cors_ctx)
                return
            if path == "/api/v1/workbench/services/status":
                report = status_prober.probe_all()
                url_host = f"[{host_name}]" if ":" in host_name else host_name
                actual_base = f"http://{url_host}:{actual_port}"
                report["workbench"] = {
                    "reachable": True,
                    "port": actual_port,
                    "base_url": actual_base,
                    "dashboard_url": f"{actual_base}/docs/architecture-dashboard.html",
                    "mode": "loopback",
                }
                report["enterprise_launcher"] = {
                    "available": True,
                    "entry_count": len(ENTERPRISE_SSO_ENTRIES),
                    "status_checked": False,
                }
                self._send_json(200, report, cors_ctx=cors_ctx)
                return
            if path == "/":
                self._send_redirect("/docs/architecture-dashboard.html")
                return
            if path in ("/workbench", "/workbench/"):
                self._send_redirect("/docs/architecture-dashboard.html#workbench")
                return
            if path == "/docs/architecture-dashboard.html":
                html_bytes = assets.get_dashboard_html()
                if html_bytes is None:
                    self._send_json(
                        503,
                        {
                            "detail": {
                                "code": "WORKBENCH_HTML_MISSING",
                                "message": "管理工作台页面尚未生成，请先运行 scripts/generate_architecture_dashboard.py",
                            }
                        },
                        cors_ctx=cors_ctx,
                    )
                    return
                self._send_bytes(200, html_bytes, "text/html; charset=utf-8")
                return

            allowed_file = assets.resolve_allowlisted_file(path)
            if allowed_file is not None:
                self._send_bytes(200, allowed_file.read_bytes(), "text/plain; charset=utf-8")
                return

            self._send_json(404, {"detail": {"code": "NOT_FOUND", "message": "not found"}}, cors_ctx=cors_ctx)

        def do_POST(self) -> None:  # noqa: N802
            ctx = self._check_loopback_and_host()
            if ctx is None:
                self._reject_forbidden()
                return
            host_name, actual_port = ctx
            origin = self.headers.get("Origin")
            if origin is not None and not _is_same_origin(origin, actual_port=actual_port, host_name=host_name):
                self._reject_forbidden(code="FORBIDDEN_ORIGIN", message="cross-origin POST is forbidden")
                return
            sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
                self._reject_forbidden(code="FORBIDDEN_ORIGIN", message="cross-site POST is forbidden")
                return
            cors_ctx = (host_name, actual_port)
            path = urlparse(self.path).path
            m = _OPEN_PATH_RE.fullmatch(path)
            if not m:
                self._send_json(404, {"detail": {"code": "NOT_FOUND", "message": "not found"}}, cors_ctx=cors_ctx)
                return
            entry_id = unquote(m.group(1))
            try:
                result = launcher.open_entry(entry_id)
                self._send_json(200, result, cors_ctx=cors_ctx)
            except UpstreamInvalidInputError as exc:
                self._send_json(400, {"detail": {"code": exc.code, "message": str(exc)}}, cors_ctx=cors_ctx)
            except AuthenticationRequiredError as exc:
                self._send_json(401, {"detail": {"code": exc.code, "message": str(exc)}}, cors_ctx=cors_ctx)
            except ConnectorError as exc:
                self._send_json(
                    getattr(exc, "status_code", 503),
                    {"detail": {"code": exc.code, "message": str(exc)}},
                    cors_ctx=cors_ctx,
                )
            except Exception as exc:
                logger.exception("unexpected error opening entry=%s", entry_id)
                self._send_json(
                    500,
                    {"detail": {"code": "LAUNCHER_ERROR", "message": str(exc)}},
                    cors_ctx=cors_ctx,
                )

    return Handler


def _parse_port_overrides(raw_json: str) -> dict[str, int] | None:
    raw = (raw_json or "").strip()
    if not raw:
        return None
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("service-ports-json must be a JSON object")
    out: dict[str, int] = {}
    for k, v in parsed.items():
        if k not in DEFAULT_SERVICE_PORTS:
            raise ValueError(f"unsupported service key: {k}")
        port = int(v)
        if not (1 <= port <= 65535):
            raise ValueError(f"invalid port for {k}: {port}")
        out[k] = port
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Local enterprise SSO & unified workbench launcher daemon.")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=int(os.getenv("BEIKE_ENTERPRISE_LAUNCHER_PORT", str(DEFAULT_PORT))))
    parser.add_argument("--ssh-host", default=os.getenv("BEIKE_SSH_HOST", DEFAULT_SSH_HOST))
    parser.add_argument("--dashboard-path", type=Path, default=DEFAULT_DASHBOARD_PATH)
    parser.add_argument("--service-ports-json", default=os.getenv("BEIKE_WORKBENCH_SERVICE_PORTS_JSON", ""))
    parser.add_argument("--log-file", type=Path, default=None)
    parser.add_argument("--headless", action="store_true", help="Headless mode for automated testing")
    args = parser.parse_args()

    log_kwargs: dict[str, Any] = {
        "level": logging.INFO,
        "format": "%(asctime)s %(levelname)s %(name)s: %(message)s",
    }
    if args.log_file is not None:
        args.log_file.parent.mkdir(parents=True, exist_ok=True)
        log_kwargs["filename"] = str(args.log_file)
        log_kwargs["encoding"] = "utf-8"
    logging.basicConfig(**log_kwargs)

    if not is_loopback_listener_host(args.host):
        logger.error("refusing to listen on non-loopback host=%r", args.host)
        return 2

    port_overrides = _parse_port_overrides(args.service_ports_json)
    resolver = CredentialResolver(ssh_host=args.ssh_host)
    tunnel = PersistentSocksTunnel(host_alias=args.ssh_host)
    launcher = EnterpriseLauncher(resolver, tunnel, headless=args.headless)
    prober = ServiceStatusProber(port_overrides=port_overrides)
    server = ThreadingHTTPServer(
        (args.host, args.port),
        make_handler(
            launcher,
            dashboard_path=args.dashboard_path,
            prober=prober,
            workbench_port=args.port,
        ),
    )
    server.daemon_threads = True
    logger.info(
        "workbench/enterprise launcher listening on %s:%s (entries=%d)",
        args.host,
        args.port,
        len(ENTERPRISE_SSO_ENTRIES),
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        launcher.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
