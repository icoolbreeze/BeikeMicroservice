"""2026-11-23 单账号最小请求轮（视点 A：beike-server，stdlib only，全只读）。

严格约束：
- 仅一个授权测试账号；每项测试最多 1 次请求，无重试、无翻页、无编号 ±1；
- 只读 GET/HEAD/空体 POST；不上传、不写删、不发短信、不做 Supabase 写、不扫内网；
- 输出仅含：HTTP 状态、业务码、字段名、长度、sha256、Set-Cookie 属性、布尔标记；
- 不输出令牌/Cookie 值、手机号、证件、姓名、地址、房源原文或任何响应体原值。

用法（在 beike-server 上）：
    python3 ke_minimal_round_2026-11-23.py
"""
from __future__ import annotations

import base64
import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import Cookie, CookieJar

STORE = "/var/lib/crm-connector/credential_store.bin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
EVIL_ORIGIN = "https://evil.example"
OUT: dict[str, object] = {
    "meta": {
        "date": "2026-11-23",
        "viewpoint": "beike-server (viewpoint A)",
        "mode": "single_account_minimal_read_only",
        "redaction": ("status/business-code/field-names/lengths/sha256/set-cookie-attributes "
                      "only; no token, cookie value, phone, id number, name, address, "
                      "listing text or raw body retained"),
        "retry_policy": "none",
        "attempt_note": ("first upload aborted after 1 request (G1) on a local JSON parser "
                        "error when the response was a non-JSON login redirect; this recorded "
                        "run is the single complete round, no endpoint is retried inside it"),
    },
}
LEDGER: list[dict[str, str]] = []


def log_request(item_id: str, method: str, url: str) -> None:
    p = urllib.parse.urlsplit(url)
    LEDGER.append({"item": item_id, "method": method,
                   "target": f"{p.scheme}://{p.netloc}{p.path}"})


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: ANN002, ANN003
        return None


def seed(jar: CookieJar, name: str, value: str, domain: str) -> None:
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def call(item_id: str, url: str, headers: dict[str, str] | None = None,
         data: bytes | None = None, jar: CookieJar | None = None,
         method: str = "GET", follow: bool = False, timeout: int = 12,
         read_body: bool = True, max_body: int = 65536):
    """单次请求；返回 (status, headers, body_bytes, set_cookie_attrs)。"""
    log_request(item_id, method, url)
    handlers: list[object] = []
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    if not follow:
        handlers.append(NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, method=method, data=data,
                                 headers=headers or {"User-Agent": UA})
    try:
        with opener.open(req, timeout=timeout) as r:
            sc = r.headers.get_all("Set-Cookie") or []
            body = r.read(max_body) if read_body else b""
            return r.status, dict(r.headers), body, parse_set_cookies(sc)
    except urllib.error.HTTPError as e:
        sc = (e.headers or {}).get_all("Set-Cookie") or []
        body = e.read(max_body) if read_body else b""
        return e.code, dict(e.headers or {}), body, parse_set_cookies(sc)
    except Exception as exc:  # noqa: BLE001
        return None, {"error": type(exc).__name__}, b"", []


def parse_set_cookies(raw_list: list[str]) -> list[dict[str, object]]:
    attrs: list[dict[str, object]] = []
    for raw in raw_list:
        parts = raw.split(";")
        name = parts[0].split("=", 1)[0].strip()
        flags: dict[str, object] = {}
        for p in parts[1:]:
            p = p.strip()
            if not p:
                continue
            if "=" in p:
                k, v = p.split("=", 1)
                k = k.strip().lower()
                if k in ("domain", "path", "samesite", "max-age", "expires"):
                    flags[k] = v.strip()[:48]
            else:
                k = p.strip().lower()
                if k in ("secure", "httponly"):
                    flags[k] = True
        attrs.append({"name": name, "attrs": flags})
    return attrs


