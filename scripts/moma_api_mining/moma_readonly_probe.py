# -*- coding: utf-8 -*-
"""Moma 主站只读 API 抽验（在 beike-server 上运行）。

凭证：从项目现有 DPAPI/明文保护存储读入内存，仅取 TGC 刷新材料。
输出：只含 HTTP 状态、业务码、字段名、列表条数与应用/专家名称；
     不输出 Cookie、token、ticket、UCID、聊天标题或业务原文。
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import Cookie, CookieJar
from pathlib import Path

sys.path.insert(0, "/opt/crm-connector/current")
from app.infrastructure.windows_dpapi_credential_store import (  # noqa: E402
    WindowsDpapiCredentialStore,
)

BACKEND = "https://prd-assistant-backend.ke.com"
LOGIN = "https://login.ke.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
ALLOWED = {"login.ke.com", "prd-assistant-backend.ke.com", "moma.ke.com"}
STORE = "/var/lib/crm-connector/credential_store.bin"

# (label, path, collect_config_names)
TARGETS = [
    ("user_info", "/api/user/info", False),
    ("personal_bootstrap", "/api/user/homepage/personal-bootstrap", True),
    ("public_bootstrap", "/api/public/homepage/bootstrap", True),
    ("public_config", "/api/public/homepage/config", True),
    ("my_apps", "/api/tab-display/my-apps", True),
    ("mine_entries", "/api/tab-display/mine-entries", True),
    ("tab_access", "/api/tab-display/access", False),
    ("tab_options", "/api/tab-display/tab-options", True),
    ("tab_types", "/api/tab-display/tab-types", True),
    ("experts", "/api/experts?page=1&page_size=20", True),
    ("experts_accessible", "/api/experts/accessible?page=1&page_size=20&sort_by=hot", True),
    ("experts_tags", "/api/experts/tags", True),
    ("experts_recent", "/api/experts/recent", True),
    ("connectors", "/api/connector/list", True),
    ("announcement_latest", "/api/announcements/latest", False),
    ("design_domains", "/api/design/domains", True),
    ("design_templates", "/api/design/templates?page=1&page_size=10", True),
    ("user_api_services", "/api/user/api-services", True),
    ("gateway_abilities", "/api/gateway/ability/browse", True),
    ("platform_categories", "/api/platform-api/categories", True),
    ("skill_installed", "/api/skill-hub/api/v1/user-skill/installed/list", True),
    ("skill_square", "/api/skill-hub/api/v1/skill-square/list?page=1&page_size=10", True),
    ("storage_personal", "/api/storage/api/v1/spaces/personal/list", True),
    ("cron_jobs", "/api/cron/jobs", True),
    ("messages_unread", "/api/messages/unread-summary", False),
    ("recent_artifacts", "/api/recent-artifacts", False),
    ("ai_sessions", "/api/ai-analysis/sessions?page=1&page_size=5", False),
    ("chats_history", "/api/chats?page=1&page_size=5", False),
    ("user_config", "/api/user/config", False),
    ("points", "/api/user/points/balance", False),
    ("models", "/api/v1/switchable-models/user", True),
    ("watermark", "/api/moma_agent/message-ext-files/watermark-default-text", False),
    ("disclaimer", "/api/space-expert-disclaimer", False),
    ("access_assistant", "/api/user/assistant-access", False),
    ("access_ai_analysis", "/api/user/ai-analysis-access", False),
    ("access_collab", "/api/user/collab-access", False),
]

NAME_KEYS = {
    "name", "title", "app_name", "expert_name", "tag_name", "category_name",
    "connector_name", "skill_name", "space_name", "template_name", "display_name_zh",
}
ID_KEYS = {"app_id", "expert_id", "connector_id", "skill_id", "code", "app_code", "key"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def build_opener(jar):
    return urllib.request.build_opener(
        NoRedirect(), urllib.request.HTTPCookieProcessor(jar)
    )


def call(opener, url, jar, method="GET", max_bytes=2_000_000):
    req = urllib.request.Request(
        url, method=method,
        headers={"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                 "Referer": "https://moma.ke.com/nchat"},
    )
    try:
        with opener.open(req, timeout=25) as r:
            jar.extract_cookies(r, req)
            return r.status, r.headers, r.read(max_bytes)
    except urllib.error.HTTPError as e:
        try:
            jar.extract_cookies(e, req)
        except Exception:
            pass
        return e.code, e.headers or {}, e.read(max_bytes)
    except Exception as e:  # noqa: BLE001
        return None, {"X-Error": type(e).__name__}, b""


def login(jar, refresh):
    for name, value in refresh.items():
        if not value:
            continue
        jar.set_cookie(Cookie(
            0, name, value, None, False, ".ke.com", True, True, "/", True, True,
            None, False, None, None, {}, False))
    opener = build_opener(jar)
    current = LOGIN + "/login?service=" + urllib.parse.quote(BACKEND + "/login", safe="")
    hops = []
    for _ in range(8):
        host = urllib.parse.urlsplit(current).netloc
        if host not in ALLOWED:
            return False, {"reason": "host_not_allowed", "host": host, "hops": hops}
        status, headers, _ = call(opener, current, jar)
        hops.append({"host": host, "http": status})
        loc = headers.get("Location") if hasattr(headers, "get") else None
        if not loc:
            break
        current = urllib.parse.urljoin(current, loc)
    names = {c.name for c in jar}
    return "prd-assistant-token-prod" in names, {"hops": hops, "session_cookie": "prd-assistant-token-prod" in names}


def find_lists(obj, path="data", depth=0):
    if depth > 5:
        return
    if isinstance(obj, list):
        yield path, obj
        if obj and isinstance(obj[0], (dict, list)):
            yield from find_lists(obj[0], path + "[0]", depth + 1)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (list, dict)):
                yield from find_lists(v, f"{path}.{k}", depth + 1)


def summarize(body, collect_names):
    out = {}
    try:
        j = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return {"json": False, "body_len": len(body)}
    if isinstance(j, dict):
        for k in ("code", "errno", "success", "errcode"):
            if k in j:
                out[k] = j[k]
        data = j.get("data", j)
        out["top_keys"] = sorted(j.keys())[:20]
        if isinstance(data, dict):
            out["data_keys"] = sorted(data.keys())[:40]
            for tk in ("total", "count", "total_count", "totalCount", "page", "page_size"):
                if tk in data and isinstance(data[tk], (int, float, str)):
                    out[tk] = data[tk]
        lists = []
        for p, arr in find_lists(data):
            if not arr:
                continue
            item = arr[0]
            row = {"path": p, "len": len(arr)}
            if isinstance(item, dict):
                row["item_keys"] = sorted(item.keys())[:40]
                if collect_names:
                    samples = []
                    for it in arr[:20]:
                        if not isinstance(it, dict):
                            continue
                        sample = {}
                        for k in NAME_KEYS:
                            v = it.get(k)
                            if isinstance(v, str) and v.strip():
                                sample[k] = v.strip()[:80]
                        for k in ID_KEYS:
                            v = it.get(k)
                            if isinstance(v, (str, int)) and str(v).strip():
                                sample[k] = str(v)[:80]
                        if sample:
                            samples.append(sample)
                    if samples:
                        row["samples"] = samples
            lists.append(row)
        out["lists"] = lists[:12]
    elif isinstance(j, list):
        out["root_list_len"] = len(j)
    return out


def main():
    store = WindowsDpapiCredentialStore(STORE)
    cred = store.load_active()
    if cred is None:
        print(json.dumps({"error": "no_active_credential"}))
        return
    refresh = json.loads((cred.refresh_material or b"{}").decode("utf-8", "replace"))
    jar = CookieJar()
    ok, detail = login(jar, refresh)
    result = {"login_ok": ok, "login": detail, "targets": []}
    if not ok:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    opener = build_opener(jar)
    for label, path, collect in TARGETS:
        t0 = time.time()
        status, headers, body = call(opener, BACKEND + path, jar)
        item = {
            "label": label, "method": "GET", "path": path.split("?", 1)[0],
            "query_params": sorted(urllib.parse.parse_qs(urllib.parse.urlsplit(BACKEND + path).query)),
            "http": status, "content_type": (headers.get("Content-Type") if hasattr(headers, "get") else None),
            "body_len": len(body), "duration_ms": int((time.time() - t0) * 1000),
        }
        item.update(summarize(body, collect))
        result["targets"].append(item)
        print(f"{label:24s} http={status} len={len(body)}")
    Path("/tmp/moma_readonly_probe_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("saved /tmp/moma_readonly_probe_result.json")


if __name__ == "__main__":
    main()
