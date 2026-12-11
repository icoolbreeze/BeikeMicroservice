"""V-22 升级证据：Moma 员工目录有限抽样量化（服务器端，只读，聚合脱敏）。

授权范围：固定 3 个页码（1/50/100）、pageSize=100、query='a'，共 ≤300 条。
只输出计数/比率/长度分布/耗时/状态码；不输出任何手机号、姓名、UCID、邮箱、地址原值，
进程结束内存即释放，不写本地明细文件。
"""
import base64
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
COUNT_FIELDS = ("mobile", "email", "idCard", "birthday", "officeAddress",
                "superior", "account", "homePhone", "compPhone", "userName",
                "orgName", "ucPositionName", "locationName")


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


def get(jar, page):
    url = f"{BACKEND}{PATH}?page={page}&pageSize={PAGE_SIZE}&query={urllib.parse.quote(QUERY)}"
    t0 = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/json"})
    try:
        with urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(jar)).open(req, timeout=20) as r:
            elapsed = round(time.time() - t0, 3)
            return r.status, json.loads(r.read()), elapsed
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), round(time.time() - t0, 3)


jar = session_jar()
agg = {k: {"present": 0, "populated": 0} for k in COUNT_FIELDS}
mobile_len = Counter()
mobile_11_digit = 0
mobile_prefix_distinct = set()
ucid_seen = set()
page_reports = []
all_rows = 0
status_seen = Counter()
timings = []
total_count = None

for page in PAGES:
    st, body, elapsed = get(jar, page)
    status_seen[st] += 1
    timings.append(elapsed)
    data = body.get("data") or {}
    rows = data.get("list") or []
    if total_count is None:
        total_count = data.get("totalCount")
    page_reports.append({"page": page, "http": st, "errno": body.get("errno"),
                         "returned": len(rows), "elapsed_s": elapsed})
    for r in rows:
        all_rows += 1
        ucid = r.get("ucid")
        if ucid is not None:
            ucid_seen.add(str(ucid))  # 仅内存去重，不输出值
        for k in COUNT_FIELDS:
            if k in r:
                agg[k]["present"] += 1
                if r.get(k) not in (None, "", []):
                    agg[k]["populated"] += 1
        m = r.get("mobile")
        if m not in (None, ""):
            s = str(m)
            mobile_len[len(s)] += 1
            if len(s) == 11 and s.isdigit():
                mobile_11_digit += 1
            if len(s) >= 3:
                mobile_prefix_distinct.add(s[:3])

def rate(n):
    return round(n / all_rows, 4) if all_rows else None

result = {
    "mode": "v22_limited_sampling_aggregates_only",
    "scope": {"pages": list(PAGES), "page_size": PAGE_SIZE, "query": QUERY,
              "max_records": PAGE_SIZE * len(PAGES)},
    "totalCount_reported_by_api": total_count,
    "http_status_seen": dict(status_seen),
    "page_reports": page_reports,
    "rows_examined": all_rows,
    "unique_ucid_count_in_sample": len(ucid_seen),
    "duplicate_rows_in_sample": all_rows - len(ucid_seen),
    "field_fill": {k: {"present": v["present"], "populated": v["populated"],
                       "populated_rate": rate(v["populated"])}
                   for k, v in agg.items()},
    "mobile": {
        "populated": agg["mobile"]["populated"],
        "populated_rate": rate(agg["mobile"]["populated"]),
        "length_distribution": dict(mobile_len),
        "11_digit_count": mobile_11_digit,
        "11_digit_share_of_populated": (round(mobile_11_digit / agg["mobile"]["populated"], 4)
                                        if agg["mobile"]["populated"] else None),
        "distinct_3char_prefix_count": len(mobile_prefix_distinct),
    },
    "timing_s": {"min": min(timings), "max": max(timings),
                 "avg": round(sum(timings) / len(timings), 3)},
    "extrapolation_note": "totalCount 为 query=a 的目录总量；外推 = totalCount × 样本填充率，仅量级估算",
    "estimated_mobile_if_rate_holds": (
        int(total_count * rate(agg["mobile"]["populated"]))
        if total_count and agg["mobile"]["populated"] else None),
    "redaction": "no raw mobile/name/ucid/email/address values retained or printed",
}
print(json.dumps(result, ensure_ascii=False, indent=2))
