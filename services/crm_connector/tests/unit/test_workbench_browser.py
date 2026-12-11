from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.application.workbench_browser import (
    COOKIE_DOMAINS,
    WorkbenchBrowser,
    looks_like_login_url,
    playwright_cookies,
    rental_detail_url,
)
from app.domain.errors import (
    AuthenticationRequiredError,
    UpstreamInvalidInputError,
    UpstreamNotConfiguredError,
)
from app.domain.models import ConnectionState, ProviderStatus
from app.domain.providers.credential_store import ActiveCredential
from app.infrastructure.settings import Settings


class FakeStore:
    def __init__(self, credential: ActiveCredential | None) -> None:
        self._credential = credential

    def load_active(self) -> ActiveCredential | None:
        return self._credential


def _credential(material: bytes = b'{"UCID":"1","puzu_lease_token":"tok"}') -> ActiveCredential:
    return ActiveCredential(
        session_id="sess-1",
        employee_principal="100000003",
        credential_material=material,
        expires_at=datetime(2026, 9, 1, tzinfo=UTC),
        credential_version=1,
    )


def test_rental_detail_url_is_workbench_not_kecom() -> None:
    assert rental_detail_url("106106022223") == (
        "https://lease-pz.link.lianjia.com/rent/house/detail/106106022223"
    )


@pytest.mark.parametrize(
    "listing_id",
    ["", "ab", "../etc", "https://evil.test/x", "1061 062", "id/../../x"],
)
def test_rental_detail_url_rejects_junk(listing_id: str) -> None:
    with pytest.raises(UpstreamInvalidInputError):
        rental_detail_url(listing_id)


def test_playwright_cookies_cover_sso_domains() -> None:
    cookies = playwright_cookies({"UCID": "1", "puzu_lease_token": "tok"})
    names = {(item["name"], item["domain"]) for item in cookies}
    assert ("puzu_lease_token", ".link.lianjia.com") in names
    assert set(COOKIE_DOMAINS) <= {item["domain"] for item in cookies}


def test_looks_like_login_url() -> None:
    assert looks_like_login_url("https://login.ke.com/login")
    assert looks_like_login_url(
        "https://lease-pz.link.lianjia.com/login?gotoURL=%252F"
    )
    assert not looks_like_login_url(
        "https://lease-pz.link.lianjia.com/rent/house/detail/106106022223"
    )


def test_open_requires_configured_store() -> None:
    browser = WorkbenchBrowser(Settings(), None)
    with pytest.raises(UpstreamNotConfiguredError):
        browser.open_rental_listing("106106022223")


def test_open_requires_active_cookies() -> None:
    settings = Settings()
    missing = WorkbenchBrowser(settings, FakeStore(None))
    with pytest.raises(AuthenticationRequiredError):
        missing.open_rental_listing("106106022223")
    empty = WorkbenchBrowser(settings, FakeStore(_credential(b"{}")))
    with pytest.raises(AuthenticationRequiredError):
        empty.open_rental_listing("106106022223")


def test_open_uses_injected_navigator_and_workbench_url() -> None:
    seen: list[tuple[str, list[dict]]] = []

    def navigator(url: str, cookies: list[dict]) -> str:
        seen.append((url, cookies))
        return url

    browser = WorkbenchBrowser(
        Settings(), FakeStore(_credential()), navigator=navigator
    )
    opened = browser.open_rental_listing("106106022223")
    assert opened.endswith("/rent/house/detail/106106022223")
    assert seen[0][0] == opened
    assert any(item["name"] == "puzu_lease_token" for item in seen[0][1])


def test_open_keepalive_auth_required_does_not_navigate() -> None:
    seen: list[str] = []

    class DeadSession:
        def run_keepalive(self) -> ProviderStatus:
            return ProviderStatus(ConnectionState.AUTH_REQUIRED, "expired")

    def navigator(url: str, _cookies: list[dict]) -> str:
        seen.append(url)
        return url

    browser = WorkbenchBrowser(
        Settings(),
        FakeStore(_credential()),
        session_provider=DeadSession(),
        navigator=navigator,
    )
    with pytest.raises(AuthenticationRequiredError):
        browser.open_rental_listing("106106022223")
    assert seen == []


def test_open_treats_login_redirect_as_auth_required() -> None:
    def navigator(_url: str, _cookies: list[dict]) -> str:
        return "https://login.ke.com/login"

    browser = WorkbenchBrowser(
        Settings(), FakeStore(_credential()), navigator=navigator
    )
    with pytest.raises(AuthenticationRequiredError):
        browser.open_rental_listing("106106022223")


