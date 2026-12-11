"""五期 T22/T23 破坏性登出吊销探针 v2（视点 A，beike-server；会作废当前会话，跑完需重新扫码）。

v2 修正：
  - 页面/CAS 端点用浏览器 Accept（v1 用 application/json 导致 CAS /logout 返 406、登出未执行）；
  - 全量捕获 Location/响应头与非 JSON 体片段，302 重定向以 Location 是否指向 CAS 登录判定；
  - 每个子系统令牌登出前正对照 + 登出后全新 jar 重放，前后对照出吊销结论。
判定：
  - API（errno/code）：errno=0/200 = 仍有效；401/403 = 已吊销；
  - 页面（cookie 域）：302 Location 指向 login.ke.com / shiro-cas = 被踢去登录（吊销）；
    登出前同样 302 则该端点不适合做正对照，以 Location 主机前后差异为准并显式标 inconclusive。
令牌/Cookie 值只留内存，证据仅状态码/errno/重定向主机/头名/体长度。纯 stdlib，自包含。

【r8 台账事故记录】2026-11-24 首次运行（v1，15 请求，含有效 T22 配对）写入固定文件名后，
被第二次运行（v2，8 请求，当时 TGC 已失效）同路径覆盖且无备份，v1 无法恢复，T22 因此改判
阻塞（见主报告 §3.9 与归档 JSON 的 meta.data_quality_note）。本版已改 unique_out() 防覆盖
命名（-rerunN 序号），后续任何重跑都不会覆盖既有台账。重新扫码后应先确认 session_established
两字段为 true，再采信 T22/T23 配对结论。
"""
from __future__ import annotations

import base64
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
OUT_DIR = os.path.expanduser("~/beike-round5")
OUT_BASE = "r5-logout-revoke-2026-11-24"


def unique_out() -> str:
    """防覆盖：同路径已存在则追加 -rerunN 序号（r8 台账覆盖事故后的强制整改）。"""
    candidate = os.path.join(OUT_DIR, OUT_BASE + ".json")
    serial = 2
    while os.path.exists(candidate):
        candidate = os.path.join(OUT_DIR, f"{OUT_BASE}-rerun{serial}.json")
        serial += 1
    return candidate

APP_MOMA = "https://app-moma.ke.com"
MOMA_BACKEND = "https://prd-assistant-backend.ke.com"
WANDOU = "https://wandou.ke.com"
APP_ID = "60758c5d-5f65-47aa-8238-645d8caaffb1"
LOGIN = "https://login.ke.com"
HOUSE = "https://house.link.lianjia.com"
TRUST = "https://trusteeship.link.lianjia.com"
LEASE_PZ = "https://lease-pz.link.lianjia.com"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/138.0.0.0 Safari/537.36"
ACCEPT_HTML = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
ACCEPT_JSON = "application/json, text/plain, */*"
JWT_RE = re.compile(r'Ha="(eyJ[A-Za-z0-9_.-]+)"')
JWT_FB = re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
ALLOWED = {"login.ke.com", "prd-assistant-backend.ke.com", "moma.ke.com",
           "app-prd.ke.com", "app-moma.ke.com"}
_SALT = secrets.token_bytes(16)
LOGIN_MARKERS = ("login.ke.com", "shiro-cas", "/login", "cas/login", "passport")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: ANN002, ANN003
        return None


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def anon_apikey():
    txt = open(BUNDLE, encoding="utf-8", errors="replace").read()
    m = JWT_RE.search(txt)
    return m.group(1) if m else sorted(set(JWT_FB.findall(txt)))[0]


def exchange_supabase(jar):
    opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(jar))
    url = f"{APP_MOMA}/falcon/supabase-volc/{APP_ID}/auth/v1/authorize?provider=cas"
    token = None
    for _ in range(8):
        try:
            with opener.open(urllib.request.Request(
                    url, headers={"User-Agent": UA, "Accept": ACCEPT_HTML}), timeout=20) as r:
                break
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location", "")
            if "#" in loc:
                token = next((v for k, v in urllib.parse.parse_qsl(loc.split("#", 1)[1])
                              if k == "access_token"), None)
            if token or not loc:
                break
            url = urllib.parse.urljoin(url, loc)
        except Exception:  # noqa: BLE001
            break
    return token


def exchange_moma(jar):
    opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(jar))
    url = LOGIN + "/login?service=" + urllib.parse.quote(MOMA_BACKEND + "/login", safe="")
    for _ in range(6):
        if urllib.parse.urlsplit(url).netloc not in ALLOWED:
            return False
        try:
            with opener.open(urllib.request.Request(
                    url, headers={"User-Agent": UA, "Accept": ACCEPT_HTML}), timeout=20) as r:
                break
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location", "")
            if not loc:
                break
            url = urllib.parse.urljoin(url, loc)
        except Exception:  # noqa: BLE001
            break
    return any(c.name == "prd-assistant-token-prod" and c.value for c in jar)


