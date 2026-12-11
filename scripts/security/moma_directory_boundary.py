"""Moma 目录接口匿名边界、分页上限与敏感字段填充率（只读，脱敏计数）。"""
import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import Cookie, CookieJar

STORE = "/var/lib/crm-connector/credential_store.bin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
BACKEND = "https://prd-assistant-backend.ke.com"
PATH = "/api/aroute/users/page"


class _NR(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def get(url, jar=None, headers=None):
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar or CookieJar()))
    req = urllib.request.Request(url, headers=headers or {"User-Agent": UA,
                                                          "Accept": "application/json"})
    try:
        with opener.open(req, timeout=15) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


# 1. 匿名边界
st, body = get(BACKEND + PATH + "?page=1&pageSize=5&query=1")
anon = {"http": st, "errno": body.get("errno"),
        "errmsg": body.get("errmsg"), "data_null": body.get("data") is None}

# 2. 登录态会话
d = json.load(open(STORE))
refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
jar = CookieJar()
for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
          "lianjia_ssid", "lianjia_uuid"):
    if refresh.get(n):
        jar.set_cookie(Cookie(0, n, refresh[n], None, False, ".ke.com", True,
                              True, "/", True, True, None, False, None, None, {}, False))
cas = ("https://login.ke.com/login?service=" +
       urllib.parse.quote("https://prd-assistant-backend.ke.com/login", safe=""))
op = urllib.request.build_opener(_NR(), urllib.request.HTTPCookieProcessor(jar))
try:
    op.open(urllib.request.Request(cas, headers={"User-Agent": UA}), timeout=15)
except urllib.error.HTTPError as e:
    loc = e.headers["Location"]
urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(jar)).open(
    urllib.request.Request(loc, headers={"User-Agent": UA}), timeout=15).read()

# 3. pageSize 上限与手机号填充率（样本页，仅计数，不取值）
st, body = get(BACKEND + PATH + "?page=1&pageSize=100&query=a", jar)
data = body.get("data") or {}
rows = data.get("list") or []
fill = {}
for k in ("mobile", "email", "idCard", "birthday", "officeAddress", "superior", "account"):
    present = sum(1 for r in rows if k in r)
    populated = sum(1 for r in rows if r.get(k) not in (None, "", []))
    fill[k] = {"present": present, "populated": populated,
               "fill_rate": round(populated / len(rows), 3) if rows else None}
page_probe = {"http": st, "requested_page_size": 100,
              "returned_rows": len(rows), "totalCount": data.get("totalCount"),
              "sensitive_fill_in_sample": fill}

# 4. 深页可达性（翻到第 100 页，验证枚举可持续性，不输出内容）
st, body = get(BACKEND + PATH + "?page=100&pageSize=100&query=a", jar)
d2 = body.get("data") or {}
deep = {"http": st, "errno": body.get("errno"),
        "returned_rows": len(d2.get("list") or []),
        "totalCount": d2.get("totalCount")}

print(json.dumps({"anonymous_boundary": anon,
                  "page_size_probe": page_probe,
                  "deep_page_100": deep}, ensure_ascii=False, indent=2))