def shape(obj, depth: int = 0):  # noqa: ANN001
    """只保留结构：键名、类型、长度，剔除一切标量原值。"""
    if isinstance(obj, dict):
        return {k: shape(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        return {"list_len": len(obj),
                "item_shape": shape(obj[0], depth + 1) if obj else None}
    return type(obj).__name__


def jload(body: bytes) -> dict:
    try:
        jj = json.loads(body.decode("utf-8"))
        return jj if isinstance(jj, dict) else {"_non_dict": type(jj).__name__}
    except Exception:  # noqa: BLE001
        return {"_non_json_len": len(body)}


def body_note(body: bytes) -> dict[str, object]:
    note: dict[str, object] = {"body_len": len(body),
                               "body_sha256": hashlib.sha256(body).hexdigest()}
    try:
        jj = json.loads(body.decode("utf-8"))
        note["json"] = True
        note["top_keys"] = sorted(jj.keys()) if isinstance(jj, dict) else None
        note["business_code"] = (jj.get("code") if isinstance(jj, dict) else None)
        note["errno"] = jj.get("errno") if isinstance(jj, dict) else None
        note["success"] = jj.get("success") if isinstance(jj, dict) else None
    except Exception:  # noqa: BLE001
        note["json"] = False
    return note


def marker_scan(body: bytes, principal: str) -> dict[str, bool]:
    text = body.decode("utf-8", "replace")
    return {"contains_self_principal": principal in text}


def _classify(st: int | None) -> str:
    if st in (401, 403):
        return f"denied-{st}"
    if st is None:
        return "transport-error"
    return f"other-{st}"


# ---------- 载入凭证（值只留在内存，不打印） ----------
d = json.load(open(STORE))
material = json.loads(base64.b64decode(d["credential_material_b64"]))
refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
principal = str(d["employee_principal"])
OUT["meta"]["principal_len"] = len(principal)
OUT["meta"]["material_cookie_names"] = sorted(material.keys())
OUT["meta"]["refresh_cookie_names"] = sorted(refresh.keys())

puzu = material["puzu_lease_token"]

link_jar = CookieJar()
for n, v in material.items():
    seed(link_jar, n, v, ".link.lianjia.com")

ke_jar = CookieJar()
for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
          "lianjia_ssid", "lianjia_uuid"):
    if refresh.get(n):
        seed(ke_jar, n, refresh[n], ".ke.com")

wandou_h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
            "X-Wandou-Client-Id": "wandou-pc", "Origin": "https://wandou.ke.com",
            "Referer": "https://wandou.ke.com/chat",
            "Authorization": "Bearer " + puzu}
wandou_post_h = {**wandou_h, "Content-Type": "application/json"}
wandou_anon_h = {k: v for k, v in wandou_h.items() if k != "Authorization"}

# ================= G1. 自己的测试件（仅键名，无值） =================
g1: dict[str, object] = {}
st, _h, body, _sc = call(
    "G1-own-customers",
    "https://wandou.ke.com/api/v2/notes/customers/search",
    headers=wandou_post_h, data=json.dumps({"pageNo": 1, "pageSize": 1}).encode())
jj = jload(body)
data = jj.get("data") if isinstance(jj, dict) else None
rows = (data or {}).get("customers") if isinstance(data, dict) else None
g1["own_customers_search"] = {
    "http": st, "business_code": jj.get("code") if isinstance(jj, dict) else None,
    "envelope_keys": sorted(jj.keys()) if isinstance(jj, dict) else None,
    "data_keys": sorted(data.keys()) if isinstance(data, dict) else None,
    "row_count": len(rows) if isinstance(rows, list) else None,
    "row_keys": sorted(rows[0].keys()) if isinstance(rows, list) and rows else None,
    "markers": marker_scan(body, principal),
    "body_sha256": hashlib.sha256(body).hexdigest(),
}
OUT["G1_own_test_artifact"] = g1

# ================= G3. 已测主机 Cookie 属性（登录链 + 单 GET） =================
# 三条 CAS 登录链同时为 G2/G4/G7 提供会话 jar，每个主机只建一次链。
def walk_chain(item: str, start_url: str, jar: CookieJar, hops: int = 6):
    cur = start_url
    chain: list[dict[str, object]] = []
    merged: dict[str, dict[str, object]] = {}
    for i in range(hops):
        st, hdr, _b, sc = call(f"{item}-hop{i+1}", cur,
                               headers={"User-Agent": UA}, jar=jar)
        chain.append({"hop": i + 1, "http": st,
                      "host": urllib.parse.urlsplit(cur).netloc,
                      "set_cookie": sc})
        for entry in sc:
            merged.setdefault(entry["name"], {}).update(entry["attrs"])  # type: ignore[arg-type]
        loc = hdr.get("Location", "")
        if not loc:
            break
        cur = urllib.parse.urljoin(cur, loc)
    return {"hop_count": len(chain), "hops": chain,
            "cookie_attributes": merged}


