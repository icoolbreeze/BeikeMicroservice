"""五期 T23 登出后只读状态补采（不再次登出，不修改任何服务端状态）。

目的：修正 r5_logout_revoke 中页面端点 Location 捕获为空的取证缺口，
记录 CAS 登出后各 cookie 子系统的当前重定向/响应形态（全量 Location 与关键头）。
诚实标注：本批为「登出后单次快照」，无同端点登出前有效正对照的项标 inconclusive。
纯 stdlib；只记状态/重定向目标/头名/体长度，不记令牌值。
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.cookiejar import Cookie, CookieJar

import r5_logout_revoke as m

OUT_DIR = os.path.expanduser("~/beike-round5")
OUT_BASE = "r5-logout-confirm-2026-11-24"


def unique_out() -> str:
    """防覆盖：同路径已存在则追加 -rerunN 序号。"""
    candidate = os.path.join(OUT_DIR, OUT_BASE + ".json")
    serial = 2
    while os.path.exists(candidate):
        candidate = os.path.join(OUT_DIR, f"{OUT_BASE}-rerun{serial}.json")
        serial += 1
    return candidate


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def raw(url, jar, label):
    req = urllib.request.Request(url, headers={"User-Agent": m.UA, "Accept": m.ACCEPT_HTML})
    op = urllib.request.build_opener(m.NoRedirect, urllib.request.HTTPCookieProcessor(jar))
    try:
        with op.open(req, timeout=25) as r:
            status, hdrs, body = r.status, r.headers, r.read(2048)
    except urllib.error.HTTPError as e:
        status, hdrs, body = e.code, e.headers, e.read(2048)
    # 直接用大小写不敏感的 HTTPMessage；切勿 dict(hdrs)（重复 Set-Cookie 会退化为大小写敏感）
    loc = hdrs.get("location", "") or ""
    set_cookies = hdrs.get_all("set-cookie", []) or []
    return {
        "label": label, "url_path": urllib.parse.urlsplit(url).path,
        "http": status, "body_len": len(body),
        "location_host": urllib.parse.urlsplit(loc).netloc,
        "location_path": urllib.parse.urlsplit(loc).path[:100],
        "location_full_redacted": (urllib.parse.urlsplit(loc).netloc +
                                   urllib.parse.urlsplit(loc).path)[:140],
        "set_cookie_names": sorted({h.split("=", 1)[0].strip() for h in set_cookies})[:10],
        "content_type": (hdrs.get("content-type", "") or "")[:40],
        "is_cas_login_redirect": "login.ke.com" in loc or "shiro-cas" in loc,
    }


def main():
    d = json.load(open(m.STORE_PATH))
    material = json.loads(base64.b64decode(d["credential_material_b64"]))
    refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
    ledger = []

    # TGC 现状（CAS 换票是否还发 ST）
    tgc = CookieJar()
    for n in ("TGC", "TGC_Secure", "security_ticket"):
        if refresh.get(n):
            seed(tgc, n, refresh[n], ".ke.com")
    tgc_url = (m.LOGIN + "/login?service=" +
               urllib.parse.quote(m.LEASE_PZ + "/login?gotoURL=%252F", safe=""))
    ledger.append(raw(tgc_url, tgc, "T23-confirm-tgc-exchange"))

    # saas_token：根路径（未认证会 302 跳 CAS 登录）
    saas = CookieJar()
    if material.get("saas_token"):
        seed(saas, "saas_token", material["saas_token"], ".link.lianjia.com")
    ledger.append(raw(m.HOUSE + "/", saas, "T23-confirm-saas-root"))
    ledger.append(raw(m.HOUSE + "/shiro-cas", saas, "T23-confirm-saas-shiro"))

    # trusteeship：判断页面是否鉴权门（对比带/不带 cookie）
    trust = CookieJar()
    for n in ("lianjia_trusteeship_token", "lianjia_trusteeship_token_secure"):
        if material.get(n):
            seed(trust, n, material[n], ".link.lianjia.com")
    ledger.append(raw(m.TRUST + "/house/detail/", trust, "T23-confirm-trust-with-cookie"))
    ledger.append(raw(m.TRUST + "/house/detail/", CookieJar(), "T23-confirm-trust-anonymous"))

    out = {
        "meta": {
            "evidence_file": "r5-logout-confirm-2026-11-24.json",
            "module": "round5 T23 post-logout read-only state confirmation (no further logout)",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": "beike-server (viewpoint A)",
            "redaction": "status/redirect-target/header-names/length only; no token value; read-only",
            "limitation": "post-logout single snapshot; endpoints without a valid pre-logout same-path positive control are inconclusive",
        },
        "request_ledger": ledger,
    }
    out_path = unique_out()
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"evidence": out_path, "records": len(ledger)}, ensure_ascii=False))
    for r in ledger:
        print(r["label"], r["http"], "->", r["location_host"] + r["location_path"],
              "| cas_redirect=", r["is_cas_login_redirect"])


if __name__ == "__main__":
    main()
