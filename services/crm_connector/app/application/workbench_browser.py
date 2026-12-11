"""Headed Chromium that injects the stored CRM cookies and opens workbench pages.

Playwright runs on a dedicated live ``asyncio`` event loop thread via
``async_playwright`` with no persistent CDP Debugger sessions attached to user
tabs, preventing "Debugger paused in another tab" freezes and dialog deadlocks
when users interact with opened pages or spawn popups.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Coroutine, Mapping
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlparse

from app.application.enterprise_entries import (
    ENTERPRISE_SSO_ENTRIES,
    MOMA_APP_AUTH_MODE,
    MOMA_EXCHANGE_TIMEOUT_SECONDS,
    MOMA_SSO_BUTTON_TEXT,
    MOMA_USER_PATH_MARKER,
    EnterpriseSsoEntry,
    moma_session_storage_key,
    resolve_enterprise_entry,
)
from app.domain.errors import (
    AuthenticationRequiredError,
    ConnectorError,
    UpstreamInvalidInputError,
    UpstreamNotConfiguredError,
)
from app.domain.models import ConnectionState
from app.infrastructure.kecom_session_provider import _decode_material
from app.infrastructure.settings import Settings

logger = logging.getLogger(__name__)

T = TypeVar("T")

LISTING_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{5,31}$")
WORKBENCH_ORIGIN = "https://lease-pz.link.lianjia.com"
COOKIE_DOMAINS = (".link.lianjia.com", ".ke.com", ".lianjia.com")
CAS_LOGIN_ONLY_COOKIES = frozenset({"TGC", "TGC_Secure"})
MAX_OPEN_PAGES = 8
GOTO_TIMEOUT_MS = 30_000

Navigator = Callable[[str, list[dict[str, Any]]], str]


def normalize_listing_id(listing_id: str) -> str:
    value = (listing_id or "").strip()
    if not LISTING_ID_RE.fullmatch(value):
        raise UpstreamInvalidInputError("listing_id is not a valid CRM house code")
    return value


def rental_detail_url(listing_id: str) -> str:
    return f"{WORKBENCH_ORIGIN}/rent/house/detail/{normalize_listing_id(listing_id)}"


def looks_like_login_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    if host == "login.ke.com" or host.endswith(".login.ke.com"):
        return True
    if host.endswith("lianjia.com") and path.startswith("/login"):
        return True
    if host.endswith("ke.com") and path.startswith("/login"):
        return True
    fragment = (parsed.fragment or "").lstrip("/").lower()
    if (host.endswith("ke.com") or host.endswith("lianjia.com")) and (
        fragment == "login"
        or fragment.startswith("login?")
        or fragment.startswith("login/")
    ):
        return True
    return False


def playwright_cookies(raw: Mapping[str, str]) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "value": value,
            "domain": domain,
            "path": "/",
            "httpOnly": False,
            "secure": True,
            "sameSite": "Lax",
        }
        for name, value in raw.items()
        for domain in COOKIE_DOMAINS
    ]


def playwright_sso_cookies(
    raw: Mapping[str, str],
    *,
    login_host: str = "login.ke.com",
) -> list[dict[str, Any]]:
    """Build domain-isolated CAS SSO cookies (keeping TGC strictly on login_host)."""
    host = (login_host or "login.ke.com").strip().lower()
    out: list[dict[str, Any]] = []
    for name, value in raw.items():
        if not value:
            continue
        out.append(
            {
                "name": name,
                "value": value,
                "domain": host,
                "path": "/",
                "httpOnly": name in CAS_LOGIN_ONLY_COOKIES,
                "secure": True,
                "sameSite": "Lax",
            }
        )
    return out


class WorkbenchBrowser:
    """Reuse one headed Chromium on a live asyncio loop; refresh cookies on each open."""

    def __init__(
        self,
        settings: Settings,
        credential_store: Any | None,
        *,
        session_provider: Any | None = None,
        navigator: Navigator | None = None,
        state_path: Path | None = None,
    ) -> None:
        self._settings = settings
        self._store = credential_store
        self._session_provider = session_provider
        self._navigator = navigator
        self._state_path = state_path or (
            Path(settings.credential_store_path).expanduser().resolve().parent
            / "browser_state.json"
        )
        self._lock = threading.RLock()
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._seeded_wandou_token: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None

    def close(self) -> None:
        with self._lock:
            loop = self._loop
            thread = self._loop_thread
            self._loop = None
            self._loop_thread = None
            if loop is not None and loop.is_running():
                try:
                    fut = asyncio.run_coroutine_threadsafe(self._reset_async(), loop)
                    fut.result(timeout=10.0)
                except Exception:
                    pass
                try:
                    loop.call_soon_threadsafe(loop.stop)
                except Exception:
                    pass
                if thread is not None:
                    thread.join(timeout=3.0)
            else:
                self._context = None
                self._browser = None
                self._playwright = None
                self._seeded_wandou_token = None

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._loop.is_running():
                return self._loop
            loop = asyncio.new_event_loop()
            ready = threading.Event()

            def _runner() -> None:
                asyncio.set_event_loop(loop)
                ready.set()
                loop.run_forever()
                try:
                    pending = asyncio.all_tasks(loop)
                    for task in pending:
                        task.cancel()
                    if pending:
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                finally:
                    loop.close()

            thread = threading.Thread(
                target=_runner, name="crm-workbench-playwright-loop", daemon=True
            )
            thread.start()
            ready.wait(timeout=5.0)
            self._loop = loop
            self._loop_thread = thread
            return loop

    def _run_async(self, coro: Coroutine[Any, Any, T], *, timeout: float = 60.0) -> T:
        loop = self._ensure_loop()
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=timeout)

    def enterprise_status(self) -> dict[str, Any]:
        """Pure local status check for enterprise SSO direct launch (zero upstream calls)."""
        entry_count = len(ENTERPRISE_SSO_ENTRIES)
        if self._store is None:
            return {
                "available": False,
                "authenticated": False,
                "has_sso_ticket": False,
                "state": "unconfigured",
                "entry_count": entry_count,
                "login_path": "/login",
            }
        active = self._store.load_active()
        business = _decode_material(active.credential_material) if active else {}
        refresh = _decode_material(active.refresh_material) if active else {}
        authenticated = bool(business or refresh)
        has_sso_ticket = bool(refresh.get("TGC") or refresh.get("TGC_Secure"))
        state = "ready" if authenticated else "auth_required"
        provider = self._session_provider
        if provider is not None and hasattr(provider, "status"):
            try:
                p_status = provider.status()
                p_state = getattr(p_status, "state", None)
                if p_state is not None:
                    state = getattr(p_state, "value", str(p_state))
            except Exception:
                logger.debug("enterprise status provider probe skipped", exc_info=True)
        return {
            "available": True,
            "authenticated": authenticated,
            "has_sso_ticket": has_sso_ticket,
            "state": state,
            "entry_count": entry_count,
            "login_path": "/login",
        }

    def open_rental_listing(self, listing_id: str) -> str:
        url = rental_detail_url(listing_id)
        self._touch_session()
        cookies = self._load_cookies()
        injected = playwright_cookies(cookies)
        if self._navigator is not None:
            final = self._navigator(url, injected)
            self._reject_login_sync(final)
            return final
        return self._open_with_playwright(url, injected)

    def open_enterprise_entry(self, entry_id: str) -> tuple[EnterpriseSsoEntry, str]:
        """Open an allowlisted enterprise entry with injected CAS cookies or Wandou token."""
        entry = resolve_enterprise_entry(entry_id)
        self._touch_session_for_entry(entry)
        business, refresh = self._load_all_cookies()
        if entry.auth_mode == "wandou_localstorage":
            puzu_token = (business.get("puzu_lease_token") or "").strip()
            if not puzu_token:
                raise AuthenticationRequiredError(
                    "Active CRM credential is missing puzu_lease_token for Wandou launch"
                )
            if self._navigator is not None:
                final = self._navigator(entry.url, [])
                self._reject_login_sync(final)
                return entry, final
            final = self._open_wandou_with_playwright(entry.url, puzu_token)
            return entry, final
        if entry.auth_mode == MOMA_APP_AUTH_MODE:
            if not (refresh.get("TGC") or refresh.get("TGC_Secure")):
                raise AuthenticationRequiredError(
                    "Active CRM credential is missing TGC for Moma app SSO exchange"
                )
            login_host = urlparse(self._settings.crm_login_base).hostname or "login.ke.com"
            sso_cookies = playwright_sso_cookies(refresh, login_host=login_host)
            if self._navigator is not None:
                final = self._navigator(entry.url, sso_cookies)
                self._reject_login_sync(final)
                return entry, final
            final = self._open_moma_app_with_playwright(entry, sso_cookies)
            return entry, final
        login_host = urlparse(self._settings.crm_login_base).hostname or "login.ke.com"
        injected = playwright_cookies(business) + playwright_sso_cookies(
            refresh, login_host=login_host
        )
        if self._navigator is not None:
            final = self._navigator(entry.url, injected)
            self._reject_login_sync(final)
            return entry, final
        final = self._open_with_playwright(entry.url, injected, allow_cas_settle=True)
        return entry, final

    def _load_cookies(self) -> dict[str, str]:
        business, _refresh = self._load_all_cookies(require_business=True)
        return business

    def _load_all_cookies(
        self, *, require_business: bool = False
    ) -> tuple[dict[str, str], dict[str, str]]:
        if self._store is None:
            raise UpstreamNotConfiguredError(
                "workbench open requires a configured CRM credential store"
            )
        active = self._store.load_active()
        if active is None:
            raise AuthenticationRequiredError("No active CRM credential")
        business = _decode_material(active.credential_material)
        refresh = _decode_material(active.refresh_material)
        if require_business and not business:
            raise AuthenticationRequiredError("Active CRM credential has no cookies")
        if not business and not refresh:
            raise AuthenticationRequiredError("Active CRM credential has no cookies")
        return business, refresh

    def _touch_session_for_entry(self, entry: EnterpriseSsoEntry) -> None:
        """Avoid blocking public-direct launches on office-only keepalive probes."""
        provider = self._session_provider
        if provider is None:
            return
        local_state = None
        if hasattr(provider, "status"):
            try:
                local_state = getattr(provider.status(), "state", None)
            except Exception:
                local_state = None
        if local_state is ConnectionState.AUTH_REQUIRED:
            raise AuthenticationRequiredError(
                "CRM authorization expired; refresh failed, rescan required"
            )
        if entry.network == "direct" and local_state is ConnectionState.READY:
            return
        self._touch_session()

    def _touch_session(self) -> None:
        """Best-effort TGC renewal so the headed browser gets fresh cookies."""
        provider = self._session_provider
        if provider is None or not hasattr(provider, "run_keepalive"):
            return
        try:
            status = provider.run_keepalive()
        except AuthenticationRequiredError:
            raise
        except Exception:
            logger.debug("workbench keepalive skipped", exc_info=True)
            return
        state = getattr(status, "state", None)
        if state is ConnectionState.AUTH_REQUIRED:
            raise AuthenticationRequiredError(
                "CRM authorization expired; refresh failed, rescan required"
            )

    def _open_with_playwright(
        self,
        url: str,
        injected: list[dict[str, Any]],
        *,
        allow_cas_settle: bool = False,
    ) -> str:
        with self._lock:
            return self._run_async(
                self._open_with_playwright_async(
                    url, injected, allow_cas_settle=allow_cas_settle
                )
            )

    def _open_wandou_with_playwright(self, url: str, puzu_token: str) -> str:
        with self._lock:
            return self._run_async(self._open_wandou_with_playwright_async(url, puzu_token))

    async def _open_with_playwright_async(
        self,
        url: str,
        injected: list[dict[str, Any]],
        *,
        allow_cas_settle: bool = False,
    ) -> str:
        try:
            await self._ensure_browser_async()
            assert self._context is not None
            await self._context.add_cookies(injected)
            page = self._existing_page(url)
            if page is None:
                page = await self._context.new_page()
                await self._trim_pages_async(keep=page)
            await page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
            final = page.url
            if allow_cas_settle and looks_like_login_url(final):
                try:
                    await page.wait_for_load_state("networkidle", timeout=2500)
                    final = page.url
                except Exception:
                    final = page.url
            try:
                await page.bring_to_front()
            except Exception:
                pass
            await self._save_state_async()
            await self._reject_login_async(final, page)
            logger.info("workbench opened url_host=%s", urlparse(final).hostname)
            return final
        except (AuthenticationRequiredError, UpstreamInvalidInputError, ConnectorError):
            raise
        except Exception as exc:
            logger.exception("workbench open failed")
            await self._reset_async()
            raise ConnectorError(f"failed to open workbench: {exc}") from exc

    async def _open_wandou_with_playwright_async(self, url: str, puzu_token: str) -> str:
        parsed = urlparse(url)
        target_origin = f"{parsed.scheme}://{parsed.netloc}"
        try:
            await self._ensure_browser_async()
            assert self._context is not None
            if self._seeded_wandou_token != puzu_token:
                init_js = (
                    f"(() => {{ if (window.location.origin === {json.dumps(target_origin)}) {{ "
                    f"try {{ window.localStorage.setItem('token', {json.dumps(puzu_token)}); }} catch (e) {{}} "
                    f"}} }})();"
                )
                await self._context.add_init_script(init_js)
                self._seeded_wandou_token = puzu_token
            page = self._existing_page(url)
            if page is None:
                page = await self._context.new_page()
                await self._trim_pages_async(keep=page)
            await page.goto(target_origin + "/", wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
            try:
                await page.evaluate(
                    "(arg) => { if (window.location.origin === arg.origin) window.localStorage.setItem('token', arg.token); }",
                    {"origin": target_origin, "token": puzu_token},
                )
            except Exception:
                pass
            await page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
            try:
                await page.bring_to_front()
            except Exception:
                pass
            final = page.url
            await self._save_state_async()
            await self._reject_login_async(final, page)
            logger.info("workbench opened wandou url_host=%s", urlparse(final).hostname)
            return final
        except (AuthenticationRequiredError, UpstreamInvalidInputError, ConnectorError):
            raise
        except Exception as exc:
            logger.exception("workbench wandou open failed")
            await self._reset_async()
            raise ConnectorError(f"failed to open wandou workbench: {exc}") from exc

    def _open_moma_app_with_playwright(
        self,
        entry: EnterpriseSsoEntry,
        injected: list[dict[str, Any]],
    ) -> str:
        with self._lock:
            return self._run_async(self._open_moma_app_with_playwright_async(entry, injected))

    async def _open_moma_app_with_playwright_async(
        self,
        entry: EnterpriseSsoEntry,
        injected: list[dict[str, Any]],
    ) -> str:
        app_id = entry.moma_app_id
        if not app_id:
            raise ConnectorError("Moma app entry is missing its falcon App ID")
        storage_key = moma_session_storage_key(app_id)
        try:
            await self._ensure_browser_async()
            assert self._context is not None
            await self._context.add_cookies(injected)
            page = self._existing_page(entry.url)
            if page is None:
                page = await self._context.new_page()
                await self._trim_pages_async(keep=page)
            await page.goto(entry.url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
            session_ready = await self._ensure_moma_app_session(page, storage_key)
            if not session_ready:
                try:
                    await page.close()
                except Exception:
                    pass
                raise AuthenticationRequiredError(
                    "Moma app SSO exchange did not finish; CRM TGC may have expired"
                )
            try:
                await page.bring_to_front()
            except Exception:
                pass
            final = page.url
            await self._save_state_async()
            logger.info("workbench opened moma app url_host=%s", urlparse(final).hostname)
            return final
        except (AuthenticationRequiredError, UpstreamInvalidInputError, ConnectorError):
            raise
        except Exception as exc:
            logger.exception("workbench moma app open failed")
            await self._reset_async()
            raise ConnectorError(f"failed to open moma app workbench: {exc}") from exc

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
            # A persistent context may already hold the Supabase session: give the
            # SDK a short grace window to hydrate before touching the login button.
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
        except Exception:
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
            except Exception:
                continue
        return False

    @staticmethod
    def _reject_login_sync(url: str) -> None:
        if looks_like_login_url(url):
            raise AuthenticationRequiredError(
                "CRM session expired; workbench redirected to login"
            )

    @staticmethod
    async def _reject_login_async(url: str, page: Any | None) -> None:
        if not looks_like_login_url(url):
            return
        if page is not None:
            try:
                await page.close()
            except Exception:
                pass
        raise AuthenticationRequiredError(
            "CRM session expired; workbench redirected to login"
        )

    async def _ensure_browser_async(self) -> None:
        if self._browser is not None:
            try:
                if self._browser.is_connected():
                    return
            except Exception:
                pass
            await self._reset_async()
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise ConnectorError(
                "Playwright is not installed; cannot open the workbench browser"
            ) from exc
        playwright = await async_playwright().start()
        try:
            browser = await playwright.chromium.launch(
                headless=False,
                args=["--disable-features=Translate", "--no-first-run"],
            )
            storage_state = (
                str(self._state_path) if self._state_path.exists() else None
            )
            try:
                context = await browser.new_context(
                    no_viewport=True,
                    storage_state=storage_state,
                )
            except Exception:
                context = await browser.new_context(no_viewport=True)
        except Exception:
            try:
                await playwright.stop()
            except Exception:
                pass
            raise
        self._playwright = playwright
        self._browser = browser
        self._context = context
        self._seeded_wandou_token = None

    def _existing_page(self, url: str) -> Any | None:
        if self._context is None:
            return None
        target = urlparse(url)
        target_key = ((target.hostname or "").lower(), target.path.rstrip("/"))
        for page in list(self._context.pages):
            try:
                if page.is_closed():
                    continue
                parsed = urlparse(page.url)
                current_key = ((parsed.hostname or "").lower(), parsed.path.rstrip("/"))
            except Exception:
                continue
            if current_key == target_key:
                return page
        return None

    async def _trim_pages_async(self, keep: Any) -> None:
        if self._context is None:
            return
        live = []
        for page in list(self._context.pages):
            try:
                if page.is_closed():
                    continue
            except Exception:
                continue
            live.append(page)
        overflow = len(live) - MAX_OPEN_PAGES
        if overflow <= 0:
            return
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

    async def _save_state_async(self) -> None:
        if self._context is None:
            return
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            await self._context.storage_state(path=str(self._state_path))
        except Exception as exc:
            logger.debug("workbench save_state failed: %s", exc)

    async def _reset_async(self) -> None:
        context, browser, playwright = self._context, self._browser, self._playwright
        self._context = None
        self._browser = None
        self._playwright = None
        self._seeded_wandou_token = None
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass
        if playwright is not None:
            try:
                await playwright.stop()
            except Exception:
                pass