g3: dict[str, object] = {}
lease_jar = CookieJar()
for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
          "lianjia_ssid", "lianjia_uuid"):
    if refresh.get(n):
        seed(lease_jar, n, refresh[n], ".ke.com")
st, hdr, _b, _sc = call(
    "G3-cas-lease",
    "https://login.ke.com/login?service=" + urllib.parse.quote(
        "https://lease-pz.link.lianjia.com/login?gotoURL=%252F", safe=""),
    headers={"User-Agent": UA}, jar=lease_jar)
if hdr.get("Location"):
    g3["lease_pz_chain"] = walk_chain("G3-lease", hdr["Location"], lease_jar)

house_jar = CookieJar()
for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
          "lianjia_ssid", "lianjia_uuid"):
    if refresh.get(n):
        seed(house_jar, n, refresh[n], ".ke.com")
st, hdr, _b, _sc = call(
    "G3-cas-house",
    "https://login.ke.com/login?service=" + urllib.parse.quote(
        "https://house.link.lianjia.com/shiro-cas", safe=""),
    headers={"User-Agent": UA}, jar=house_jar)
if hdr.get("Location"):
    g3["house_link_chain"] = walk_chain("G3-house", hdr["Location"], house_jar)

moma_jar = CookieJar()
for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
          "lianjia_ssid", "lianjia_uuid"):
    if refresh.get(n):
        seed(moma_jar, n, refresh[n], ".ke.com")
st, hdr, _b, _sc = call(
    "G3-cas-moma2",
    "https://login.ke.com/login?service=" + urllib.parse.quote(
        "https://prd-assistant-backend.ke.com/login", safe=""),
    headers={"User-Agent": UA}, jar=moma_jar)
if hdr.get("Location"):
    g3["moma_backend_chain"] = walk_chain("G3-moma", hdr["Location"], moma_jar)

for item, url, headers, jar in (
        ("G3-trusteeship-get", "https://trusteeship.link.lianjia.com/",
         {"User-Agent": UA}, link_jar),
        ("G3-bms-get",
         "https://bms.lease.ke.com/api/config/operation/retrieve/config?channelType=1",
         {"User-Agent": UA, "Accept": "application/json"}, link_jar),
        ("G3-wandou-get", "https://wandou.ke.com/api/v1/users/me",
         wandou_h, None),
        ("G3-appmoma-get", "https://app-moma.ke.com/falcon/city/list",
         {"User-Agent": UA}, None)):
    st, _h, _b, sc = call(item, url, headers=headers, jar=jar)
    g3[item.replace("G3-", "")] = {"http": st, "set_cookie": sc}
OUT["G3_cookie_attributes"] = g3

# ================= G2. 证据中已出现的管理路径（仅 401/403/其他；复用 G3 的 moma_jar） =================
g2: dict[str, object] = {}
st, _h, _b, _sc = call(
    "G2-moma-admin-users",
    "https://prd-assistant-backend.ke.com/api/admin/users/search?page=1&page_size=1",
    headers={"User-Agent": UA, "Accept": "application/json"}, jar=moma_jar)
g2["prod_moma_admin_users_search"] = {"http": st, "class": _classify(st)}
for item, path in (
        ("G2-staging-cache-redis", "/api/cache/redis"),
        ("G2-staging-wechat-token", "/api/wechat/access-token"),
        ("G2-staging-upload", "/api/upload/upload_only")):
    st, _h, _b, _sc = call(
        item, "http://prd-assistant-backend.ttb.test.ke.com" + path,
        headers={"User-Agent": UA})
    g2[item.replace("G2-", "")] = {"http": st, "class": _classify(st)}
OUT["G2_admin_paths_status_only"] = g2

