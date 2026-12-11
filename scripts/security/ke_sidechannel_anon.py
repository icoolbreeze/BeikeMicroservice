"""ke.com 旁路攻击面匿名探测（服务器端，只读，脱敏输出）。

覆盖：泄漏测试域名、企业微信自动登录链、Authing redirect_uri 校验、
Moma 侧门端点、豌豆侧门、CDN 版本/目录、CORS、HTTP 方法、风控 SDK 静态分析。
"""
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def redact(u):
    try:
        p = urllib.parse.urlsplit(u)
        q = sorted(urllib.parse.parse_qs(p.query, keep_blank_values=True).keys())
        return f"{p.scheme}://{p.netloc}{p.path}" + (f"?{','.join(q)}" if q else "")
    except Exception:
        return "<unparseable>"


def fetch(url, method="GET", headers=None, timeout=8):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, method=method, headers=h)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read(8192)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read(8192)
    except Exception as e:
        return None, {}, f"{type(e).__name__}".encode()


def chain(url, hops_max=6):
    hops, cur = [], url
    for _ in range(hops_max):
        st, hdr, _ = fetch(cur)
        loc = hdr.get("Location") or hdr.get("location")
        hops.append({"url": redact(cur), "http": st})
        if not loc:
            break
        cur = urllib.parse.urljoin(cur, loc)
    return hops


SEC_H = ("Content-Security-Policy", "Strict-Transport-Security",
         "X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy")
out = {"mode": "ke_side_channel_anonymous_probe"}

# ---------- 1. 主域表面 ----------
hosts = [
    "https://login.ke.com/login",
    "https://moma.ke.com/nchat",
    "https://wandou.ke.com/chat",
    "https://app-prd.ke.com/",
    "https://moma-data.ke.com/",
    "https://smart-mo.ke.com/xiaomo-user",
    "https://smart-mo.ke.com/xiaomo-pet",
    "https://flow-forge.ke.com/moma-business-logic/",
    "https://linkspace.ke.com/",
    "https://opera-service.ke.com/myself",
    "https://i.c-pc-webapi.ke.com/",
    "https://bms.lease.ke.com/",
    "https://t.lianjia.com/",
    "https://hetong.link.lianjia.com/",
    "https://xiaoxi.link.lianjia.com/",
    "https://main.link.lianjia.com/",
    "https://public-digc.ke.com/",
]
surface = {}
for u in hosts:
    st, hdr, body = fetch(u)
    title = ""
    m = re.search(rb"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    if m:
        title = m.group(1).decode("utf-8", "replace").strip()[:60]
    surface[u] = {"http": st, "server": hdr.get("Server", ""),
                  "title": title,
                  "sec_headers": [h for h in SEC_H if h in hdr]}
out["host_surface"] = surface

# ---------- 2. 泄漏测试域名解析 ----------
staging = ["beta.ttb.test.ke.com", "prd-assistant-backend.ttb.test.ke.com",
           "app.moma.ttb.test.ke.com", "moma-data.ttb.test.ke.com",
           "smart-mo.ttb.test.ke.com", "test-login.ke.com",
           "test-codelink-member.ke.com"]
dns = {}
for h in staging:
    try:
        ips = socket.getaddrinfo(h, 443, socket.AF_INET)
        ip = ips[0][4][0]
        dns[h] = {"resolves": True, "ip": ip}
        st, hdr, body = fetch(f"https://{h}/", timeout=6)
        if st is None:
            st, hdr, body = fetch(f"http://{h}/", timeout=6)
        dns[h]["http"] = st
        m = re.search(rb"<title[^>]*>(.*?)</title>", body, re.I | re.S)
        dns[h]["title"] = (m.group(1).decode("utf-8", "replace").strip()[:50]
                           if m else "")
    except socket.gaierror:
        dns[h] = {"resolves": False}
    except Exception as e:
        dns[h] = {"resolves": True, "error": type(e).__name__}
out["staging_dns"] = dns

# ---------- 3. 重定向链 ----------
out["redirect_chains"] = {
    "wxwork_auto_login": chain(
        "https://wxwork.ke.com/wxwork/login/auto?app=prd-assistant-new_1000896&loginPath=%2Fnchat"),
    "app_moma_root": chain("https://app-moma.ke.com/"),
    "app_prd_root": chain("https://app-prd.ke.com/"),
    "test_codelink": chain("https://test-codelink-member.ke.com/"),
}

# ---------- 4. Authing redirect_uri 校验 ----------
authing = {}
base = ("https://prd-cn.authing.cn/oidc/auth?"
        "client_id=684924e7ccdbe4f335d3287a&response_type=code&scope=openid&state=probe")
for tag, ru in (("arbitrary", "https%3A%2F%2Fexample.com%2Fcb"),
                ("control_login_ke", "https%3A%2F%2Flogin.ke.com%2Flogin")):
    st, hdr, body = fetch(base + "&redirect_uri=" + ru)
    loc = hdr.get("Location", "")
    text = body.decode("utf-8", "replace")
    err = re.search(r"(invalid|error|redirect)[^<]{0,120}", text, re.I)
    authing[tag] = {"http": st, "location_shape": redact(loc) if loc else "",
                    "error_hint": err.group(0)[:120] if err else ""}
out["authing_redirect_uri"] = authing

# ---------- 5. Moma/豌豆侧门（匿名） ----------
BACKEND = "https://prd-assistant-backend.ke.com"
W = "https://wandou.ke.com"
doors = {}
for path, tag, method, data in (
    ("/api/refore/access-token", "refore_token", "GET", None),
    ("/api/provider/callback", "provider_callback", "GET", None),
    ("/api/customer_auth/send_code", "send_code_empty_post", "POST", b"{}"),
    ("/api/offline/migrate/user-trigger", "migrate_trigger", "GET", None),
    ("/api/offline/migrate/old-cluster-top-users", "old_cluster_top", "GET", None),
    ("/api/connector/feishu/auth", "feishu_connector", "GET", None),
    ("/api/xiaomo/pet/placeholder", "xiaomo_pet", "GET", None),
):
    h = {"User-Agent": UA, "Accept": "application/json"}
    if data:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(BACKEND + path, data=data, method=method, headers=h)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=10) as r:
            st, b = r.status, r.read(2048)
    except urllib.error.HTTPError as e:
        st, b = e.code, e.read(2048)
    except Exception as e:
        doors[tag] = {"error": type(e).__name__}
        continue
    try:
        j = json.loads(b)
        doors[tag] = {"http": st, "errno": j.get("errno"),
                      "errmsg": (j.get("errmsg") or "")[:80]}
    except Exception:
        doors[tag] = {"http": st, "non_json_len": len(b)}
