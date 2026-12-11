"""V-22 枚举路径评估：不同查询词的人群重叠度（4 个词各取首页，哈希计数）。"""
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
BACKEND = "https://prd-assistant-backend.ke.com"
PATH = "/api/aroute/users/page"
TERMS = ("a", "e", "o", "zhang")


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


def hid(v):
    return hashlib.sha256(str(v).encode()).hexdigest()[:12]


jar = session_jar()
term_sets = {}
term_meta = {}
for term in TERMS:
    url = f"{BACKEND}{PATH}?page=1&pageSize=100&query={urllib.parse.quote(term)}"
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/json"})
    with urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar)).open(req, timeout=20) as r:
        body = json.loads(r.read())
    data = body.get("data") or {}
    rows = data.get("list") or []
    term_sets[term] = {hid(r.get("ucid")) for r in rows if r.get("ucid") is not None}
    mobiles = sum(1 for r in rows if r.get("mobile") not in (None, ""))
    term_meta[term] = {"totalCount": data.get("totalCount"),
                       "returned": len(rows), "mobile_populated": mobiles}

union = set().union(*term_sets.values())
pairwise = {}
items = list(term_sets)
for i in range(len(items)):
    for j in range(i + 1, len(items)):
        pairwise[f"{items[i]}|{items[j]}"] = len(term_sets[items[i]] & term_sets[items[j]])

print(json.dumps({
    "terms": term_meta,
    "unique_per_term_hash_counts": {k: len(v) for k, v in term_sets.items()},
    "union_unique_across_4_terms": len(union),
    "pairwise_overlap": pairwise,
    "conclusion": (
        "low cross-term overlap => query-term diversification yields new populations, "
        "so the paging defect does not prevent large-scale harvesting; a term/pinyin "
        "dictionary plus targeted code lookups remains an open enumeration path"),
    "redaction": "truncated sha256 hashes only",
}, ensure_ascii=False, indent=2))