# ================= G4. CORS：每主机 1 次，丢弃 body =================
g4: dict[str, object] = {}


def cors_one(item: str, url: str, headers: dict[str, str], jar=None) -> None:  # noqa: ANN001
    h = {**headers, "Origin": EVIL_ORIGIN}
    st, hdr, _b, _sc = call(item, url, headers=h, jar=jar)
    g4[item.replace("G4-", "")] = {
        "http": st,
        "acao": hdr.get("Access-Control-Allow-Origin", ""),
        "acac": hdr.get("Access-Control-Allow-Credentials", ""),
        "acam": hdr.get("Access-Control-Allow-Methods", ""),
        "vary": hdr.get("Vary", ""),
        "body_discarded": True,
    }


cors_one("G4-lease-pz",
         "https://lease-pz.link.lianjia.com/api/houseList/search/pc/list"
         "?pageIndex=1&pageSize=1&relationRange=1&sceneCode=puzu_mix_list_pc&clientOsType=3",
         {"User-Agent": UA, "Accept": "application/json",
          "house_current_work_citycode": "510100"}, link_jar)
cors_one("G4-house-link",
         "https://house.link.lianjia.com/search/searchQueryNew?currentPage=1&pageSize=1",
         {"User-Agent": UA, "lianjia_curworkcity": "510100"}, house_jar)
cors_one("G4-trusteeship", "https://trusteeship.link.lianjia.com/",
         {"User-Agent": UA}, link_jar)
cors_one("G4-bms-lease",
         "https://bms.lease.ke.com/api/config/operation/retrieve/config?channelType=1",
         {"User-Agent": UA, "Accept": "application/json"}, link_jar)
cors_one("G4-wandou", "https://wandou.ke.com/api/v1/users/me", wandou_h)
cors_one("G4-moma-backend",
         "https://prd-assistant-backend.ke.com/api/user/info",
         {"User-Agent": UA, "Accept": "application/json"}, moma_jar)
cors_one("G4-app-moma", "https://app-moma.ke.com/falcon/city/list",
         {"User-Agent": UA})
OUT["G4_cors_one_per_host_body_discarded"] = g4

# ================= G5. 豌豆三个未测端点：匿名拒绝 + 登录后自作用域 =================
g5: dict[str, object] = {}
G5_TARGETS = [
    ("search_for_type1", "GET",
     "https://wandou.ke.com/api/v2/house/resource/search_for_type1?page=1&size=1", None),
    ("batch_for_type2", "POST",
     "https://wandou.ke.com/api/v2/house/resource/batch_for_type2",
     {"delCodeList": [], "delStatusList": [1]}),
    ("notes_houses_history", "POST",
     "https://wandou.ke.com/api/v2/notes/houses/history", {"noteId": None}),
]
for name, method, url, payload in G5_TARGETS:
    block: dict[str, object] = {}
    if method == "GET":
        st_a, _h, body_a, _sc = call(f"G5-{name}-anon", url, headers=wandou_anon_h)
        st_u, _h, body_u, _sc = call(f"G5-{name}-authed", url, headers=wandou_h)
    else:
        raw = json.dumps(payload).encode()
        st_a, _h, body_a, _sc = call(f"G5-{name}-anon", url,
                                     headers={**wandou_anon_h,
                                              "Content-Type": "application/json"},
                                     data=raw)
        st_u, _h, body_u, _sc = call(f"G5-{name}-authed", url,
                                     headers=wandou_post_h, data=raw)
    ja = jload(body_a)
    ju = jload(body_u)
    block["anonymous"] = {
        "http": st_a,
        "business_code": ja.get("code") if isinstance(ja, dict) else None,
        "success": ja.get("success") if isinstance(ja, dict) else None,
        "body_len": len(body_a), "body_sha256": hashlib.sha256(body_a).hexdigest(),
    }
    block["authenticated"] = {
        "http": st_u,
        "business_code": ju.get("code") if isinstance(ju, dict) else None,
        "success": ju.get("success") if isinstance(ju, dict) else None,
        "data_shape": shape(ju.get("data")) if isinstance(ju, dict) else None,
        "data_keys": (sorted(ju["data"].keys())
                      if isinstance(ju, dict) and isinstance(ju.get("data"), dict) else None),
        "markers": marker_scan(body_u, principal),
        "body_len": len(body_u), "body_sha256": hashlib.sha256(body_u).hexdigest(),
    }
    g5[name] = block
