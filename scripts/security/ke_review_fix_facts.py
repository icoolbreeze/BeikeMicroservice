"""审核修正取证（只读）：verify_token 分类、Cookie 属性矩阵、带会话 CORS 复测。"""
import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import Cookie, CookieJar

STORE = "/var/lib/crm-connector/credential_store.bin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
OUT = {}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def seed(jar, name, value, domain):
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def call(url, headers=None, jar=None, data=None, method="GET", timeout=12):
    handlers = []
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    handlers.append(NoRedirect())
    req = urllib.request.Request(url, method=method, data=data,
                                 headers=headers or {"User-Agent": UA})
    try:
        with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as r:
            multi = {}
            for k, v in r.headers.items():
                multi.setdefault(k, []).append(v)
            return r.status, dict(r.headers), r.read(65536), multi
    except urllib.error.HTTPError as e:
        multi = {}
        for k, v in (e.headers or {}).items():
            multi.setdefault(k, []).append(v)
        return e.code, dict(e.headers or {}), e.read(65536), multi
    except Exception as e:
        return None, {}, str(type(e).__name__).encode(), {}


def attrs_of(raw):
    parts = raw.split(";")
    name = parts[0].split("=")[0].strip()
    flags = {}
    for p in parts[1:]:
        p = p.strip()
        if "=" in p:
            k, v = p.split("=", 1)
            k = k.strip().lower()
            if k in ("samesite", "path", "domain", "max-age", "expires"):
                flags[k] = v.strip()[:40]
        else:
            k = p.strip().lower()
            if k in ("secure", "httponly"):
                flags[k] = True
    return name, flags


d = json.load(open(STORE))
refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
material = json.loads(base64.b64decode(d["credential_material_b64"]))


def cas_jar():
    jar = CookieJar()
    for n in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
              "lianjia_ssid", "lianjia_uuid"):
        if refresh.get(n):
            seed(jar, n, refresh[n], ".ke.com")
    return jar


# ---------- A. verify_token 分类 ----------
for tag, base in (("prod", "https://prd-assistant-backend.ke.com"),
                  ("staging", "http://prd-assistant-backend.ttb.test.ke.com")):
    for btag, body in (("empty", b"{}"),
                       ("garbage", json.dumps({"token": "garbage_probe"}).encode())):
        st, h, b, _ = call(base + "/api/auth/verify_token", method="POST",
                           data=body,
                           headers={"User-Agent": UA,
                                    "Content-Type": "application/json"})
        try:
            jj = json.loads(b)
            OUT[f"verify_token_{tag}_{btag}"] = {
                "http": st, "errno": jj.get("errno"),
                "detail": str(jj.get("detail") or jj.get("errmsg"))[:90]}
        except Exception:
            OUT[f"verify_token_{tag}_{btag}"] = {
                "http": st, "non_json_len": len(b)}

# ---------- B. Cookie 属性矩阵 ----------
cookie_matrix = {}


def walk_collect(start_url, jar, hops=6):
    cur = start_url
    hosts = []
    for _ in range(hops):
        st, h, b, multi = call(cur, jar=jar)
        hosts.append(urllib.parse.urlsplit(cur).netloc)
        for raw in (multi.get("Set-Cookie") or []):
            name, flags = attrs_of(raw)
            if name:
                cookie_matrix.setdefault(name, {}).update(flags)
        loc = h.get("Location", "")
        if not loc:
            break
        cur = urllib.parse.urljoin(cur, loc)
    return hosts


svc_lease = "https://lease-pz.link.lianjia.com/login?gotoURL=%252F"
jar1 = cas_jar()
st, h, b, _ = call("https://login.ke.com/login?service=" +
                   urllib.parse.quote(svc_lease, safe=""), jar=jar1)
loc = h.get("Location", "")
if loc:
    OUT["lease_chain_hosts"] = walk_collect(loc, jar1)

jar2 = cas_jar()
st, h, b, _ = call("https://login.ke.com/login?service=" +
                   urllib.parse.quote("https://house.link.lianjia.com/shiro-cas", safe=""),
                   jar=jar2)
loc = h.get("Location", "")
if loc:
    OUT["house_chain_hosts"] = walk_collect(loc, jar2)

jar3 = cas_jar()
st, h, b, _ = call("https://login.ke.com/login?service=" +
                   urllib.parse.quote("https://prd-assistant-backend.ke.com/login", safe=""),
                   jar=jar3)
loc = h.get("Location", "")
if loc:
    OUT["moma_chain_hosts"] = walk_collect(loc, jar3)

OUT["cookie_attribute_matrix"] = cookie_matrix

# ---------- C. 带会话 CORS 复测 ----------
def cors_probe(url, jar=None, headers=None):
    hh = {"User-Agent": UA, "Origin": "https://evil.example",
          "x-requested-with": "XMLHttpRequest", "Accept": "application/json"}
    if headers:
        hh.update(headers)
    st, h, b, _ = call(url, jar=jar, headers=hh)
    try:
        jj = json.loads(b)
        body_note = {"code": jj.get("code") or jj.get("errno")}
    except Exception:
        body_note = {"non_json_len": len(b)}
    return {"http": st,
            "acao": h.get("Access-Control-Allow-Origin", ""),
            "acac": h.get("Access-Control-Allow-Credentials", ""),
            "vary": h.get("Vary", ""),
            "body": body_note}


mjar = CookieJar()
for n, v in material.items():
    seed(mjar, n, v, ".link.lianjia.com")

OUT["cors_house_with_session"] = cors_probe(
    "https://house.link.lianjia.com/search/searchQueryNew?currentPage=1&pageSize=1",
    jar=mjar, headers={"lianjia_curworkcity": "510100"})
OUT["cors_lease_with_session"] = cors_probe(
    "https://lease-pz.link.lianjia.com/api/houseList/search/pc/list"
    "?pageIndex=1&pageSize=1&relationRange=1&sceneCode=puzu_mix_list_pc&clientOsType=3",
    jar=mjar, headers={"house_current_work_citycode": "510100"})
OUT["cors_trusteeship_with_session"] = cors_probe(
    "https://trusteeship.link.lianjia.com/", jar=mjar)
OUT["cors_moma_with_session"] = cors_probe(
    "https://prd-assistant-backend.ke.com/api/user/info", jar=jar3)
OUT["cors_wandou_with_token"] = cors_probe(
    "https://wandou.ke.com/api/v1/users/me",
    headers={"Authorization": "Bearer " + material["puzu_lease_token"],
             "X-Wandou-Client-Id": "wandou-pc"})

print(json.dumps(OUT, ensure_ascii=False, indent=1))
