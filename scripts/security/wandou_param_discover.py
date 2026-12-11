"""提取豌豆关键端点的请求参数上下文（静态分析，无凭证）。"""
import re
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
js = urllib.request.urlopen(urllib.request.Request(
    "https://s1.ljcdn.com/wanou-pc/js/index-CafIwfTF.js",
    headers={"User-Agent": UA}), timeout=25).read().decode("utf-8", "replace")

targets = ["/api/v1/uc/users/search", "/api/v1/uc/users/page-search",
           "/api/v1/uc/users/batch", "/api/v1/uc/org/search",
           "/api/v3/notes/list", "/api/v2/notes/detail-v2/",
           "/api/v2/notes/houses/history", "/api/v3/aschat/sessions",
           "/api/v2/notes/statistics", "/api/v2/knowledge-bases/permissions/"]
for t in targets:
    print("=" * 12, t)
    for m in list(re.finditer(re.escape(t), js))[:2]:
        p = m.start()
        print(js[max(0, p - 260):p + 200].replace("\n", " "))
        print("-" * 40)