def call(method, url, *, jar=None, bearer=None, apikey=None, body=None, kind="api"):
    accept = ACCEPT_JSON if kind == "api" else ACCEPT_HTML
    headers = {"User-Agent": UA, "Accept": accept}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
        if apikey:
            headers["apikey"] = apikey
    if body is not None:
        headers["Content-Type"] = "application/json"
    opener = (urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(jar))
              if jar is not None else urllib.request.build_opener(NoRedirect))
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(req, timeout=25) as r:
            raw, status, hdrs = r.read(4096), r.status, r.headers
    except urllib.error.HTTPError as e:
        raw, status, hdrs = e.read(4096), e.code, e.headers
    except Exception as exc:  # noqa: BLE001
        return {"http": None, "transport_error": type(exc).__name__}
    # 直接用大小写不敏感的 HTTPMessage；切勿 dict(hdrs)（重复 Set-Cookie 会退化为大小写敏感）
    loc = hdrs.get("location", "") or ""
    rec = {
        "http": status, "body_len": len(raw),
        "content_type": (hdrs.get("content-type", "") or "")[:40],
        "location_host": urllib.parse.urlsplit(loc).netloc,
        "location_path": urllib.parse.urlsplit(loc).path[:80],
        "set_cookie_names": sorted({sc.split("=", 1)[0].strip()
                                    for sc in (hdrs.get_all("set-cookie", []) or [])})[:10],
    }
    try:
        jj = json.loads(raw.decode("utf-8"))
        if isinstance(jj, dict):
            for k in ("errno", "code", "msg", "error", "error_description"):
                if k in jj and isinstance(jj[k], (int, str)):
                    rec[k] = jj[k] if not isinstance(jj[k], str) else jj[k][:80]
    except Exception:  # noqa: BLE001
        rec["json"] = False
    rec["verdict"] = classify(rec, kind)
    return rec


def classify(rec, kind):
    if rec.get("transport_error"):
        return "inconclusive_transport"
    http = rec.get("http")
    loc = (rec.get("location_host", "") + rec.get("location_path", "")).lower()
    if kind == "page":
        if http in (301, 302, 303, 307) and any(m in loc for m in LOGIN_MARKERS):
            return "redirected_to_login_revoked"
        if http == 200:
            return "http200_not_redirected"
        return f"inconclusive_http_{http}"
    # api
    if http in (401, 403):
        return "revoked_or_blocked"
    if rec.get("errno") == 0 or rec.get("code") == 0 or http in (200, 201, 204):
        return "still_valid_not_revoked"
    return f"inconclusive_http_{http}"