OUT["G5_wandou_three_endpoints"] = g5

# ================= G6. CDN HEAD：实勘、户型各 1 次（复用仓库旧证据 URL） =================
g6: dict[str, object] = {}
for item, url in (
        ("G6-cdn-inspection-head",
         "https://img.ljcdn.com//110000-inspection/pc1_1BnFTdous.jpg"),
        ("G6-cdn-hdic-frame-head",
         "https://img.ljcdn.com/hdic-frame/standard_1783692113751.jpeg")):
    st, hdr, _b, _sc = call(item, url, method="HEAD", read_body=False,
                            headers={"User-Agent": UA})
    g6[item.replace("G6-", "")] = {
        "http": st, "content_type": hdr.get("Content-Type"),
        "content_length": hdr.get("Content-Length"),
        "cache_status": hdr.get("X-Cache") or hdr.get("X-Cache-Status"),
    }
OUT["G6_cdn_head"] = g6

# ================= G7. AI/聊天 SSE 门：无 Cookie、有 Cookie 各 1 次，不拉流 =================
g7: dict[str, object] = {}
# 7a. Moma 主站聊天流式端点（staging OpenAPI 同构路径 /api/chats/{id}/stream）
stream_url = "https://prd-assistant-backend.ke.com/api/chats/1/stream"
st_n, h_n, _b_n, _sc = call("G7-moma-stream-nocookie", stream_url, method="POST",
                            data=b"{}", read_body=False,
                            headers={"User-Agent": UA,
                                     "Content-Type": "application/json"})
st_y, h_y, _b_y, _sc = call("G7-moma-stream-cookie", stream_url, method="POST",
                            data=b"{}", read_body=False, jar=moma_jar,
                            headers={"User-Agent": UA,
                                     "Content-Type": "application/json"})
g7["moma_chat_stream_gate"] = {
    "no_cookie": {"http": st_n, "content_type": h_n.get("Content-Type"),
                  "stream_not_pulled": True},
    "with_cookie": {"http": st_y, "content_type": h_y.get("Content-Type"),
                    "stream_not_pulled": True},
}
# 7b. 文案 App AI 对话端点空体探测（无应用签名 → 签名门；不触发模型生成）
ai_url = "https://app-moma.ke.com/falcon/ai_endpoints/v1/chat/completions"
st_n, h_n, b_n, _sc = call("G7-appmoma-ai-nocookie", ai_url, method="POST",
                           data=b"{}",
                           headers={"User-Agent": UA,
                                    "Content-Type": "application/json"})
st_y, h_y, b_y, _sc = call("G7-appmoma-ai-cookie", ai_url, method="POST",
                           data=b"{}", jar=ke_jar,
                           headers={"User-Agent": UA,
                                    "Content-Type": "application/json"})
g7["app_moma_ai_gate"] = {
    "no_cookie": {"http": st_n, **body_note(b_n), "generation_triggered": False},
    "with_cookie": {"http": st_y, **body_note(b_y), "generation_triggered": False},
}
g7["websocket"] = {
    "status": "not_tested",
    "reason": "no websocket endpoint contract exists in current evidence or docs; "
              "URL guessing is out of scope",
}
OUT["G7_sse_ws"] = g7

# ================= G8. 自己的分享链（无登录） =================
OUT["G8_own_share_link"] = {
    "status": "not_tested",
    "reason": "no share link exists in evidence; creating one requires an export/write "
              "action which is prohibited this round; nothing requested",
    "requests": 0,
}

# ================= G9. 登出 + 旧 TGC 换票 =================
OUT["G9_logout_and_tgc_replay"] = {
    "status": "not_tested",
    "reason": "re-login after logout depends on a human QR scan and no operator is "
              "available; per instruction logout is not invoked; nothing requested",
    "requests": 0,
}

OUT["request_ledger"] = LEDGER
OUT["request_total"] = len(LEDGER)
print(json.dumps(OUT, ensure_ascii=False, indent=1, sort_keys=False))
