"""Moma 注入主体精确核验 + create/state 结构（脱敏，只读）。"""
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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def open_with(url, jar, follow=True, data=None, headers=None):
    handlers = [urllib.request.HTTPCookieProcessor(jar)]
    if not follow:
        handlers.append(NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, data=data, headers=headers or {"User-Agent": UA})
    try:
        with opener.open(req, timeout=15) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


d = json.load(open(STORE))
refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
principal = str(d["employee_principal"])

jar = CookieJar()
for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid", "lianjia_ssid", "lianjia_uuid"):
    if refresh.get(n):
        seed(jar, n, refresh[n], ".ke.com")

service = "https://prd-assistant-backend.ke.com/login"
cas_url = "https://login.ke.com/login?service=" + urllib.parse.quote(service, safe="")
st, hdr, body = open_with(cas_url, jar, follow=False)
loc = hdr.get("Location", "")
assert "ticket=ST-" in loc
open_with(loc, jar, follow=True)

st, hdr, body = open_with(BACKEND + "/api/user/info", jar)
j = json.loads(body)
ui = j["data"]["user_info"]
# 只输出字段名与主体一致性，不输出原值
print("user_info_fields:", sorted(ui.keys()) if isinstance(ui, dict) else type(ui).__name__)
ucid_keys = [k for k in ui if "ucid" in k.lower() or k.lower() in ("id", "user_id", "userid")]
for k in ucid_keys:
    print(f"principal_check {k}: match={str(ui[k]) == principal} (len={len(str(ui[k]))})")
print("is_authenticated:", j["data"].get("is_authenticated"))
print("outer_cookie_names:", sorted(c.name for c in jar))

# create/state 匿名返回结构
req_data = json.dumps({"productType": "PRD_INTERNAL"}).encode()
st, hdr, body = open_with(
    BACKEND + "/api/user/auth/create/state", CookieJar(), follow=True,
    data=req_data, headers={"User-Agent": UA, "Content-Type": "application/json"})
j2 = json.loads(body)
data2 = j2.get("data")
print("anon_create_state:", {"http": st, "errno": j2.get("errno"),
                             "data_type": type(data2).__name__,
                             "data_len": len(data2) if isinstance(data2, str) else None,
                             "data_prefix": data2[:6] if isinstance(data2, str) else None})
