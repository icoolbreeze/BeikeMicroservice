"""枚举豌豆前端 bundle 中的 API 路径与身份参数（服务器端，只读，不携带凭证拉静态资源）。"""
import re
import urllib.request
from urllib.parse import urljoin

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
BASE = "https://wandou.ke.com"


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


html = fetch(BASE + "/chat")
print("html_len", len(html))
assets = sorted(set(re.findall(r"""["'](/assets/[^"']+\.js[^"']*)["']""", html)))
if not assets:
    assets = sorted(set(re.findall(r"""src=["']([^"']+\.js[^"']*)["']""", html)))
print("js_assets:", assets[:20])

api_pat = re.compile(r"""["'`](/(?:api|gateway)/[A-Za-z0-9_./\-{}$:]{2,100})["'`]""")
all_apis = set()
for a in assets[:25]:
    url = urljoin(BASE, a)
    try:
        js = fetch(url)
    except Exception as exc:  # noqa: BLE001
        print("fail", url, exc)
        continue
    hits = sorted(set(api_pat.findall(js)))
    if hits:
        print("===", a, "len", len(js), "apis", len(hits))
        for h in hits:
            all_apis.add(h)
            print("  ", h)

# 身份参数关键词扫描
id_kw = re.compile(r"(ucid|managerUcId|userId|customerId|noteId|agentId|ownerId|employeeId)", re.I)
print("=== identity-bearing APIs:")
for api in sorted(all_apis):
    if id_kw.search(api):
        print("  *", api)
print("total_api_count", len(all_apis))