def test_enterprise_sso_entries_count_and_allowlist() -> None:
    from app.application.enterprise_entries import (
        ENTERPRISE_SSO_ENTRIES,
        MOMA_APP_AUTH_MODE,
        MOMA_COPY_APP_ID,
        moma_app_id_from_url,
        moma_session_storage_key,
        resolve_enterprise_entry,
    )

    assert len(ENTERPRISE_SSO_ENTRIES) == 45
    moma = resolve_enterprise_entry("moma_main")
    assert moma.name == "Moma 主站"
    assert moma.url.startswith("https://")
    wandou = resolve_enterprise_entry("wandou_pc")
    assert wandou.name == "豌豆"
    assert wandou.auth_mode == "wandou_localstorage"
    moma_app = resolve_enterprise_entry("moma_copy_app")
    assert moma_app.name == "Moma 文案 App"
    assert moma_app.network == "direct"
    assert moma_app.auth_mode == MOMA_APP_AUTH_MODE
    assert moma_app.moma_app_id == MOMA_COPY_APP_ID
    assert moma_app_id_from_url(moma_app.url) == MOMA_COPY_APP_ID
    assert moma_app_id_from_url("https://example.test/no-uuid/") is None
    assert moma_session_storage_key(MOMA_COPY_APP_ID) == (
        f"{MOMA_COPY_APP_ID}.supabase.auth.token"
    )
    assert moma.moma_app_id is None
    for bad in ("", "unknown", "https://evil.test/", "../moma_main", "wandou"):
        with pytest.raises(UpstreamInvalidInputError):
            resolve_enterprise_entry(bad)


def test_playwright_sso_cookies_scope_tgc_strictly_to_login_host() -> None:
    from app.application.workbench_browser import playwright_sso_cookies

    cookies = playwright_sso_cookies(
        {"TGC": "TGT-123", "TGC_Secure": "TGT-SEC", "security_ticket": "st-1"},
        login_host="login.ke.com",
    )
    by_name = {c["name"]: c for c in cookies}
    assert set(by_name) == {"TGC", "TGC_Secure", "security_ticket"}
    assert by_name["TGC"]["domain"] == "login.ke.com"
    assert by_name["TGC"]["httpOnly"] is True
    assert by_name["TGC"]["secure"] is True
    assert by_name["TGC_Secure"]["domain"] == "login.ke.com"
    assert by_name["TGC_Secure"]["httpOnly"] is True
    assert by_name["security_ticket"]["domain"] == "login.ke.com"
    assert by_name["security_ticket"]["httpOnly"] is False


def test_open_enterprise_entry_injects_business_and_tgc_cookies() -> None:
    seen: list[tuple[str, list[dict]]] = []

    def navigator(url: str, cookies: list[dict]) -> str:
        seen.append((url, cookies))
        return url

    cred = ActiveCredential(
        session_id="sess-sso",
        employee_principal="100000003",
        credential_material=b'{"UCID":"1","puzu_lease_token":"tok"}',
        expires_at=datetime(2026, 9, 1, tzinfo=UTC),
        credential_version=1,
        refresh_material=b'{"TGC":"TGT-demo","security_ticket":"sec-1"}',
    )
    browser = WorkbenchBrowser(Settings(), FakeStore(cred), navigator=navigator)
    entry, opened = browser.open_enterprise_entry("moma_main")
    assert entry.entry_id == "moma_main"
    assert opened == entry.url
    injected = seen[0][1]
    tgc_items = [c for c in injected if c["name"] == "TGC"]
    assert len(tgc_items) == 1
    assert tgc_items[0]["domain"] == "login.ke.com"
    assert tgc_items[0]["httpOnly"] is True
    assert any(c["name"] == "puzu_lease_token" for c in injected)


def test_open_enterprise_direct_ready_skips_blocking_keepalive() -> None:
    calls = {"status": 0, "keepalive": 0}

    class ReadySession:
        def status(self) -> ProviderStatus:
            calls["status"] += 1
            return ProviderStatus(ConnectionState.READY, "ready")

        def run_keepalive(self) -> ProviderStatus:
            calls["keepalive"] += 1
            return ProviderStatus(ConnectionState.READY, "ready")

    browser = WorkbenchBrowser(
        Settings(),
        FakeStore(_credential()),
        session_provider=ReadySession(),
        navigator=lambda url, _cookies: url,
    )
    _entry, opened = browser.open_enterprise_entry("moma_main")
    assert opened.endswith("/nchat")
    assert calls["status"] == 1
    assert calls["keepalive"] == 0


