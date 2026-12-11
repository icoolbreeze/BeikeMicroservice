"""staging OpenAPI 全量测绘 + smart-mo staging API 面（只读，脱敏）。"""
import json
import re
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
OUT = {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def fetch(url, method="GET", data=None, timeout=20):
    req = urllib.request.Request(url, method=method, data=data,
                                 headers={"User-Agent": UA})
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as r:
            return r.status, r.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as e:
        return e.code, e.read(65536)
    except Exception as e:
        return None, f"{type(e).__name__}".encode()


# 1. staging 后端全量 openapi
st, b = fetch("http://prd-assistant-backend.ttb.test.ke.com/openapi.json")
try:
    spec = json.loads(b)
    paths = {}
    for p, ops in (spec.get("paths") or {}).items():
        paths[p] = sorted(m.upper() for m in ops if m in
                          ("get", "post", "put", "delete", "patch"))
    # 按前缀分组统计
    groups = {}
    for p, m in paths.items():
        seg = p.strip("/").split("/")
        key = "/" + "/".join(seg[:3]) if len(seg) >= 3 else p
        groups.setdefault(key, {"count": 0, "methods": set()})
        groups[key]["count"] += 1
        groups[key]["methods"].update(m for mm in m for m in [mm])
    OUT["staging_openapi"] = {
        "fetch": st, "bytes": len(b),
        "title": (spec.get("info") or {}).get("title"),
        "total_paths": len(paths),
        "total_endpoints": sum(len(m) for m in paths.values()),
        "groups": {k: {"count": v["count"], "methods": sorted(v["methods"])}
                   for k, v in sorted(groups.items())},
        "servers": spec.get("servers"),
        "security_schemes": sorted(((spec.get("components") or {})
                                    .get("securitySchemes") or {}).keys()),
        "sample_post_paths": [p for p, m in paths.items() if "POST" in m][:30],
    }
except Exception as e:
    OUT["staging_openapi"] = {"error": f"{type(e).__name__}", "bytes": len(b)}

# 2. staging 关键端点鉴权门复查（空体 POST，只看 errno）
gates = {}
if isinstance(OUT.get("staging_openapi"), dict):
    for p in OUT["staging_openapi"].get("sample_post_paths", [])[:8]:
        st2, b2 = fetch("http://prd-assistant-backend.ttb.test.ke.com" + p,
                        method="POST", data=b"{}")
        try:
            jj = json.loads(b2)
            gates[p] = {"http": st2, "errno": jj.get("errno"),
                        "msg": (jj.get("errmsg") or "")[:40]}
        except Exception:
            gates[p] = {"http": st2, "non_json": True}
OUT["staging_post_gates"] = gates

# 3. smart-mo staging：找 API 前缀（页面是 SPA 壳，扫常见路径）
sm = {}
for path in ("/api/user/info", "/xiaomo-user/api/user/info",
             "/api/health", "/health", "/docs", "/openapi.json"):
    st3, b3 = fetch("http://smart-mo.ttb.test.ke.com" + path)
    try:
        jj = json.loads(b3)
        sm[path] = {"http": st3, "keys": sorted(jj.keys())[:8]
                    if isinstance(jj, dict) else "list"}
    except Exception:
        sm[path] = {"http": st3, "prefix": b3[:60].decode("utf-8", "replace")}
OUT["smart_mo_staging"] = sm

# 4. beta.ttb.test.ke.com 重试（之前 http null）
beta = {}
for scheme in ("http", "https"):
    for port in ("", ":5000", ":8000"):
        u = f"{scheme}://beta.ttb.test.ke.com{port}/"
        st4, b4 = fetch(u, timeout=6)
        beta[u] = st4
OUT["beta_ports"] = beta

# 5. staging 域名再扩展（同一部署习惯）
extra = {}
for h in ("moma-web.ttb.test.ke.com", "prd-assistant-web.ttb.test.ke.com",
          "gateway.ttb.test.ke.com", "api.ttb.test.ke.com",
          "auth.ttb.test.ke.com", "sso.ttb.test.ke.com"):
    try:
        __import__("socket").getaddrinfo(h, 80)
        st5, _ = fetch(f"http://{h}/", timeout=6)
        extra[h] = {"resolves": True, "http": st5}
    except __import__("socket").gaierror:
        extra[h] = {"resolves": False}
    except Exception as e:
        extra[h] = {"resolves": True, "http": None, "err": type(e).__name__}
OUT["extra_staging_dns"] = extra

print(json.dumps(OUT, ensure_ascii=False, indent=1))