out["moma_side_doors_anon"] = doors

for path, tag in (("/api/v1/welcome/ping", "welcome_ping"),
                  ("/api/v2/agent/sessions/1/files/access-token", "agent_file_token"),
                  ("/api/v2/admin/agent/tasks/1/files/access-token", "admin_file_token")):
    st, hdr, b = fetch(W + path)
    try:
        j = json.loads(b)
        doors[tag] = {"http": st, "code": j.get("code"),
                      "message": (j.get("message") or "")[:60]}
    except Exception:
        doors[tag] = {"http": st, "non_json_len": len(b)}
out["wandou_side_doors_anon"] = doors

# ---------- 6. CDN 版本/目录 ----------
cdn = {}
APP = "60758c5d-5f65-47aa-8238-645d8caaffb1"
for tag, path in (
    ("moma_img_root", f"https://file.ljcdn.com/moma-img/"),
    ("app_dir_listing", f"https://file.ljcdn.com/moma-img/app-{APP}-6122284/js/"),
    ("version_minus1", f"https://file.ljcdn.com/moma-img/app-{APP}-6122283/js/"),
    ("version_plus1", f"https://file.ljcdn.com/moma-img/app-{APP}-6122285/js/"),
    ("s1_root", "https://s1.ljcdn.com/"),
):
    st, hdr, b = fetch(path)
    listing = b"Directory" in b or b"Index of" in b
    cdn[tag] = {"http": st, "dir_listing": listing, "len": len(b)}
out["cdn_probe"] = cdn

# ---------- 7. CORS / 方法 ----------
cors = {}
for u in ("https://wandou.ke.com/api/v1/users/me",
          "https://prd-assistant-backend.ke.com/api/user/info",
          "https://prd-assistant-backend.ke.com/api/public/homepage/bootstrap",
          "https://lease-pz.link.lianjia.com/api/houseList/search/pc/list",
          "https://app-moma.ke.com/falcon/city/list"):
    st, hdr, b = fetch(u, headers={"Origin": "https://probe-origin.example"})
    cors[u.split("//")[1].split("/")[0] + u.split("//")[1].split("/", 1)[1].split("?")[0]] = {
        "http": st,
        "acao": hdr.get("Access-Control-Allow-Origin", ""),
        "acac": hdr.get("Access-Control-Allow-Credentials", ""),
        "acam": hdr.get("Access-Control-Allow-Methods", "")}
out["cors_audit"] = cors

st, hdr, b = fetch("https://wandou.ke.com/api/v1/users/me", method="TRACE")
out["trace_method"] = {"http": st}
st, hdr, b = fetch("https://wandou.ke.com/api/v1/users/me", method="OPTIONS")
out["options_method"] = {"http": st, "allow": hdr.get("Allow", "")}

# ---------- 8. 风控 SDK 静态分析 ----------
try:
    st, hdr, b = fetch("https://s1.ljcdn.com/risk-control/static/keRiskControl.js",
                       timeout=15)
    js = b.decode("utf-8", "replace") if st == 200 else ""
    # 只取前 200KB（之前实测 311KB）
    if not js:
        with urllib.request.urlopen(urllib.request.Request(
                "https://s1.ljcdn.com/risk-control/static/keRiskControl.js",
                headers={"User-Agent": UA}), timeout=20) as r:
            js = r.read().decode("utf-8", "replace")
    urls = sorted(set(re.findall(r"""["'`](https?://[a-zA-Z0-9.\-]+/[^"'`\s]{0,60})["'`]""",
                                 js)))[:25]
    keys = sorted(set(re.findall(r"""["'`]([a-zA-Z_]*(?:[Ss]ign|[Tt]oken|[Kk]ey|appId|secret)[a-zA-Z_]*)["'`]""",
                                 js)))[:30]
    out["risk_sdk"] = {"len": len(js), "urls": urls, "crypto_like_keys": keys}
except Exception as e:
    out["risk_sdk"] = {"error": type(e).__name__}

print(json.dumps(out, ensure_ascii=False, indent=1))
