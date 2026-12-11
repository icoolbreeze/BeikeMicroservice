"""五期登录态纵深补盲探针（视点 A，beike-server；单授权账号会话面）。

在云主机运行（可读 /var/lib/crm-connector/credential_store.bin）：
  python3 r5_session_deep.py
覆盖：
  T13 用户面全量 RPC 执行权限（应用 A 14 个，与匿名面对照）
  T15 用户面关键表空对象 INSERT 写权（42501 RLS 拒绝 vs 23502 约束拦截）
  T18 /api/admin/sudo 特权模拟面员工 RBAC
  T19 /api/internal/* 内部接口群公网网关屏蔽情况
  T20 运维/代理/调试/数据查询高危端点 RBAC
  T21 凭据类端点员工态鉴权

红线：只读 GET 为主；写仅空对象 INSERT（NOT NULL 保证不落真实行）；
不登出、不发短信、不触碰 OAST；证据只存状态码/errno/字段名/长度/盐化 hmac16，
令牌/Cookie 值只留内存不落盘。纯 stdlib，自包含（不依赖服务器旧版 ke_round2_lib）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac as _hmac
import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.cookiejar import Cookie, CookieJar

STORE_PATH = os.getenv("CREDENTIAL_STORE", "/var/lib/crm-connector/credential_store.bin")
BUNDLE = os.path.expanduser("~/beike-round2/outputs/moma-api-surface-2026-11-23/moma-copy-index.js")
OUT = os.path.expanduser("~/beike-round5/r5-session-deep-2026-11-24.json")

APP_MOMA = "https://app-moma.ke.com"
MOMA_BACKEND = "https://prd-assistant-backend.ke.com"
APP_ID = "60758c5d-5f65-47aa-8238-645d8caaffb1"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/138.0.0.0 Safari/537.36"
JWT_RE = re.compile(r'Ha="(eyJ[A-Za-z0-9_.-]+)"')
JWT_RE_FALLBACK = re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
ALLOWED_MOMA_HOSTS = {"login.ke.com", "prd-assistant-backend.ke.com", "moma.ke.com",
                      "app-prd.ke.com", "app-moma.ke.com"}
_SALT = secrets.token_bytes(16)


def hmac16(v: str | bytes) -> str:
    raw = v.encode() if isinstance(v, str) else v
    return _hmac.new(_SALT, raw, hashlib.sha256).hexdigest()[:16]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: ANN002, ANN003
        return None


def seed(jar: CookieJar, name: str, value: str, domain: str) -> None:
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def anon_apikey() -> str:
    text = open(BUNDLE, encoding="utf-8", errors="replace").read()
    m = JWT_RE.search(text)
    if m:
        return m.group(1)
    return sorted(set(JWT_RE_FALLBACK.findall(text)))[0]


def exchange_moma_session(jar: CookieJar) -> dict:
    """用 TGC 走官方 CAS 换 prd-assistant-token-prod（写入 jar，值不落盘）。"""
    opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(jar))
    service = MOMA_BACKEND + "/login"
    url = "https://login.ke.com/login?service=" + urllib.parse.quote(service, safe="")
    chain = []
    for _ in range(6):
        host = urllib.parse.urlsplit(url).netloc
        if host not in ALLOWED_MOMA_HOSTS:
            return {"ok": False, "reason": "redirect_host_outside_allowlist", "chain": chain}
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with opener.open(req, timeout=20) as r:
                chain.append({"http": r.status, "host": host})
                break
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location", "")
            chain.append({"http": e.code, "host": host,
                          "location_path": urllib.parse.urlsplit(loc).path if loc else ""})
            if not loc:
                break
            url = urllib.parse.urljoin(url, loc)
        except Exception as exc:  # noqa: BLE001
            chain.append({"http": None, "host": host, "transport_error": type(exc).__name__})
            break
    has_token = any(c.name == "prd-assistant-token-prod" and c.value for c in jar)
    return {"ok": has_token, "hop_count": len(chain), "chain": chain}


def exchange_supabase_token(jar: CookieJar) -> dict:
    """CAS 链换文案 App Supabase access_token（值只留内存）。"""
    opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(jar))
    url = f"{APP_MOMA}/falcon/supabase-volc/{APP_ID}/auth/v1/authorize?provider=cas"
    chain, token, terminal = [], None, None
    for _ in range(8):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with opener.open(req, timeout=20) as r:
                chain.append({"http": r.status, "host": urllib.parse.urlsplit(url).netloc})
                break
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location", "")
            chain.append({"http": e.code, "host": urllib.parse.urlsplit(url).netloc,
                          "location_path": urllib.parse.urlsplit(loc).path if loc else ""})
            if not loc:
                break
            if "#" in loc:
                frag = loc.split("#", 1)[1]
                token = next((v for k, v in urllib.parse.parse_qsl(frag)
                              if k == "access_token"), None)
                terminal = urllib.parse.urlsplit(loc).netloc
            if token:
                break
            url = urllib.parse.urljoin(url, loc)
        except Exception as exc:  # noqa: BLE001
            chain.append({"http": None, "host": urllib.parse.urlsplit(url).netloc,
                          "transport_error": type(exc).__name__})
            break
    return {"ok": token is not None, "hop_count": len(chain), "chain": chain,
            "terminal_redirect_host": terminal, "access_token": token}


def main() -> int:
    d = json.load(open(STORE_PATH))
    refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
    ke_jar = CookieJar()
    for name in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
                 "lianjia_ssid", "lianjia_uuid"):
        if refresh.get(name):
            seed(ke_jar, name, refresh[name], ".ke.com")

    apikey = anon_apikey()
    ledger: list[dict] = []

    def http(item: str, method: str, url: str, *, jar=None, token=None,
             body: bytes | None = None, extra: dict | None = None) -> dict:
        headers = {"User-Agent": UA, "Accept": "application/json"}
        if token:
            headers["apikey"] = apikey
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        if extra:
            headers.update(extra)
        opener = (urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(jar))
                  if jar is not None else urllib.request.build_opener(NoRedirect))
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with opener.open(req, timeout=25) as r:
                raw, status, hdrs = r.read(8192), r.status, r.headers
        except urllib.error.HTTPError as e:
            raw, status, hdrs = e.read(8192), e.code, e.headers
        except Exception as exc:  # noqa: BLE001
            rec = {"item": item, "method": method, "http": None,
                   "transport_error": type(exc).__name__}
            ledger.append(rec)
            return rec
        rec = {"item": item, "method": method,
               "url_path": urllib.parse.urlsplit(url).path, "http": status,
               "body_len": len(raw), "content_type": hdrs.get("content-type", "")[:40],
               "location_path": urllib.parse.urlsplit(hdrs.get("location", "")).path}
        try:
            jj = json.loads(raw.decode("utf-8"))
            if isinstance(jj, dict):
                rec["top_keys"] = sorted(jj.keys())[:10]
                for k in ("code", "errno", "status", "success", "msg", "message", "error", "detail"):
                    if k in jj and not isinstance(jj[k], (dict, list)):
                        rec[k] = jj[k] if not isinstance(jj[k], str) else jj[k][:100]
                if isinstance(jj.get("data"), list):
                    rec["data_list_len"] = len(jj["data"])
        except Exception:  # noqa: BLE001
            rec["json"] = False
        ledger.append(rec)
        return rec

    # ---------- 换 Supabase 用户 JWT ----------
    app = exchange_supabase_token(ke_jar)
    token = app.get("access_token")
    findings: dict = {
        "identity_plane": "single authorized employee session (viewpoint A)",
        "supabase_token_exchange": {k: v for k, v in app.items() if k != "access_token"},
    }
    supa = f"{APP_MOMA}/falcon/supabase-volc/{APP_ID}/rest/v1"

    # 取应用 A 的 14 RPC 名单（内存 OpenAPI）
    rpcs: list[str] = []
    if token:
        spec_req = urllib.request.Request(
            f"{supa}/", headers={"User-Agent": UA, "apikey": apikey,
                                  "Authorization": f"Bearer {token}",
                                  "Accept": "application/openapi+json"})
        try:
            with urllib.request.urlopen(spec_req, timeout=25) as r:
                spec = json.loads(r.read().decode("utf-8"))
            rpcs = sorted({p.split("/rpc/")[1] for p in spec.get("paths", {}) if "/rpc/" in p})
        except Exception as exc:  # noqa: BLE001
            findings["openapi_error"] = type(exc).__name__

    # ---------- T13 用户面 RPC ----------
    t13 = []
    if token:
        for fn in rpcs:
            rec = http(f"T13-user-rpc-{fn}", "POST", f"{supa}/rpc/{fn}",
                       token=token, body=b"{}")
            t13.append({"rpc": fn, "http": rec.get("http"), "code": rec.get("code"),
                        "message": (rec.get("message") or "")[:80],
                        "verdict": _rpc_verdict(rec)})
    findings["T13_user_rpc"] = t13

    # ---------- T15 用户面空 INSERT 写权 ----------
    t15 = []
    if token:
        for table in ("users", "usage_logs", "prompts", "policy_news", "admins"):
            rec = http(f"T15-user-{table}-empty-insert", "POST", f"{supa}/{table}",
                       token=token, body=b"{}", extra={"Prefer": "return=minimal"})
            t15.append({"table": table, "http": rec.get("http"), "code": rec.get("code"),
                        "message": (rec.get("message") or "")[:80],
                        "insert_verdict": _insert_verdict(rec)})
    findings["T15_user_empty_insert"] = t15

    # ---------- 先建立 Moma 业务会话（CAS 换 prd-assistant-token-prod） ----------
    moma = exchange_moma_session(ke_jar)
    findings["moma_session_exchange"] = moma
    # 正对照：会话有效时 /api/user/info 必须 errno=0，否则后续 RBAC 结论无效
    positive = http("M2-positive-userinfo", "GET", MOMA_BACKEND + "/api/user/info", jar=ke_jar)
    findings["moma_positive_control"] = {
        "http": positive.get("http"), "errno": positive.get("errno"),
        "code": positive.get("code"), "body_len": positive.get("body_len"),
        "session_valid": positive.get("errno") == 0 or positive.get("code") == 0,
    }

    # ---------- T18–T21 Moma 后端员工 RBAC（带有效业务会话，GET 抽查） ----------
    rbac_plan = [
        ("T18", "/api/admin/sudo"),
        ("T19", "/api/internal/platform-keys"),
        ("T19", "/api/internal/supabase"),
        ("T19", "/api/internal/security-storage"),
        ("T19", "/api/internal/auth"),
        ("T20", "/api/load-test/run"),
        ("T20", "/api/messages/_debug"),
        ("T20", "/api/chats/proxy"),
        ("T20", "/api/moma-data/hive"),
        ("T20", "/api/moma-data/cli"),
        ("T20", "/api/cache/redis"),
        ("T20", "/api/offline/tasks"),
        ("T21", "/api/platform-api/iam-credential"),
        ("T21", "/api/wechat/access-token"),
    ]
    session_valid = findings["moma_positive_control"]["session_valid"]
    rbac = []
    for task, path in rbac_plan:
        rec = http(f"{task}-rbac{path}", "GET", MOMA_BACKEND + path, jar=ke_jar)
        verdict = _rbac_verdict(rec) if session_valid else "inconclusive_session_invalid"
        rbac.append({"task": task, "path": path, "http": rec.get("http"),
                     "errno": rec.get("errno"), "code": rec.get("code"),
                     "content_type": rec.get("content_type"),
                     "location_path": rec.get("location_path"),
                     "body_len": rec.get("body_len"),
                     "rbac_verdict": verdict})
    findings["T18_T21_moma_rbac"] = rbac

    out = {
        "meta": {
            "evidence_file": "r5-session-deep-2026-11-24.json",
            "module": "round5-session-deep (T13/T15 user plane + T18-T21 Moma RBAC)",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": "beike-server (viewpoint A; single authorized employee session)",
            "redaction": ("status/errno/field-names/lengths/per-run salted hmac16 only; "
                          "tokens/cookies kept in memory, never persisted; empty-insert writes "
                          "create no row; no logout/SMS/OAST"),
            "request_total": len(ledger), "retry_policy": "single attempt per item",
        },
        "findings": findings, "request_ledger": ledger,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"evidence": OUT, "requests": len(ledger),
                      "token_exchange_ok": app.get("ok")}, ensure_ascii=False))
    return 0


def _rpc_verdict(rec: dict) -> str:
    code = rec.get("code") or ""
    http = rec.get("http")
    if code == "57014":
        return "user_reachable_timeout"
    if code in ("PGRST202", "42501") or http in (401, 403, 404):
        return "blocked_or_absent"
    if http in (200, 201, 204):
        return "user_reachable"
    if code in ("PGRST100", "22P02", "23502", "42883", "42601"):
        return "user_reachable_param_error"
    return f"unclassified_http_{http}"


def _insert_verdict(rec: dict) -> str:
    code = rec.get("code") or ""
    if code == "42501" or rec.get("http") in (401, 403):
        return "rls_denied_no_insert_privilege"
    if rec.get("http") == 201:
        return "insert_accepted_review_required"
    if code in ("23502", "23505", "23514", "23503", "42703", "22P02"):
        return "insert_privilege_present_constraint_blocks"
    return f"unclassified_{code or rec.get('http')}"


def _rbac_verdict(rec: dict) -> str:
    http = rec.get("http")
    errno = rec.get("errno")
    if http in (401, 403) or errno in (401, 403):
        return "rbac_or_auth_blocked"
    if http in (301, 302):
        return "redirect_likely_login_gate"
    if http == 404:
        return "not_found_inconclusive"
    if http == 405:
        return "method_not_allowed_route_exists"
    if http in (422, 400):
        return "reached_business_logic_no_rbac_block"
    if http == 200:
        return "accessible_no_rbac_block_review"
    return f"unclassified_http_{http}"


if __name__ == "__main__":
    raise SystemExit(main())
