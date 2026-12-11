"""第三组旁路：staging OpenAPI 面 + CAS service 白名单 + gotoURL 重定向 + 令牌受众扇出。"""
import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import Cookie, CookieJar

STORE = "/var/lib/crm-connector/credential_store.bin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
OUT = {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def call(url, headers=None, jar=None, data=None, method="GET", timeout=12):
    handlers = []
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    handlers.append(NoRedirect())
    req = urllib.request.Request(url, method=method, data=data,
                                 headers=headers or {"User-Agent": UA})
    try:
        with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as r:
            multi = {}
            for k, v in r.headers.items():
                multi.setdefault(k, []).append(v)
            return r.status, dict(r.headers), r.read(262144), multi
    except urllib.error.HTTPError as e:
        multi = {}
        for k, v in (e.headers or {}).items():
            multi.setdefault(k, []).append(v)
        return e.code, dict(e.headers or {}), e.read(262144), multi
    except Exception as e:
        return None, {}, f"{type(e).__name__}".encode(), {}


def redact(u):
    try:
        p = urllib.parse.urlsplit(u)
        q = sorted(urllib.parse.parse_qs(p.query, keep_blank_values=True).keys())
        return f"{p.scheme}://{p.netloc}{p.path}" + (f"?{','.join(q)}" if q else "")
    except Exception:
        return "<unparseable>"


# ================= 1. staging OpenAPI 面测绘 =================
st, hdr, b, _ = call("http://prd-assistant-backend.ttb.test.ke.com/openapi.json")
try:
    spec = json.loads(b)
    paths = {}
    for p, ops in (spec.get("paths") or {}).items():
        paths[p] = sorted(k.upper() for k in ops.keys() if k in
                          ("get", "post", "put", "delete", "patch"))
    OUT["staging_openapi"] = {
        "title": (spec.get("info") or {}).get("title"),
        "version": (spec.get("info") or {}).get("version"),
        "path_count": len(paths),
        "paths": dict(list(paths.items())[:60]),
        "has_security_schemes": bool((spec.get("components") or {}).get("securitySchemes")),
    }
except Exception as e:
    OUT["staging_openapi"] = {"error": type(e).__name__, "len": len(b)}

# staging 是否允许匿名写接口（探测 POST 端点的鉴权门，不发送真实数据）
post_probe = {}
for p in list((OUT.get("staging_openapi", {}).get("paths") or {}).keys())[:0] or []:
    pass
# 从 openapi 提取 POST 路径，取前 5 个只做空体 POST 探测鉴权门（不发数据）
if isinstance(OUT.get("staging_openapi"), dict) and OUT["staging_openapi"].get("paths"):
    posts = [p for p, m in OUT["staging_openapi"]["paths"].items() if "POST" in m][:5]
    for p in posts:
        st2, h2, b2, _ = call("http://prd-assistant-backend.ttb.test.ke.com" + p,
                           method="POST", data=b"{}",
                           headers={"User-Agent": UA, "Content-Type": "application/json"})
        try:
            jj = json.loads(b2)
            post_probe[p] = {"http": st2, "errno": jj.get("errno")}
        except Exception:
            post_probe[p] = {"http": st2, "non_json_len": len(b2)}
OUT["staging_post_auth_gate"] = post_probe

# ================= 2. 会话与 CAS service 白名单 =================
d = json.load(open(STORE))
refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
material = json.loads(base64.b64decode(d["credential_material_b64"]))
tgc = refresh.get("TGC")


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def cas_jar():
    jar = CookieJar()
    for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
              "lianjia_ssid", "lianjia_uuid"):
        if refresh.get(n):
            seed(jar, n, refresh[n], ".ke.com")
    return jar


# 连接器状态（确认会话活性）
st, hdr, b, _ = call("http://127.0.0.1:8020/api/v1/connection/status")
OUT["connector_status"] = {"http": st, "body": json.loads(b) if st == 200 else None}

services = [
    ("control_lease", "https://lease-pz.link.lianjia.com/login?gotoURL=%252F"),
    ("moma_backend", "https://prd-assistant-backend.ke.com/login"),
    ("wandou_origin", "https://wandou.ke.com/"),
    ("arbitrary_example_com", "https://example.com/"),
    ("staging_backend", "https://prd-assistant-backend.ttb.test.ke.com/login"),
    ("app_moma_app", "https://app-moma.ke.com/60758c5d-5f65-47aa-8238-645d8caaffb1/"),
    ("http_scheme_target", "http://house.link.lianjia.com/shiro-cas"),
]
cas_tests = {}
for tag, svc in services:
    jar = cas_jar()
    st, hdr, b, _ = call("https://login.ke.com/login?service=" +
                         urllib.parse.quote(svc, safe=""), jar=jar)
    loc = hdr.get("Location", "")
    cas_tests[tag] = {
        "http": st,
        "mints_st": "ticket=ST-" in loc,
        "loc_host": urllib.parse.urlsplit(loc).netloc if loc else "",
        "loc_is_login_page": "login.ke.com" in loc and "ticket=" not in loc,
    }
