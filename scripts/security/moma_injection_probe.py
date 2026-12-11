"""Moma 主站 TGC→CAS 凭证注入实测（服务器端运行，stdlib，全只读，输出脱敏）。

链路：TGC → login.ke.com/login?service=prd-assistant-backend/login
     → ST → 后端 /login 种会话 → /api/user/info 验证主体
附加：ST 一次性重放验证、管理面匿名负对照、create/state 匿名探测。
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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def call(url, jar, headers=None, follow=True, timeout=15):
    handlers = [urllib.request.HTTPCookieProcessor(jar)]
    if not follow:
        handlers.append(NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers=headers or {"User-Agent": UA})
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read(), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read(), url


def jload(b):
    try:
        return json.loads(b.decode("utf-8"))
    except Exception:
        return None


def main():
    out = {"mode": "moma_cas_injection_read_only"}
    d = json.load(open(STORE))
    refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
    principal = str(d["employee_principal"])

    jar = CookieJar()
    for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid", "lianjia_ssid", "lianjia_uuid"):
        if refresh.get(n):
            seed(jar, n, refresh[n], ".ke.com")

    service = "https://prd-assistant-backend.ke.com/login"
    cas_url = "https://login.ke.com/login?service=" + urllib.parse.quote(service, safe="")

    # 第一步：CAS front-channel（不跟随，检查是否签发 ST）
    st, hdr, body, _ = call(cas_url, jar, follow=False)
    loc1 = hdr.get("Location", "")
    out["cas_hop1"] = {"http": st, "mints_st": "ticket=ST-" in loc1,
                       "location_prefix": loc1.split("ticket=")[0] if loc1 else ""}

    if "ticket=ST-" not in loc1:
        out["result"] = "TGC 未能为 Moma service 签发 ST，链路终止"
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return

    # 第二步：跟随后端回调，收集会话 cookie
    st2, hdr2, body2, final_url = call(loc1, jar, follow=True)
    cookie_names = sorted({c.name for c in jar})
    out["backend_callback"] = {"http": st2, "final_url_host":
                               urllib.parse.urlparse(final_url).netloc,
                               "jar_cookie_names": cookie_names}

    # 第三步：/api/user/info 主体验证
    st3, hdr3, body3, _ = call(BACKEND + "/api/user/info", jar)
    j = jload(body3) or {}
    data = j.get("data") if isinstance(j, dict) else None
    out["user_info"] = {
        "http": st3, "errno": j.get("errno") if isinstance(j, dict) else None,
        "errmsg": j.get("errmsg") if isinstance(j, dict) else None,
        "data_fields": sorted(data.keys()) if isinstance(data, dict) else None,
        "principal_match": (
            str(data.get("ucid") or data.get("id") or "") == principal
            if isinstance(data, dict) else False),
    }

    # 第四步：ST 一次性重放（安全控制验证）
    st4, hdr4, body4, _ = call(loc1, CookieJar(), follow=False)
    out["st_replay_control"] = {"http": st4,
                                "location_prefix": (hdr4.get("Location", "") or "")[:120],
                                "body_shape": (jload(body4) or
                                               {"non_json_len": len(body4)})}

    # 第五步：管理面/敏感端点匿名负对照（全新空 jar）
    anon = CookieJar()
    negatives = {}
    for path in ("/api/admin/users/search?page=1&page_size=1",
                 "/api/admin/chat-api-ratelimit",
                 "/api/platform-api/iam-credential",
                 "/api/user/api-keys",
                 "/api/chats?page=1&page_size=1",
                 "/api/user/personal-bootstrap"):
        c, h, b, _ = call(BACKEND + path, anon,
                          headers={"User-Agent": UA, "Accept": "application/json"})
        jj = jload(b)
        negatives[path] = {"http": c,
                           "errno": jj.get("errno") if isinstance(jj, dict) else None,
                           "data_empty": jj.get("data") in (None, [], {})
                           if isinstance(jj, dict) else None}
    out["anonymous_negative_controls"] = negatives

    # 第六步：create/state 匿名探测（登录前本应可调，观察返回结构是否泄露配置）
    req = urllib.request.Request(
        BACKEND + "/api/user/auth/create/state",
        data=json.dumps({"productType": "PRD_INTERNAL"}).encode(),
        headers={"User-Agent": UA, "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            jj = jload(r.read())
            out["anon_create_state"] = {"http": r.status,
                                        "keys": sorted(jj.keys()) if isinstance(jj, dict) else None,
                                        "data_keys": sorted(jj.get("data", {}).keys())
                                        if isinstance(jj, dict) and isinstance(jj.get("data"), dict)
                                        else None}
    except urllib.error.HTTPError as e:
        out["anon_create_state"] = {"http": e.code, "body": jload(e.read())}

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
