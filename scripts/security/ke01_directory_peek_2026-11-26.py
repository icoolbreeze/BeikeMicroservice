"""KE-01 复现：员工目录小样本真人实证（服务器端，只读，2 请求，展示级脱敏）。

授权口径（2026-11-26）：
- 复用 /var/lib/crm-connector/credential_store.bin 的 TGC 走 CAS 换票；
- 仅 2 条 GET：正对照 /api/user/info + /api/aroute/users/page 单页 5 条 query=a；
- 不落盘、不写 evidence；个人标识在进程内脱敏后仅打印到 stdout：
  姓名/昵称/上级名保留首字、手机保留前3后4、账号/邮箱/UCID 部分遮蔽、
  生日仅显年份、头像只留长度；组织/职务/办公地点为公司信息按原值展示。
"""
import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import Cookie, CookieJar

STORE = "/var/lib/crm-connector/credential_store.bin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
BACKEND = "https://prd-assistant-backend.ke.com"


class _NR(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def session_jar():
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
    return jar


def get(jar, path):
    t0 = time.time()
    req = urllib.request.Request(BACKEND + path,
                                 headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(jar)).open(req, timeout=20) as r:
            return r.status, json.loads(r.read()), round(time.time() - t0, 3)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), round(time.time() - t0, 3)


def mask_name(v):
    if not v:
        return v
    s = str(v)
    return s[0] + "*" * (len(s) - 1) if len(s) > 1 else s


def mask_mobile(v):
    if not v:
        return v
    s = str(v)
    return f"{s[:3]}****{s[-4:]}" if len(s) >= 7 else "***"


def mask_mid(v, head=2, tail=2):
    if not v:
        return v
    s = str(v)
    return f"{s[:head]}***{s[-tail:]}" if len(s) > head + tail else "***"


def mask_email(v):
    if not v or "@" not in str(v):
        return mask_mid(v)
    name, domain = str(v).split("@", 1)
    return (name[0] + "***@" + domain) if name else "***@" + domain


def mask_birthday(v):
    if not v:
        return v
    try:
        return str(time.gmtime(int(v) / 1000).tm_year) + "-**-**"
    except Exception:
        return "***"


PERSONAL = {
    "userName": mask_name, "nickName": mask_name, "supervisorName": mask_name,
    "superior": mask_mid, "virtualSuperior": mask_mid,
    "mobile": mask_mobile, "homePhone": mask_mobile, "compPhone": mask_mobile,
    "email": mask_email, "account": mask_mid, "usercode": mask_mid,
    "ucid": mask_mid, "customerId": mask_mid,
    "idCard": lambda v: "***" if v else v,
    "birthday": mask_birthday,
    "avatar": lambda v: f"<url len={len(str(v))}>" if v else v,
}

jar = session_jar()

# 1) 正对照：确认员工会话有效
st, body, elapsed = get(jar, "/api/user/info")
print("== positive control /api/user/info ==")
print(json.dumps({"http": st, "errno": body.get("errno"),
                  "errmsg": body.get("errmsg"), "elapsed_s": elapsed},
                 ensure_ascii=False))
if body.get("errno") != 0:
    raise SystemExit("session invalid; abort before directory request")

# 2) 员工目录：单页 5 条
st, body, elapsed = get(jar, "/api/aroute/users/page?page=1&pageSize=5&query=a")
data = body.get("data") or {}
rows = data.get("list") or []
print("\n== /api/aroute/users/page page=1 pageSize=5 query=a ==")
print(json.dumps({"http": st, "errno": body.get("errno"),
                  "totalCount": data.get("totalCount"),
                  "returned": len(rows), "elapsed_s": elapsed}, ensure_ascii=False))

for i, row in enumerate(rows, 1):
    masked = {}
    for k, v in row.items():
        fn = PERSONAL.get(k)
        masked[k] = fn(v) if fn else v
    print(f"\n--- person {i} (fields={len(row)}) ---")
    view = {k: masked[k] for k in (
        "ucid", "userName", "sex", "mobile", "email", "account", "birthday",
        "orgName", "compName", "ucPositionName", "ehrPositionName",
        "officeAddressName", "locationName", "supervisorName",
        "entryDate", "status", "highestDegreeName") if k in masked}
    print(json.dumps(view, ensure_ascii=False, indent=1))
    extra = sorted(k for k in masked if k not in view)
    print("other_fields:", ", ".join(extra))

print("\nredaction: personal identifiers masked in-process; nothing written to disk")