def main():
    d = json.load(open(STORE_PATH))
    material = json.loads(base64.b64decode(d["credential_material_b64"]))
    refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
    apikey = anon_apikey()
    ledger, findings = [], {"tokens_present": sorted(set(material) | set(refresh))}

    ke_jar = CookieJar()
    for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid", "lianjia_ssid", "lianjia_uuid"):
        if refresh.get(n):
            seed(ke_jar, n, refresh[n], ".ke.com")
    supabase_jwt = exchange_supabase(ke_jar)
    moma_ok = exchange_moma(ke_jar)
    old_moma = next((c.value for c in ke_jar if c.name == "prd-assistant-token-prod"), None)
    findings["session_established"] = {"supabase_jwt": bool(supabase_jwt), "moma": moma_ok}

    link_jar = CookieJar()
    for n in ("saas_token", "lianjia_trusteeship_token", "lianjia_trusteeship_token_secure",
              "puzu_lease_token", "csrfSecret", "UCID", "UCID_secure"):
        if material.get(n):
            seed(link_jar, n, material[n], ".link.lianjia.com")
    puzu = material.get("puzu_lease_token")

    def add(item, rec):
        rec["item"] = item
        ledger.append(rec)
        return rec

    # ---------- 阶段 0：登出前正对照 ----------
    pre = {}
    if old_moma:
        j = CookieJar(); seed(j, "prd-assistant-token-prod", old_moma, ".ke.com")
        pre["moma"] = add("PRE-moma-userinfo",
                          call("GET", MOMA_BACKEND + "/api/user/info", jar=j, kind="api"))
    if supabase_jwt:
        pre["supabase"] = add("PRE-supabase-user", call(
            "GET", f"{APP_MOMA}/falcon/supabase-volc/{APP_ID}/auth/v1/user",
            bearer=supabase_jwt, apikey=apikey, kind="api"))
    pre["saas"] = add("PRE-saas-shiro", call("GET", HOUSE + "/shiro-cas", jar=link_jar, kind="page"))
    pre["trusteeship"] = add("PRE-trusteeship", call("GET", TRUST + "/house/detail/", jar=link_jar, kind="page"))
    if puzu:
        pre["puzu"] = add("PRE-wandou-me", call("GET", WANDOU + "/api/v1/users/me", bearer=puzu, kind="api"))
    findings["pre_logout_positive"] = pre

    # ---------- T22：Moma 自有登出（API，JSON Accept） ----------
    t22 = {}
    if old_moma:
        t22["logout_call"] = add("T22-post-user-logout",
                                 call("POST", MOMA_BACKEND + "/api/user/logout",
                                      jar=ke_jar, body=b"{}", kind="api"))
        rj = CookieJar(); seed(rj, "prd-assistant-token-prod", old_moma, ".ke.com")
        t22["old_moma_replay"] = add("T22-moma-old-token-replay",
                                     call("GET", MOMA_BACKEND + "/api/user/info", jar=rj, kind="api"))
        if supabase_jwt:
            t22["supabase_after_moma_logout"] = add(
                "T22-supabase-after",
                call("GET", f"{APP_MOMA}/falcon/supabase-volc/{APP_ID}/auth/v1/user",
                     bearer=supabase_jwt, apikey=apikey, kind="api"))
    findings["T22_moma_logout"] = t22

    # ---------- T23：CAS 全局登出（浏览器 Accept，避免 406） ----------
    cas = add("T23-cas-logout", call("GET", LOGIN + "/logout", jar=ke_jar, kind="page"))
    findings["T23_cas_logout_call"] = cas
    post = {}
    tgc_jar = CookieJar()
    for n in ("TGC", "TGC_Secure", "security_ticket"):
        if refresh.get(n):
            seed(tgc_jar, n, refresh[n], ".ke.com")
    post["tgc_exchange"] = add(
        "T23-tgc-replay",
        call("GET", LOGIN + "/login?service=" + urllib.parse.quote(
            LEASE_PZ + "/login?gotoURL=%252F", safe=""), jar=tgc_jar, kind="page"))
    if old_moma:
        rj = CookieJar(); seed(rj, "prd-assistant-token-prod", old_moma, ".ke.com")
        post["moma"] = add("T23-moma-old-token",
                           call("GET", MOMA_BACKEND + "/api/user/info", jar=rj, kind="api"))
    if supabase_jwt:
        post["supabase"] = add(
            "T23-supabase-old-jwt",
            call("GET", f"{APP_MOMA}/falcon/supabase-volc/{APP_ID}/auth/v1/user",
                 bearer=supabase_jwt, apikey=apikey, kind="api"))
    rl = CookieJar()
    if material.get("saas_token"):
        seed(rl, "saas_token", material["saas_token"], ".link.lianjia.com")
    post["saas"] = add("T23-saas-old-token", call("GET", HOUSE + "/shiro-cas", jar=rl, kind="page"))
    rt = CookieJar()
    for n in ("lianjia_trusteeship_token", "lianjia_trusteeship_token_secure"):
        if material.get(n):
            seed(rt, n, material[n], ".link.lianjia.com")
    post["trusteeship"] = add("T23-trusteeship-old-token",
                              call("GET", TRUST + "/house/detail/", jar=rt, kind="page"))
    if puzu:
        post["puzu"] = add("T23-wandou-old-token",
                           call("GET", WANDOU + "/api/v1/users/me", bearer=puzu, kind="api"))
    findings["T23_post_logout_replay"] = post

    out_doc = {
        "meta": {
            "evidence_file": "r5-logout-revoke-2026-11-24.json",
            "module": "round5 T22/T23 logout server-side revocation v2 (destructive)",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": "beike-server (viewpoint A; single authorized employee session)",
            "redaction": ("status/errno/redirect-host/header-names/length only; token & cookie values "
                          "never persisted; browser Accept for CAS/page endpoints; re-scan required"),
            "request_total": len(ledger),
        },
        "findings": findings, "request_ledger": ledger,
    }
    out_path = unique_out()
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    open(out_path, "w", encoding="utf-8").write(json.dumps(out_doc, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"evidence": out_path, "requests": len(ledger),
                      "cas_logout_http": cas.get("http"),
                      "cas_logout_verdict": cas.get("verdict"),
                      "T22_moma": t22.get("old_moma_replay", {}).get("verdict"),
                      "T23": {k: v.get("verdict") for k, v in post.items()}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
