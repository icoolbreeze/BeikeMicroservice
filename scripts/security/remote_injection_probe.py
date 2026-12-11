"""在 beike-server 上运行的 ke.com 凭证注入探测（stdlib only，全只读，输出脱敏）。

不输出任何 token/cookie/编号原值；仅状态码、业务码、字段名、长度、主体一致性布尔。
"""
import base64
import json
import sys
import urllib.error
import urllib.request
from http.cookiejar import Cookie, CookieJar

STORE = "/var/lib/crm-connector/credential_store.bin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def req(url, headers=None, data=None, jar=None, follow=True, timeout=12):
    handlers = []
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    if not follow:
        handlers.append(NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    r = urllib.request.Request(url, headers=headers or {}, data=data)
    try:
        resp = opener.open(r, timeout=timeout)
        body = resp.read()
        return resp.status, dict(resp.headers), body
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


def as_json(body):
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        return {"_non_json_len": len(body)}


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(
        version=0, name=name, value=value, port=None, port_specified=False,
        domain=domain, domain_specified=True, domain_initial_dot=domain.startswith("."),
        path="/", path_specified=True, secure=True, expires=None, discard=False,
        comment=None, comment_url=None, rest={}, rfc2109=False))


def main():
    out = {"mode": "remote_credential_injection_read_only"}
    d = json.load(open(STORE))
    material = json.loads(base64.b64decode(d["credential_material_b64"]))
    refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
    principal = str(d["employee_principal"])
    out["principal_len"] = len(principal)
    out["cookie_names"] = sorted(material.keys())
    out["refresh_names"] = sorted(refresh.keys())
    puzu = material["puzu_lease_token"]

    base_h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
              "X-Wandou-Client-Id": "wandou-pc",
              "Origin": "https://wandou.ke.com", "Referer": "https://wandou.ke.com/chat"}

    w = {}
    # 负对照 1：无 token
    st, hdr, body = req("https://wandou.ke.com/api/v1/users/me", base_h, follow=False)
    w["neg_no_token"] = {"http": st, "location_present": bool(hdr.get("Location"))}
    # 负对照 2：垃圾 token
    st, hdr, body = req("https://wandou.ke.com/api/v1/users/me",
                        {**base_h, "Authorization": "Bearer invalid_probe_000"})
    w["neg_garbage"] = {"http": st, "body": as_json(body)}
    # 正对照：注入 puzu
    st, hdr, body = req("https://wandou.ke.com/api/v1/users/me",
                        {**base_h, "Authorization": "Bearer " + puzu})
    j = as_json(body)
    w["inject_users_me"] = {
        "http": st, "success": j.get("success"), "code": j.get("code"),
        "data_fields": sorted(j["data"].keys()) if isinstance(j.get("data"), dict) else [],
        "ucid_matches_principal": str(j.get("data", {}).get("ucid", "")) == principal
        if isinstance(j.get("data"), dict) else False,
    }
    # 客户端标识是否被强校验：去掉 X-Wandou-Client-Id
    h2 = {k: v for k, v in base_h.items() if k != "X-Wandou-Client-Id"}
    st, hdr, body = req("https://wandou.ke.com/api/v1/users/me",
                        {**h2, "Authorization": "Bearer " + puzu})
    w["inject_without_client_id"] = {"http": st, "body_code": as_json(body).get("code")
                                     if isinstance(as_json(body), dict) else None}
    # 业务只读：客源
    st, hdr, body = req(
        "https://wandou.ke.com/api/v2/notes/customers/search",
        {**base_h, "Authorization": "Bearer " + puzu, "Content-Type": "application/json"},
        data=json.dumps({"pageNo": 1, "pageSize": 1}).encode())
    j = as_json(body)
    rows = j.get("data", {}).get("customers", []) if isinstance(j.get("data"), dict) else []
    w["inject_customers"] = {"http": st, "code": j.get("code"),
                             "total": j.get("data", {}).get("totalCount")
                             if isinstance(j.get("data"), dict) else None,
                             "row_fields": sorted(rows[0].keys()) if rows else []}
    # 业务只读：房源检索
    st, hdr, body = req(
        "https://wandou.ke.com/api/v2/house/resource/default/search?query=%E5%8D%8E%E6%B6%A6&page=1&size=1",
        {**base_h, "Authorization": "Bearer " + puzu})
    j = as_json(body)
    lst = j.get("data", {}).get("list", []) if isinstance(j.get("data"), dict) else []
    w["inject_house_search"] = {"http": st, "code": j.get("code"),
                                "total": j.get("data", {}).get("total")
                                if isinstance(j.get("data"), dict) else None,
                                "row_fields": sorted(lst[0].keys()) if lst else []}
    # 单条 batch 回查（用刚返回的编号，证明对象级不按维护人隔离）
    if lst:
        code = lst[0].get("housedelCode")
        st, hdr, body = req(
            "https://wandou.ke.com/api/v2/house/resource/batch",
            {**base_h, "Authorization": "Bearer " + puzu,
             "Content-Type": "application/json"},
            data=json.dumps({"housedelCodes": [code],
                             "businessResourceType": lst[0].get("businessResourceType", 0)}).encode())
        j2 = as_json(body)
        arr = j2.get("data") if isinstance(j2, dict) else None
        w["inject_house_batch_any_city_code"] = {
            "http": st, "code": j2.get("code") if isinstance(j2, dict) else None,
            "returned_rows": len(arr) if isinstance(arr, list) else 0}
    # 受众混淆：puzu 打 Moma 主站
    st, hdr, body = req("https://prd-assistant-backend.ke.com/api/user/info",
                        {"Authorization": "Bearer " + puzu, "User-Agent": UA})
    w["audience_puzu_to_moma"] = {"http": st, "body": as_json(body)}
    out["wandou"] = w

    # ---- CAS TGC 活性 ----
    jar = CookieJar()
    for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid", "lianjia_ssid"):
        if refresh.get(n):
            seed(jar, n, refresh[n], ".ke.com")
    svc = "https://lease-pz.link.lianjia.com/login?gotoURL=%252F"
    import urllib.parse
    st, hdr, body = req("https://login.ke.com/login?service=" +
                        urllib.parse.quote(svc, safe=""),
                        {"User-Agent": UA}, jar=jar, follow=False)
    loc = hdr.get("Location", "")
    out["cas_tgc"] = {"http": st, "mints_st": "ticket=ST-" in loc,
                      "to_login": ("ticket=" not in loc and loc != ""),
                      "location_shape": loc.split("ticket=")[0] if loc else ""}

    # ---- Moma 完整 CAS 链 ----
    m = {}
    st, hdr, body = req("https://moma.ke.com/nchat", {"User-Agent": UA}, follow=False)
    m["entry_status"] = st
    m["entry_location_shape"] = (hdr.get("Location", "") or "").split("ticket=")[0][:160]
    # 若入口直接给 login.ke.com service，则用 TGC 走 CAS
    loc0 = hdr.get("Location", "")
    if "login.ke.com" in loc0:
        st, hdr, body = req(loc0, {"User-Agent": UA}, jar=jar, follow=False)
        loc1 = hdr.get("Location", "")
        m["cas_mints_st_for_moma"] = "ticket=ST-" in loc1
        if loc1:
            # 跟随 Moma 回调（独立 jar 继承 TGC），收集 Set-Cookie 名称
            st2, h22, b2 = req(loc1, {"User-Agent": UA}, jar=jar, follow=True)
            names = [c.name for c in jar]
            m["callback_final_http"] = st2
            m["jar_cookie_names_after_callback"] = sorted(set(names))
            st3, h3, b3 = req("https://prd-assistant-backend.ke.com/api/user/info",
                              {"User-Agent": UA}, jar=jar)
            jj = as_json(b3)
            m["user_info"] = {
                "http": st3,
                "errno": jj.get("errno") if isinstance(jj, dict) else None,
                "data_fields": sorted(jj["data"].keys())
                if isinstance(jj.get("data"), dict) and jj.get("data") else
                (None if jj.get("data") in (None, {}) else "nonempty"),
            }
    out["moma"] = m

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