OUT["cas_service_whitelist"] = cas_tests

# ================= 3. gotoURL 开放重定向 =================
REDIR_TARGET = "https://example.com/landed"
variants = {
    "plain_https": REDIR_TARGET,
    "protocol_relative": "//example.com/landed",
    "double_encoded": "%2F%2Fexample.com%2Flanded",
}
goto_results = {}
for tag, target in variants.items():
    jar = cas_jar()
    service = ("https://lease-pz.link.lianjia.com/login?gotoURL=" +
               urllib.parse.quote(target, safe=""))
    st, hdr, b, _ = call("https://login.ke.com/login?service=" +
                         urllib.parse.quote(service, safe=""), jar=jar)
    loc1 = hdr.get("Location", "")
    chain = [redact("CAS→" + loc1) if loc1 else "no-redirect"]
    final_host = urllib.parse.urlsplit(loc1).netloc if loc1 else ""
    if "ticket=ST-" in loc1:
        # 跟随 lease-pz 回调（无 cookie jar，观察最终落点）
        cur = loc1
        for _ in range(4):
            st2, h2, b2, _ = call(cur)
            loc2 = h2.get("Location", "")
            chain.append(redact(cur) + f" [{st2}]")
            if not loc2:
                final_host = urllib.parse.urlsplit(cur).netloc
                break
            cur = urllib.parse.urljoin(cur, loc2)
            final_host = urllib.parse.urlsplit(cur).netloc
    goto_results[tag] = {"chain": chain[:5], "final_host": final_host,
                         "open_redirect": "example.com" in final_host}
OUT["gotourl_open_redirect"] = goto_results

# ================= 4. Moma /login redirect 参数 =================
jar = cas_jar()
st, hdr, b, _ = call("https://login.ke.com/login?service=" +
                     urllib.parse.quote("https://prd-assistant-backend.ke.com/login", safe=""),
                     jar=jar)
loc = hdr.get("Location", "")
if "ticket=ST-" in loc:
    # 跟随回调一次以触发 Set-Cookie（多跳手动，收集全部 Set-Cookie）
    cur = loc
    jar2 = cas_jar()
    attrs = {}
    for _ in range(6):
        st2, h2, b2, multi2 = call(cur, jar=jar2)
        for raw in (multi2.get("Set-Cookie") or []):
            parts = raw.split(";")
            name = parts[0].split("=")[0].strip()
            attrs.setdefault(name, [])
            flags = [p.strip() for p in parts[1:] if p.strip()]
            if flags and flags not in attrs[name]:
                attrs[name].append(flags[0])
        loc2 = h2.get("Location", "")
        if not loc2:
            break
        cur = urllib.parse.urljoin(cur, loc2)
    OUT["moma_cookie_attrs"] = attrs
    # 登录后 /login 带 redirect 参数
    st3, h3, b3, _ = call("https://prd-assistant-backend.ke.com/login?redirect=" +
                          urllib.parse.quote(REDIR_TARGET), jar=jar2)
    loc3 = h3.get("Location", "")
    OUT["moma_login_redirect_param"] = {
        "http": st3, "location_shape": redact(loc3) if loc3 else "",
        "redirects_out": "example.com" in loc3}

    # 5. 令牌受众扇出：puzu 打其他 ke.com 子域
    puzu = material["puzu_lease_token"]
    fan = {}
    for host, path in (("https://smart-mo.ke.com", "/xiaomo-user/api/user/info"),
                       ("https://moma-data.ke.com", "/api/user/info"),
                       ("https://bms.lease.ke.com",
                        "/api/config/operation/retrieve/config?channelType=1"),
                       ("https://t.lianjia.com", "/")):
        stf, hf, bf, _ = call(host + path, headers={"Authorization": "Bearer " + puzu,
                                                    "Accept": "application/json"})
        try:
            jj = json.loads(bf)
            fan[host] = {"http": stf, "errno": jj.get("errno") or jj.get("code"),
                         "data_null": jj.get("data") in (None, [], {})}
        except Exception:
            fan[host] = {"http": stf, "non_json_len": len(bf)}
    OUT["puzu_audience_fanout"] = fan

    # 6. Moma 会话打 staging（跨环境会话隔离测试）
    stf, hf, bf, _ = call("http://prd-assistant-backend.ttb.test.ke.com/api/user/info",
                          jar=jar2)
    try:
        jj = json.loads(bf)
        OUT["moma_session_to_staging"] = {"http": stf, "errno": jj.get("errno"),
                                          "data_type": type(jj.get("data")).__name__}
    except Exception:
        OUT["moma_session_to_staging"] = {"http": stf, "non_json_len": len(bf)}

print(json.dumps(OUT, ensure_ascii=False, indent=1))
