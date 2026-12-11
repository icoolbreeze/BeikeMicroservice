"""二期浏览器跨站 harness（在 beike-server 运行；Playwright + 隔离上下文）。

安装：pip install playwright && playwright install chromium
输入（值不落盘）：
    export CREDENTIAL_STORE=/var/lib/crm-connector/credential_store.bin
    # 仍接受旧名 ROUND2_CREDENTIAL_STORE
覆盖项（默认只跑 CSRF 对照与 postMessage 负对照；不做消息写入）：
    ROUND2_XSS_WRITE=1  且提供 ROUND2_TEST_MESSAGE_JSON 时才验证存储型 XSS 投递链

Cookie 不改写 SameSite/Secure：未声明 SameSite 时按浏览器默认 Lax 种入。
跨站页通过拦截 https://evil.example/ 取得真实 Origin，不用 about:blank。
证据文件已存在时加 -rerunN，不覆盖。只记录状态码、布尔标记、响应头属性、字段名。
"""
from __future__ import annotations

import base64
import json
import os
import urllib.parse
from http.cookiejar import Cookie, CookieJar
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_DIR = (ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round2")
EVIL_ORIGIN = "https://evil.example"
CSRF_TARGET = ("https://lease-pz.link.lianjia.com"
               "/api/puzuHouse/puzu/house/auth/switchList")


def seed(jar: CookieJar, name: str, value: str, domain: str) -> None:
    # secure=False：凭证库没有原 Set-Cookie，不能假定带了 Secure。
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, False, None,
                          False, None, None, {}, False))


def evidence_path() -> Path:
    tag = "xss" if os.getenv("ROUND2_XSS_WRITE") == "1" else "csrf"
    base = f"round2-browser-harness-2026-11-23-{tag}"
    candidate = EVIDENCE_DIR / f"{base}.json"
    serial = 2
    while candidate.exists():
        candidate = EVIDENCE_DIR / f"{base}-rerun{serial}.json"
        serial += 1
    return candidate


def load_jar() -> tuple[CookieJar, str]:
    store = (os.getenv("CREDENTIAL_STORE")
             or os.getenv("ROUND2_CREDENTIAL_STORE")
             or "/var/lib/crm-connector/credential_store.bin")
    d = json.load(open(store))
    material = json.loads(base64.b64decode(d["credential_material_b64"]))
    jar = CookieJar()
    for n, v in material.items():
        seed(jar, n, v, ".link.lianjia.com")
    return jar, str(d["employee_principal"])


def jar_to_playwright(jar: CookieJar):
    out = []
    for c in jar:
        # 凭证库没有 SameSite/Secure 原属性。未声明 SameSite 的 Cookie，浏览器默认 Lax；
        # 不要改写成 SameSite=None + Secure，否则跨站 POST 会带上真实浏览器不会带的 Cookie。
        same_site = "Lax"
        raw_same = c.get_nonstandard_attr("SameSite") if hasattr(c, "get_nonstandard_attr") else None
        if isinstance(raw_same, str) and raw_same.capitalize() in {"Lax", "Strict", "None"}:
            same_site = raw_same.capitalize()
        out.append({"name": c.name, "value": c.value,
                    "domain": c.domain, "path": c.path or "/",
                    "httpOnly": bool(c.has_nonstandard_attr("HttpOnly")),
                    "secure": bool(c.secure),
                    "sameSite": same_site})
    return out


