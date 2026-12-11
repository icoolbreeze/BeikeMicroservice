"""离线复核 2026-11-23 Moma/豌豆静态审计事实。

只读取本地 bundle 与脱敏证据，不访问网络，不执行目标 JavaScript，
不读取凭证库，不输出令牌、Cookie 值、个人信息或房源原值。
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SURFACE = ROOT / "outputs" / "moma-api-surface-2026-11-23"
COPY_BUNDLE = SURFACE / "moma-copy-index.js"
MAIN_BUNDLE = SURFACE / "moma-main-index.js"
WANDOU_BUNDLE = SURFACE / "wandou-index.js"
MINIMAL_EVIDENCE = (
    ROOT
    / "docs"
    / "kecom-security-audit-2026-11-20"
    / "evidence"
    / "minimal-round-2026-11-23.json"
)
DEFAULT_OUTPUT = SURFACE / "static-verification-2026-11-23.json"


def location(text: str, needle: str) -> dict[str, Any]:
    index = text.index(needle)
    return {
        "line": text.count("\n", 0, index) + 1,
        "column_zero_based": index - text.rfind("\n", 0, index) - 1,
        "marker": needle,
    }


def require(checks: list[dict[str, Any]], check_id: str, condition: bool,
            source: Path, text: str, needle: str) -> None:
    checks.append({
        "id": check_id,
        "passed": bool(condition),
        "source": source.relative_to(ROOT).as_posix(),
        "location": location(text, needle) if condition else None,
    })


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    copy_text = COPY_BUNDLE.read_text(encoding="utf-8")
    main_text = MAIN_BUNDLE.read_text(encoding="utf-8")
    wandou_text = WANDOU_BUNDLE.read_text(encoding="utf-8")
    minimal = json.loads(MINIMAL_EVIDENCE.read_text(encoding="utf-8"))
    checks: list[dict[str, Any]] = []

    require(checks, "webview-user-agent-gate", "Lianjia\\/(Alliance|HomeLink)" in copy_text,
            COPY_BUNDLE, copy_text, "Lianjia\\/(Alliance|HomeLink)")
    require(checks, "session-backup-name-and-lifetime",
            'const Ga="ke_sess_bak",yi=168*3600' in copy_text,
            COPY_BUNDLE, copy_text, 'const Ga="ke_sess_bak",yi=168*3600')
    require(checks, "session-backup-contains-both-tokens",
            "JSON.stringify({at:t,rt:s})" in copy_text,
            COPY_BUNDLE, copy_text, "JSON.stringify({at:t,rt:s})")
    cookie_marker = "document.cookie=`${Ga}=${a}; path=/; max-age=${yi}; SameSite=Lax`"
    require(checks, "session-backup-cookie-attributes", cookie_marker in copy_text,
            COPY_BUNDLE, copy_text, cookie_marker)
    require(checks, "session-backup-cookie-no-secure-or-httponly",
            cookie_marker in copy_text
            and "Secure" not in cookie_marker and "HttpOnly" not in cookie_marker,
            COPY_BUNDLE, copy_text, cookie_marker)
    require(checks, "popup-distributes-access-and-refresh-token",
            "const c={type:fi,access_token:n,refresh_token:i}" in copy_text,
            COPY_BUNDLE, copy_text, "const c={type:fi,access_token:n,refresh_token:i}")
    require(checks, "popup-postmessage-uses-exact-origin",
            "window.opener.postMessage(c,t)" in copy_text
            and "const t=window.location.origin" in copy_text,
            COPY_BUNDLE, copy_text, "window.opener.postMessage(c,t)")
    require(checks, "popup-broadcasts-both-tokens",
            "new BroadcastChannel(Ls())" in copy_text and "d.postMessage(c)" in copy_text,
            COPY_BUNDLE, copy_text, "new BroadcastChannel(Ls())")
    require(checks, "popup-custom-storage-no-targeted-removal",
            "localStorage.setItem(Ls()" in copy_text
            and "localStorage.removeItem(Ls()" not in copy_text,
            COPY_BUNDLE, copy_text, "localStorage.setItem(Ls()")
    require(checks, "popup-storage-global-clear-on-auth-errors",
            copy_text.count('localStorage.clear(),sessionStorage.clear(),window.location.href="#/login"') == 3,
            COPY_BUNDLE, copy_text, 'localStorage.clear(),sessionStorage.clear(),window.location.href="#/login"')
    require(checks, "webview-backup-cookie-cleared-on-signout",
            'if(t==="SIGNED_OUT"){vi();return}' in copy_text
            and 'document.cookie=`${Ga}=; path=/; max-age=0; SameSite=Lax`' in copy_text,
            COPY_BUNDLE, copy_text, 'if(t==="SIGNED_OUT"){vi();return}')

    require(checks, "crypto-decrypt-endpoint", "/supabase-crypto/decrypt" in copy_text,
            COPY_BUNDLE, copy_text, "/supabase-crypto/decrypt")
    require(checks, "crypto-envelope-key-header", '"X-Envelope-Key":Gn(r)' in copy_text,
            COPY_BUNDLE, copy_text, '"X-Envelope-Key":Gn(r)')
    require(checks, "crypto-request-body-shape",
            "chat_id:r,table_name:s,rows:t,columns:null" in copy_text,
            COPY_BUNDLE, copy_text, "chat_id:r,table_name:s,rows:t,columns:null")
    require(checks, "crypto-public-id-key-derivation",
            'digest("SHA-256",new TextEncoder().encode(s))' in copy_text
            and "return Yn(c,r)" in copy_text,
            COPY_BUNDLE, copy_text, "return Yn(c,r)")
    require(checks, "crypto-aes-gcm", '{name:"AES-GCM",iv:new Uint8Array(n)}' in copy_text,
            COPY_BUNDLE, copy_text, '{name:"AES-GCM",iv:new Uint8Array(n)}')

    public_signature_secret = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    require(checks, "hmac-secret-is-public-jwt-header",
            copy_text.count(f'"{public_signature_secret}"') == 6,
            COPY_BUNDLE, copy_text, f'const bt="{public_signature_secret}"')
    require(checks, "hmac-eleven-signature-call-sites",
            copy_text.count("Ke({method:") == 11,
            COPY_BUNDLE, copy_text, "Ke({method:")
    require(checks, "hmac-fields-have-no-delimiters",
            "c=`${s.toUpperCase()}${a}${r}${n}`" in copy_text,
            COPY_BUNDLE, copy_text, "c=`${s.toUpperCase()}${a}${r}${n}`")
    require(checks, "hmac-webcrypto-fallback-marker",
            'return"MOMA-NO-SIGN-WARNING"' in copy_text,
            COPY_BUNDLE, copy_text, 'return"MOMA-NO-SIGN-WARNING"')
    require(checks, "hmac-directory-query-not-signed",
            "url:i.pathname,secret:bt" in copy_text
            and '/aroute/users/page${a.toString()' in copy_text,
            COPY_BUNDLE, copy_text, "url:i.pathname,secret:bt")
    require(checks, "hmac-house-id-not-signed",
            "url:c.pathname,secret:Hi" in copy_text
            and "house_id=${encodeURIComponent(a)}" in copy_text,
            COPY_BUNDLE, copy_text, "url:c.pathname,secret:Hi")
    require(checks, "hmac-ai-body-not-signed",
            "url:r,secret:io" in copy_text and "fetch(t,{...s,headers:i})" in copy_text,
            COPY_BUNDLE, copy_text, "url:r,secret:io")

    require(checks, "admin-session-is-local-only",
            'localStorage.getItem("admin_session")' in copy_text
            and "c.adminId&&c.username&&c.loginTime" in copy_text,
            COPY_BUNDLE, copy_text, "c.adminId&&c.username&&c.loginTime")
    require(checks, "admin-login-direct-supabase-password-query",
            'se.from("admins").select("id, username, full_name, is_active").eq("username",t).eq("password_hash",$).eq("is_active",!0).single()' in copy_text,
            COPY_BUNDLE, copy_text, 'se.from("admins").select("id, username, full_name, is_active")')
    require(checks, "admin-password-unsalted-sha256",
            'const $=new TextEncoder().encode(w),l=await crypto.subtle.digest("SHA-256",$)' in copy_text,
            COPY_BUNDLE, copy_text, 'const $=new TextEncoder().encode(w),l=await crypto.subtle.digest("SHA-256",$)')
    require(checks, "admin-password-debug-unprotected-route",
            '{path:"/admin/password-debug",element:e.jsx(rc,{})}' in copy_text,
            COPY_BUNDLE, copy_text, '{path:"/admin/password-debug",element:e.jsx(rc,{})}')
    require(checks, "admin-password-hash-read",
            'se.from("admins").select("password_hash").eq("username",c).single()' in copy_text,
            COPY_BUNDLE, copy_text, 'se.from("admins").select("password_hash")')
    require(checks, "admin-password-hash-update",
            'se.from("admins").update({password_hash:l}).eq("username",c)' in copy_text,
            COPY_BUNDLE, copy_text, 'se.from("admins").update({password_hash:l})')
    require(checks, "admin-prompt-direct-write",
            'se.from("prompts").update({is_deleted:!0' in copy_text
            and 'se.from("prompts").insert({' in copy_text,
            COPY_BUNDLE, copy_text, 'se.from("prompts").update({is_deleted:!0')

    require(checks, "moma-html-to-pdf-url-parameter",
            'get("/moma_agent/html-to-pdf",{params:{url:e.htmlUrl,chat_id:e.chatId' in main_text,
            MAIN_BUNDLE, main_text, 'get("/moma_agent/html-to-pdf"')
    require(checks, "moma-shared-html-to-pdf-url-parameter",
            'get("/moma_agent/html-to-pdf/shared",{params:{share_token:e.shareToken,url:e.htmlUrl' in main_text,
            MAIN_BUNDLE, main_text, 'get("/moma_agent/html-to-pdf/shared"')
    require(checks, "moma-html-to-image-content-parameter",
            'post("/moma_agent/html-to-image",{chat_id:e.chatId,html_content:e.htmlContent' in main_text,
            MAIN_BUNDLE, main_text, 'post("/moma_agent/html-to-image"')
    require(checks, "moma-custom-mcp-config-test",
            'post("/connector/custom-mcp/test",{config_json:e}' in main_text,
            MAIN_BUNDLE, main_text, 'post("/connector/custom-mcp/test"')
    require(checks, "moma-groovy-filter-test",
            'post("/platform-api/test-groovy-filter",e)' in main_text,
            MAIN_BUNDLE, main_text, 'post("/platform-api/test-groovy-filter"')

    require(checks, "wandou-stream-resume",
            "/api/v3/aschat/stream/resume?streamId=${encodeURIComponent(e)}" in wandou_text,
            WANDOU_BUNDLE, wandou_text, "/api/v3/aschat/stream/resume?streamId=")
    require(checks, "wandou-bearer-from-local-storage",
            'localStorage.getItem(Ze)' in wandou_text
            and 't.set("Authorization",`Bearer ${n}`)' in wandou_text,
            WANDOU_BUNDLE, wandou_text, 't.set("Authorization",`Bearer ${n}`)')
    require(checks, "wandou-metadata-capability-url",
            "fetch(Pt(s.metadataUrl),{signal:n,credentials:\"omit\",cache:\"no-store\"})" in wandou_text,
            WANDOU_BUNDLE, wandou_text, "fetch(Pt(s.metadataUrl)")
    require(checks, "wandou-download-capability-url",
            "fetch(a,{method:\"HEAD\",credentials:\"omit\",cache:\"no-store\",signal:n})" in wandou_text,
            WANDOU_BUNDLE, wandou_text, "fetch(a,{method:\"HEAD\"")

    set_cookie_events = minimal["G3_cookie_attributes"]["moma_backend_chain"]["hops"][0]["set_cookie"]
    reissued = [
        item for item in set_cookie_events
        if item.get("name") == "prd-assistant-token-prod" and item.get("attrs", {}).get("httponly") is True
    ]
    if len(reissued) != 1:
        raise AssertionError("expected exactly one Moma session reissue event")
    attrs = reissued[0]["attrs"]
    cookie_evidence = {
        "source": MINIMAL_EVIDENCE.relative_to(ROOT).as_posix(),
        "name": "prd-assistant-token-prod",
        "domain": attrs.get("domain"),
        "path": attrs.get("path"),
        "expires": attrs.get("expires"),
        "secure_declared": "secure" in attrs,
        "httponly_declared": "httponly" in attrs,
        "samesite": attrs.get("samesite"),
        "note": "Only the reissue event is used; the preceding Max-Age=0 deletion event is not merged.",
    }

    result = {
        "meta": {
            "date": "2026-11-23",
            "mode": "offline-static-verification-only",
            "network_requests": 0,
            "target_javascript_executed": False,
            "secret_values_emitted": False,
        },
        "artifacts": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (COPY_BUNDLE, MAIN_BUNDLE, WANDOU_BUNDLE)
        },
        "checks": checks,
        "all_checks_passed": all(item["passed"] for item in checks),
        "moma_reissued_cookie": cookie_evidence,
        "classification": {
            "confirmed_static_mechanisms": [
                "Lianjia Alliance/HomeLink WebView stores access and refresh tokens in a seven-day JS-readable ke_sess_bak cookie without Secure/HttpOnly.",
                "Popup login distributes both tokens through opener.postMessage, BroadcastChannel and localStorage; this bundle has no targeted removal of the custom login storage key, while three unrelated 401 flows use global storage clears.",
                "Moma reissued session cookie lacks Secure; SameSite=Lax and HttpOnly are present.",
                "The admin UI trusts a forgeable localStorage admin_session; admin login and the unguarded password-debug page directly query/update Supabase admins.password_hash using unsalted SHA-256.",
                "The shared HMAC secret is a public JWT-header constant, and directory/house/AI signatures omit query parameters or request bodies.",
                "Wandou file metadata and download URLs are fetched with credentials omitted, consistent with capability URLs.",
            ],
            "candidates_requiring_runtime_confirmation": [
                "Supabase admins/prompts RLS: whether anonymous or ordinary users can read password hashes, reset admin passwords, or modify prompts",
                "supabase-crypto/decrypt authorization and arbitrary-ciphertext behavior",
                "Moma HTML/PDF renderer URL allowlist and internal-network reachability",
                "Moma custom MCP test configuration sandbox and outbound-connection policy",
                "Wandou stream resume object-level authorization",
                "Capability URL expiration, revocation and audience binding",
            ],
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "output": str(args.output),
        "checks": len(checks),
        "all_checks_passed": result["all_checks_passed"],
        "network_requests": 0,
    }, ensure_ascii=False))
    return 0 if result["all_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