def test_enterprise_status_is_local_only() -> None:
    unconfigured = WorkbenchBrowser(Settings(), None).enterprise_status()
    assert unconfigured["available"] is False
    assert unconfigured["authenticated"] is False
    assert unconfigured["state"] == "unconfigured"
    assert unconfigured["entry_count"] == 45

    cred = ActiveCredential(
        session_id="sess-sso",
        employee_principal="100000003",
        credential_material=b'{"UCID":"1"}',
        expires_at=datetime(2026, 9, 1, tzinfo=UTC),
        credential_version=1,
        refresh_material=b'{"TGC":"TGT-demo"}',
    )
    ready = WorkbenchBrowser(Settings(), FakeStore(cred)).enterprise_status()
    assert ready["available"] is True
    assert ready["authenticated"] is True
    assert ready["has_sso_ticket"] is True
    assert ready["state"] == "ready"
    assert ready["entry_count"] == 45


def test_existing_page_matches_host_and_path() -> None:
    from app.application.enterprise_entries import resolve_enterprise_entry

    class FakePage:
        def __init__(self, url: str) -> None:
            self.url = url

        def is_closed(self) -> bool:
            return False

    class FakeContext:
        def __init__(self, pages: list[FakePage]) -> None:
            self.pages = pages

    u1 = resolve_enterprise_entry("helper_ke").url
    u2 = resolve_enterprise_entry("letsai_ke").url
    u3 = resolve_enterprise_entry("lead_ke").url
    p1 = FakePage(u1)
    p2 = FakePage(u2)
    browser = WorkbenchBrowser(Settings(), FakeStore(_credential()))
    browser._context = FakeContext([p1, p2])
    assert browser._existing_page(u2) is p2
    assert browser._existing_page(u3) is None


def test_looks_like_login_url_catches_hash_login() -> None:
    assert looks_like_login_url("https://app-moma.ke.com/60758c5d/#/login")
    assert looks_like_login_url("https://wandou.ke.com/#/login?from=chat")
    assert not looks_like_login_url("https://wandou.ke.com/chat")


def test_open_enterprise_wandou_requires_puzu_token() -> None:
    seen: list[str] = []
    browser = WorkbenchBrowser(
        Settings(),
        FakeStore(_credential()),
        navigator=lambda url, _cookies: (seen.append(url), url)[1],
    )
    entry, opened = browser.open_enterprise_entry("wandou_pc")
    assert entry.entry_id == "wandou_pc"
    assert opened == "https://wandou.ke.com/chat"
    assert seen == ["https://wandou.ke.com/chat"]

    no_puzu = WorkbenchBrowser(
        Settings(),
        FakeStore(_credential(b'{"UCID":"1"}')),
        navigator=lambda url, _cookies: url,
    )
    with pytest.raises(AuthenticationRequiredError):
        no_puzu.open_enterprise_entry("wandou_pc")


def test_open_enterprise_moma_app_injects_tgc_only_sso_cookies() -> None:
    seen: list[tuple[str, list[dict]]] = []

    def navigator(url: str, cookies: list[dict]) -> str:
        seen.append((url, cookies))
        return url

    cred = ActiveCredential(
        session_id="sess-moma",
        employee_principal="100000003",
        credential_material=b'{"UCID":"1","puzu_lease_token":"biz-tok"}',
        expires_at=datetime(2026, 9, 1, tzinfo=UTC),
        credential_version=1,
        refresh_material=b'{"TGC":"TGT-demo","TGC_Secure":"TGT-sec"}',
    )
    browser = WorkbenchBrowser(Settings(), FakeStore(cred), navigator=navigator)
    entry, opened = browser.open_enterprise_entry("moma_copy_app")
    assert entry.entry_id == "moma_copy_app"
    assert opened == entry.url
    injected = seen[0][1]
    assert {c["name"] for c in injected} == {"TGC", "TGC_Secure"}
    assert all(c["domain"] == "login.ke.com" for c in injected)
    assert all(c["secure"] is True for c in injected)
    # Business CRM cookies must never be installed for the Moma app origin.
    assert not any(c["name"] == "puzu_lease_token" for c in injected)


def test_open_enterprise_moma_app_requires_tgc() -> None:
    browser = WorkbenchBrowser(
        Settings(),
        FakeStore(_credential(b'{"UCID":"1","puzu_lease_token":"biz-tok"}')),
        navigator=lambda url, _cookies: url,
    )
    with pytest.raises(AuthenticationRequiredError):
        browser.open_enterprise_entry("moma_copy_app")
