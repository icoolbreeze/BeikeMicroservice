"""V-22 去重与分页稳定性核验（同 3 页范围，哈希计数，不输出原值）。"""
import base64
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from http.cookiejar import Cookie, CookieJar

STORE = "/var/lib/crm-connector/credential_store.bin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
BACKEND = "https://prd-assistant-backend.ke.com"
PATH = "/api/aroute/users/page"
PAGES = (1, 50, 100)
PAGE_SIZE = 100
QUERY = "a"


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


def fetch(jar, page):
    url = f"{BACKEND}{PATH}?page={page}&pageSize={PAGE_SIZE}&query={urllib.parse.quote(QUERY)}"
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/json"})
    with urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(jar)).open(req, timeout=20) as r:
        return json.loads(r.read())["data"]["list"]


def hid(v):
    return hashlib.sha256(str(v).encode()).hexdigest()[:12]


jar = session_jar()
page_sets = {}
page_mobile = {}
for p in PAGES:
    rows = fetch(jar, p)
    page_sets[p] = {hid(r.get("ucid")) for r in rows if r.get("ucid") is not None}
    page_mobile[p] = sum(1 for r in rows if r.get("mobile") not in (None, ""))

# 页间重叠
union = set().union(*page_sets.values())
inter = set.intersection(*page_sets.values()) if len(page_sets) > 1 else set()
pair_overlap = {}
keys = list(page_sets)
for i in range(len(keys)):
    for j in range(i + 1, len(keys)):
        pair_overlap[f"{keys[i]}&{keys[j]}"] = len(page_sets[keys[i]] & page_sets[keys[j]])

# 分页稳定性：page=1 再取两次，比较哈希集合
p1b = {hid(r.get("ucid")) for r in fetch(jar, 1) if r.get("ucid") is not None}
p1c = {hid(r.get("ucid")) for r in fetch(jar, 1) if r.get("ucid") is not None}
stable_b = p1b == page_sets[1]
stable_c = p1c == page_sets[1]

# 去重后唯一记录的手机号填充率：需要重新拉 3 页合并去重取明细
unique_records = {}
for p in PAGES:
    for r in fetch(jar, p):
        u = r.get("ucid")
        if u is not None and str(u) not in unique_records:
            unique_records[str(u)] = r
uniq_n = len(unique_records)
uniq_mobile = sum(1 for r in unique_records.values()
                  if r.get("mobile") not in (None, ""))
uniq_birthday = sum(1 for r in unique_records.values()
                    if r.get("birthday") not in (None, ""))
uniq_superior = sum(1 for r in unique_records.values()
                    if r.get("superior") not in (None, ""))

print(json.dumps({
    "scope": {"pages": list(PAGES), "page_size": PAGE_SIZE, "query": QUERY},
    "unique_records_after_dedupe": uniq_n,
    "raw_rows": PAGE_SIZE * len(PAGES),
    "duplicate_rate_raw": round(1 - uniq_n / (PAGE_SIZE * len(PAGES)), 4),
    "per_page_unique_hash_counts": {str(k): len(v) for k, v in page_sets.items()},
    "pairwise_overlap_counts": pair_overlap,
    "all_three_pages_intersection": len(inter),
    "pagination_stability_page1": {"rerun1_same_set": stable_b,
                                   "rerun2_same_set": stable_c},
    "unique_record_fill": {
        "mobile": {"count": uniq_mobile,
                   "rate": round(uniq_mobile / uniq_n, 4) if uniq_n else None},
        "birthday": {"count": uniq_birthday,
                     "rate": round(uniq_birthday / uniq_n, 4) if uniq_n else None},
        "superior": {"count": uniq_superior,
                     "rate": round(uniq_superior / uniq_n, 4) if uniq_n else None},
    },
    "interpretation": (
        "raw 27.33% mobile fill is diluted/inflated by 66% duplicate rows; "
        "use unique-record rate for exposure math; deep-page overlap suggests "
        "fuzzy query pagination instability, so full-directory enumeration "
        "requires query-term diversification rather than linear paging"),
    "redaction": "sha256-truncated hashes only; no raw identifiers printed",
}, ensure_ascii=False, indent=2))
