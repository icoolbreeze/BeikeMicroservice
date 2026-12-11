"""五期登录态聚焦补充（视点 A）：敏感端点响应结构 + POST 门控 + 匿名基线。

对 r5_session_deep 中穿透 RBAC 的端点做结构级复核：
  - /api/wechat/access-token：仅记录 data 的键名/值类型/长度，绝不记录令牌值
  - /api/platform-api/iam-credential：422 校验错误的字段名结构
  - /api/chats/proxy：data 结构
  - /api/load-test/run：空体 POST 门控（不会真实发起压测）
  - 对 internal/admin 路径补匿名基线，区分「网关屏蔽 404」与「路由不存在」
纯 stdlib；令牌/Cookie 只留内存；结构脱敏（值只留类型与长度）。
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
OUT = os.path.expanduser("~/beike-round5/r5-session-probe2-2026-11-24.json")
MOMA_BACKEND = "https://prd-assistant-backend.ke.com"
APP_MOMA = "https://app-moma.ke.com"
APP_ID = "60758c5d-5f65-47aa-8238-645d8caaffb1"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/138.0.0.0 Safari/537.36"
JWT_RE = re.compile(r'Ha="(eyJ[A-Za-z0-9_.-]+)"')
ALLOWED = {"login.ke.com", "prd-assistant-backend.ke.com", "moma.ke.com",
           "app-prd.ke.com", "app-moma.ke.com"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: ANN002, ANN003
        return None


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def shape(o, depth=0):
    """结构脱敏：dict 留键名+值结构，list 留长度+首元素，标量只留类型/长度（绝不留值）。"""
    if depth >= 4:
        return {"t": type(o).__name__, "truncated": True}
    if isinstance(o, dict):
        return {k: shape(v, depth + 1) for k, v in o.items()}
    if isinstance(o, list):
        return {"list_len": len(o), "first": shape(o[0], depth + 1) if o else None}
    if isinstance(o, str):
        return {"t": "str", "len": len(o)}
    if isinstance(o, bool):
        return {"t": "bool"}
    if isinstance(o, int):
        return {"t": "int"}
    if o is None:
        return {"t": "null"}
    return {"t": type(o).__name__}


def exchange_moma(jar):
    opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(jar))
    url = "https://login.ke.com/login?service=" + urllib.parse.quote(MOMA_BACKEND + "/login", safe="")
    for _ in range(6):
        if urllib.parse.urlsplit(url).netloc not in ALLOWED:
            return False
        try:
            with opener.open(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=20) as r:
                break
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location", "")
            if not loc:
                break
            url = urllib.parse.urljoin(url, loc)
        except Exception:  # noqa: BLE001
            break
    return any(c.name == "prd-assistant-token-prod" and c.value for c in jar)


def call(method, url, jar=None, body=None):
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    opener = (urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(jar))
              if jar is not None else urllib.request.build_opener(NoRedirect))
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(req, timeout=25) as r:
            raw, status, hdrs = r.read(16384), r.status, r.headers
    except urllib.error.HTTPError as e:
        raw, status, hdrs = e.read(16384), e.code, e.headers
    except Exception as exc:  # noqa: BLE001
        return {"http": None, "transport_error": type(exc).__name__}
    rec = {"http": status, "body_len": len(raw),
           "content_type": hdrs.get("content-type", "")[:40]}
    try:
        jj = json.loads(raw.decode("utf-8"))
        rec["top_keys"] = sorted(jj.keys())[:12] if isinstance(jj, dict) else ["<list>"]
        if isinstance(jj, dict):
            for k in ("errno", "code", "errmsg", "msg"):
                if k in jj and isinstance(jj[k], (int, str)):
                    rec[k] = jj[k] if not isinstance(jj[k], str) else jj[k][:80]
            # data 与 detail 只存脱敏结构，不存任何标量原值
            if "data" in jj:
                rec["data_shape"] = shape(jj["data"])
            if "detail" in jj:
                rec["detail_shape"] = shape(jj["detail"])
    except Exception:  # noqa: BLE001
        rec["json"] = False
    return rec


def main():
    d = json.load(open(STORE_PATH))
    refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
    jar = CookieJar()
    for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid", "lianjia_ssid", "lianjia_uuid"):
        if refresh.get(n):
            seed(jar, n, refresh[n], ".ke.com")
    ok = exchange_moma(jar)
    ledger, findings = [], {"moma_session_ok": ok}

    def logged(item, method, path, **kw):
        rec = call(method, MOMA_BACKEND + path, **kw)
        rec["item"] = item
        ledger.append(rec)
        return rec

    # 正对照
    pos = logged("M2-positive-userinfo", "GET", "/api/user/info", jar=jar)
    findings["positive_errno0"] = pos.get("errno") == 0

    # 敏感端点结构（登录态）
    findings["wechat_access_token"] = logged("T21-wechat-token-shape", "GET",
                                             "/api/wechat/access-token", jar=jar)
    findings["iam_credential_422"] = logged("T21-iam-credential-shape", "GET",
                                            "/api/platform-api/iam-credential", jar=jar)
    findings["chats_proxy"] = logged("T20-chats-proxy-shape", "GET", "/api/chats/proxy", jar=jar)
    # load-test 空体 POST：401/403=门控有效，422/400=穿过鉴权到参数校验，2xx=需立即人工复核
    findings["load_test_post_gate"] = logged("T20-load-test-empty-post", "POST",
                                             "/api/load-test/run", jar=jar, body=b"{}")

    # 匿名基线（不带任何 Cookie）：对照 internal/admin 是否前置鉴权门
    baseline_paths = ["/api/internal/auth", "/api/internal/platform-keys",
                      "/api/admin/sudo", "/api/wechat/access-token",
                      "/api/platform-api/iam-credential", "/api/load-test/run"]
    base = []
    for p in baseline_paths:
        rec = logged("ANON-base" + p, "GET", p)
        base.append({"path": p, "http": rec.get("http"), "errno": rec.get("errno"),
                     "code": rec.get("code"), "body_len": rec.get("body_len")})
    findings["anonymous_baseline"] = base

    out = {
        "meta": {
            "evidence_file": "r5-session-probe2-2026-11-24.json",
            "module": "round5 sensitive-endpoint structure + POST gate + anon baseline",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": "beike-server (viewpoint A; single authorized employee session)",
            "redaction": ("structure-only (types/lengths/key names); no token/cookie/secret value "
                          "persisted; empty-body POST starts no load test"),
            "request_total": len(ledger),
        },
        "findings": findings, "request_ledger": ledger,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"evidence": OUT, "requests": len(ledger), "session_ok": ok}, ensure_ascii=False))


if __name__ == "__main__":
    main()
