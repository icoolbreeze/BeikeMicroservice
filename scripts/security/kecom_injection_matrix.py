"""ke.com 三系统凭证注入总矩阵（服务器端运行，stdlib，全只读，输出脱敏 JSON）。

覆盖：
  A. 凭证盘点（名称/长度，无值）
  B. 豌豆 wandou：负对照、Bearer 注入、客户端标识校验、受众隔离、无 IP/设备绑定证据
  C. CAS：TGC 为 Moma service 签发 ST、ST 一次性重放
  D. Moma：回调种会话、主体一致性、sudo 状态、管理面 RBAC、匿名负对照
"""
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
WANDOU = "https://wandou.ke.com"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def call(url, jar=None, headers=None, data=None, follow=True, timeout=15):
    jar = jar if jar is not None else CookieJar()
    handlers = [urllib.request.HTTPCookieProcessor(jar)]
    if not follow:
        handlers.append(NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, data=data, headers=headers or {"User-Agent": UA})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


def j(b):
    try:
        return json.loads(b.decode("utf-8"))
    except Exception:
        return None


def main():
    out = {"date": "2026-11-20", "mode": "live_credential_injection_matrix",
           "redaction": "no token/cookie/id values; states/codes/field names only"}
    d = json.load(open(STORE))
    material = json.loads(base64.b64decode(d["credential_material_b64"]))
    refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
    principal = str(d["employee_principal"])
    puzu = material["puzu_lease_token"]
    out["inventory"] = {
        "principal_len": len(principal),
        "material_cookie_names": sorted(material.keys()),
        "refresh_cookie_names": sorted(refresh.keys()),
        "puzu_token_prefix": puzu[:2], "puzu_token_len": len(puzu),
        "tgc_len": len(refresh.get("TGC", "")),
    }

    # ---------- B. 豌豆 ----------
    wh = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
          "X-Wandou-Client-Id": "wandou-pc", "Origin": WANDOU,
          "Referer": WANDOU + "/chat"}
    w = {}
    s, h, b = call(WANDOU + "/api/v1/users/me", headers=wh, follow=False)
    w["neg_no_token"] = {"http": s, "redirects_to_login": s in (301, 302)}
    s, h, b = call(WANDOU + "/api/v1/users/me",
                   headers={**wh, "Authorization": "Bearer invalid_probe_000"})
    jj = j(b) or {}
    w["neg_garbage_token"] = {"http": s, "code": jj.get("code")}
    s, h, b = call(WANDOU + "/api/v1/users/me",
                   headers={**wh, "Authorization": "Bearer " + puzu})
    jj = j(b) or {}
    data = jj.get("data") or {}
    w["inject_users_me"] = {"http": s, "code": jj.get("code"),
                            "success": jj.get("success"),
                            "fields": sorted(data.keys()),
                            "principal_match": str(data.get("ucid")) == principal}
    s, h, b = call(WANDOU + "/api/v1/users/me",
                   headers={**{k: v for k, v in wh.items()
                               if k != "X-Wandou-Client-Id"},
                            "Authorization": "Bearer " + puzu})
    w["inject_without_client_id_header"] = {"http": s, "code": (j(b) or {}).get("code")}
    s, h, b = call(WANDOU + "/api/v2/notes/customers/search",
                   headers={**wh, "Authorization": "Bearer " + puzu,
                            "Content-Type": "application/json"},
                   data=json.dumps({"pageNo": 1, "pageSize": 1}).encode())
    jj = j(b) or {}
    rows = (jj.get("data") or {}).get("customers") or []
    w["inject_customers_search"] = {"http": s, "code": jj.get("code"),
                                    "row_fields": sorted(rows[0].keys()) if rows else []}
    s, h, b = call(WANDOU + "/api/v2/house/resource/default/search"
                           "?query=%E5%8D%8E%E6%B6%A6&page=1&size=1",
                   headers={**wh, "Authorization": "Bearer " + puzu})
    jj = j(b) or {}
    lst = (jj.get("data") or {}).get("list") or []
    w["inject_house_search"] = {"http": s, "code": jj.get("code"),
                                "total": (jj.get("data") or {}).get("total"),
                                "row_fields": sorted(lst[0].keys()) if lst else []}
    s, h, b = call(BACKEND + "/api/user/info",
                   headers={"User-Agent": UA, "Authorization": "Bearer " + puzu})
    jj = j(b) or {}
    w["audience_puzu_to_moma_backend"] = {"http": s, "errno": jj.get("errno"),
                                          "rejected": jj.get("errno") == 401}
    w["no_ip_device_binding_evidence"] = (
        "token minted on employee workstation accepted from cloud server IP, "
        "no device fingerprint header supplied")
    out["wandou"] = w

    # ---------- C+D. CAS + Moma ----------
    jar = CookieJar()
    for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
              "lianjia_ssid", "lianjia_uuid"):
        if refresh.get(n):
            seed(jar, n, refresh[n], ".ke.com")
    cas_url = "https://login.ke.com/login?service=" + urllib.parse.quote(
        "https://prd-assistant-backend.ke.com/login", safe="")
    s, h, b = call(cas_url, jar=jar, follow=False)
    loc = h.get("Location", "")
    st_issued = "ticket=ST-" in loc
    out["cas"] = {"tgc_mints_st_for_moma_service": st_issued, "http": s}
    if st_issued:
        s, h2, b = call(loc, jar=jar, follow=True)
        names = sorted({c.name for c in jar})
        out["moma_callback"] = {"http": s, "session_cookies": names,
                                "has_session_token": "prd-assistant-token-prod" in names}
        s, h, b = call(BACKEND + "/api/user/info", jar=jar)
        jj = j(b) or {}
        ui = ((jj.get("data") or {}).get("user_info") or {})
        out["moma_user_info"] = {
            "http": s, "errno": jj.get("errno"),
            "is_authenticated": (jj.get("data") or {}).get("is_authenticated"),
            "principal_match": str(ui.get("ucid")) == principal,
            "profile_fields": sorted(ui.keys()),
            "sudo_active": ui.get("sudo_active"),
        }
        # ST 重放
        s, h, b = call(loc, jar=CookieJar(), follow=False)
        jj = j(b) or {}
        out["cas_st_replay"] = {"http": s,
                                "rejected_invalid_ticket":
                                isinstance(jj, dict) and "INVALID_TICKET" in
                                json.dumps(jj, ensure_ascii=False)}
        # 员工会话打管理面
        rbac = {}
        for p in ("/api/admin/users/search?page=1&page_size=1",
                  "/api/admin/token-quota-approvals/stats",
                  "/api/platform-api/categories",
                  "/api/user/api-keys"):
            s, h, b = call(BACKEND + p, jar=jar)
            jj = j(b)
            rbac[p] = {"http": s,
                       "errno": jj.get("errno") if isinstance(jj, dict) else None,
                       "data_empty": (jj.get("data") in (None, [], {}))
                       if isinstance(jj, dict) else None}
        out["moma_rbac_employee_session"] = rbac
    # 匿名负对照
    neg = {}
    for p in ("/api/user/info", "/api/chats?page=1&page_size=1",
              "/api/admin/users/search?page=1&page_size=1"):
        s, h, b = call(BACKEND + p, jar=CookieJar())
        jj = j(b) or {}
        neg[p] = {"http": s, "errno": jj.get("errno"),
                  "data_empty": jj.get("data") in (None, [], {})}
    out["moma_anonymous_controls"] = neg

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
