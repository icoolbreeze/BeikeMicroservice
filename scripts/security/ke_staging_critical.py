"""staging 高危端点复核 + 生产对应面（只读/空体探测，脱敏）。"""
import json
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
OUT = {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def call(base, path, method="GET", data=None, timeout=12):
    req = urllib.request.Request(base + path, method=method, data=data,
                                 headers={"User-Agent": UA,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as r:
            return r.status, r.read(16384)
    except urllib.error.HTTPError as e:
        return e.code, e.read(16384)
    except Exception as e:
        return None, f"{type(e).__name__}".encode()


def envelope(st, b):
    try:
        j = json.loads(b)
        return {"http": st, "errno": j.get("errno"),
                "msg": (j.get("errmsg") or "")[:60],
                "data_type": type(j.get("data")).__name__}
    except Exception:
        return {"http": st, "non_json_len": len(b),
                "prefix": b[:50].decode("utf-8", "replace")}


S = "http://prd-assistant-backend.ttb.test.ke.com"
P = "https://prd-assistant-backend.ke.com"

# 1. 公开/上传类端点（名字即风险）
critical = [
    "/api/upload/upload_only_public",
    "/api/upload/upload_only",
    "/api/public/moma-tool-hub-registration",
    "/api/cache/auth",
    "/api/cache/redis",
    "/api/wechat/access-token",
    "/api/open/supabase",
    "/api/auth/verify_token",
]
res = {}
for p in critical:
    st, b = call(S, p)
    res["staging " + p] = envelope(st, b)
    # 空体 POST（若 GET 为 405/422，说明方法存在）
    if "GET" not in p.upper() or True:
        st2, b2 = call(S, p, method="POST", data=b"{}")
        res["staging POST " + p] = envelope(st2, b2)
OUT["critical_endpoints_staging"] = res

# 2. 生产环境对应端点是否存在（staging 独有 or 生产也有）
prod = {}
for p in critical:
    st, b = call(P, p)
    prod[p] = envelope(st, b)
OUT["critical_endpoints_prod"] = prod

# 3. 生产环境目录 PII 端点在 staging 的形态（对照 KE-01）
st, b = call(S, "/api/aroute/users/page?page=1&pageSize=2&query=1")
OUT["staging_aroute_users"] = envelope(st, b)

# 4. prd-assistant-web staging（前端壳）与其 JS 资产
W = "http://prd-assistant-web.ttb.test.ke.com"
try:
    with urllib.request.urlopen(urllib.request.Request(
            W + "/", headers={"User-Agent": UA}), timeout=10) as r:
        html = r.read(131072).decode("utf-8", "replace")
    import re
    scripts = re.findall(r"""src=["']([^"']+\.js[^"']*)["']""", html)[:10]
    OUT["prd_assistant_web_staging"] = {
        "http": 200, "len": len(html), "scripts": scripts,
        "has_login_hint": "login" in html.lower() or "sso" in html.lower()}
except Exception as e:
    OUT["prd_assistant_web_staging"] = {"error": type(e).__name__}

print(json.dumps(OUT, ensure_ascii=False, indent=1))