def main() -> int:
    jar, principal = load_jar()
    evidence: dict[str, object] = {
        "meta": {"date": "2026-11-23", "viewpoint": "beike-server isolated browser",
                 "principal_len": len(principal), "redaction": "status/booleans/header attrs only"},
        "csrf": {}, "postmessage": {}, "xss_write": "skipped",
        # postmessage 结论只来自运行时信号（console/title/url）+ 静态依据，无写死布尔值
    }
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(ignore_https_errors=False)
        ctx.add_cookies(jar_to_playwright(jar))

        # ---------- KE-09 跨站 CSRF：evil 页 fetch 带 Cookie（无自定义头） ----------
        # 两个页面必须使用各自独立的响应列表。早期版本共享同一个 list 并在跨站
        # 取证后 clear()，导致 cross_site_no_custom_header.observed 被同站 page2
        # 的响应整体覆盖（KE-09 取证污染根因，2026-11-23 修复）。
        def make_recorder(phase: str):
            bucket: list[dict[str, object]] = []

            def on_resp(resp):
                if "switchList" not in resp.url:
                    return
                try:
                    parsed = urllib.parse.urlsplit(resp.frame.url)
                    frame_origin = urllib.parse.urlunsplit(
                        (parsed.scheme, parsed.netloc, "", "", ""))
                except Exception:  # noqa: BLE001
                    frame_origin = ""
                bucket.append({
                    "phase": phase,
                    "status": resp.status,
                    # method + 发起方信息：区分 CORS 预检（OPTIONS）与实际 POST
                    "method": resp.request.method,
                    "resource_type": resp.request.resource_type,
                    "frame_origin": frame_origin,
                    "content_type": resp.headers.get("content-type", "")[:60],
                    "acao": resp.headers.get("access-control-allow-origin", ""),
                    "acac": resp.headers.get("access-control-allow-credentials", ""),
                    "vary": resp.headers.get("vary", ""),
                })

            return bucket, on_resp

        cross_responses, on_cross_resp = make_recorder("cross_site")
        page = ctx.new_page()
        page.on("response", on_cross_resp)
        evil_html = f"""<!doctype html><html><body>
        <script>
        fetch({json.dumps(CSRF_TARGET)}, {{
          method:'POST', credentials:'include',
          headers:{{'Content-Type':'application/json'}}, body:'{{}}'
        }}).then(r=>{{window.__round2CsrfResult={{status:r.status, ok:r.ok, error:null}};
                       document.title='cs:'+r.status;}})
          .catch(e=>{{window.__round2CsrfResult={{status:null, ok:false, error:String(e)}};
                       document.title='cs:err';}});
        </script></body></html>"""
        # set_content 的文档在 about:blank，Origin 是 null。拦截真实跨站源再打开。
        ctx.route(EVIL_ORIGIN + "/**",
                  lambda route: route.fulfill(status=200, content_type="text/html", body=evil_html))
        page.goto(EVIL_ORIGIN + "/", wait_until="domcontentloaded", timeout=15000)
        page.wait_for_timeout(4000)
        evidence["csrf"]["cross_site_no_custom_header"] = {
            "title": page.title(),
            "document_origin": page.evaluate("() => location.origin"),
            "fetch_result": page.evaluate("() => window.__round2CsrfResult ?? null"),
            "observed": list(cross_responses),
            "cookie_samesite_applied": "Lax",
            "cookies_sent_note": "Absent SameSite is Lax. Cross-site POST should not include these cookies.",
        }

        # ---------- 同站正对照（独立列表；结论取 evaluate 结构化返回） ----------
        same_responses, on_same_resp = make_recorder("same_site")
        page2 = ctx.new_page()
        page2.on("response", on_same_resp)
        page2.goto("https://lease-pz.link.lianjia.com/", wait_until="domcontentloaded", timeout=30000)
        # SPA 路由会把 document.title 覆盖回业务标题（如“房源列表 - 普租”），
        # 不能再只靠 title 判定；直接由 evaluate 返回 {status, ok, error}。
        fetch_result = page2.evaluate("""async (u) => {
          try {
            const r = await fetch(u, {method:'POST', credentials:'include',
              headers:{'Content-Type':'application/json','X-Requested-With':'XMLHttpRequest'},
              body:'{}'});
            document.title = 'ss:' + r.status;
            return {status: r.status, ok: r.ok, error: null};
          } catch (e) {
            return {status: null, ok: false, error: String(e)};
          }
        }""", CSRF_TARGET)
        page2.wait_for_timeout(3000)
        evidence["csrf"]["same_site_with_header"] = {
            "title": page2.title(),
            "document_origin": page2.evaluate("() => location.origin"),
            "fetch_result": fetch_result,
            "observed": list(same_responses),
        }

        # ---------- postMessage origin 负对照（主站弹窗监听 uo） ----------
        # 注意：浏览器侧没有消息消费钩子，不能写死 handled。运行时信号只看
        # console_markers、title、url 是否变化，静态依据单独落 static_basis。
        page3 = ctx.new_page()
        page3.goto("https://moma.ke.com/", wait_until="domcontentloaded", timeout=30000)
        # 未登录会 302 到 login.ke.com；等导航与 SPA 路由沉降后再快照，
        # 否则 title/url 的变化是重定向沉降而非 postMessage 效果（计时混杂）。
        try:
            page3.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        page3.wait_for_timeout(2500)
        pm_log = []
        page3.on("console", lambda m: pm_log.append(m.text[:120]))
        title_before, url_before = page3.title(), page3.url
        page3.evaluate("""() => window.postMessage({type:'__round2_probe__', version: 1}, '*')""")
        page3.wait_for_timeout(1500)
        title_after, url_after = page3.title(), page3.url
        doc_origin = page3.evaluate("() => location.origin")
        # 显式目标页校验：harness 只种入 .link.lianjia.com Cookie，未注入
        # moma.ke.com 会话时访问 https://moma.ke.com/ 会 302 沉降到 CAS 登录页，
        # 此时 postMessage 实际打在 login.ke.com 而非 Moma 主站 uo() 监听器，
        # 必须显式标记阻塞，禁止把登录页上的无反应当作负对照结案。
        target_origin_matched = doc_origin == "https://moma.ke.com"
        pm_entry: dict[str, object] = {
            "target_origin_matched": target_origin_matched,
            "runtime_signals": {
                "console_markers": pm_log[:5],
                "title_unchanged": title_before == title_after,
                "url_unchanged": url_before == url_after,
            },
            "document_origin": doc_origin,
            "static_basis": "uo() requires c.origin===formBaseUrl/petBaseUrl origin AND contentWindow match",
        }
        if not target_origin_matched:
            pm_entry["status"] = "blocked: redirected away from https://moma.ke.com"
            pm_entry["block_reason"] = (
                "moma.ke.com session cookie not seeded; page settled on CAS login "
                f"({doc_origin}); uo() listener never reached, runtime signals not consumable"
            )
        evidence["postmessage"]["synthetic_unknown_type"] = pm_entry

        # ---------- 可选：存储型 XSS 投递验证（显式开关） ----------
        if os.getenv("ROUND2_XSS_WRITE") == "1" and os.getenv("ROUND2_TEST_MESSAGE_JSON"):
            payload = json.loads(os.environ["ROUND2_TEST_MESSAGE_JSON"])
            evidence["xss_write"] = {"enabled": True, "payload_keys": sorted(payload.keys())}
            # 由操作者在可销毁测试租户内执行写入后，再打开消息中心验证 DOM 水槽，
            # 本脚本仅预留入口，不内置任何真实写请求。
        browser.close()

    out = evidence_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(out)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
