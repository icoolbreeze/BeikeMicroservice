# -*- coding: utf-8 -*-
"""第二轮：独立前缀与新发现服务的只读 GET 验证。"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, "/tmp")
sys.path.insert(0, "/opt/crm-connector/current")
import moma_readonly_probe as base  # noqa: E402

TARGETS = [
    ("/skill-hub/api/v1/user-skill/installed/list", True),
    ("/skill-hub/api/v1/skill-square/list?page=1&page_size=10", True),
    ("/storage/api/v1/spaces/personal/list", True),
    ("/storage/api/v1/file/count", False),
    ("/api/web/project/list", True),
    ("/web/project/list", True),
    ("/api/moma-data/teams/my-teams", True),
    ("/moma-data/teams/my-teams", True),
    ("/api/home-hint/list", True),
    ("/home-hint/list", True),
    ("/api/app-subscriptions", True),
    ("/app-subscriptions", True),
    ("/api/scheduled-tasks", True),
    ("/api/scheduled-tasks/list", True),
    ("/api/creator/works", True),
    ("/api/creator/invitations", True),
    ("/api/voices", True),
    ("/api/wps/file/list", False),
    ("/api/ai-analysis/sessions?page=1&page_size=5", False),
    ("/api/admin/experts?page=1&page_size=5", True),
    ("/api/admin/connectors", True),
    ("/api/offline/queue-stat", False),
    ("/api/data-security/scan-overview", False),
]


def main():
    store = base.WindowsDpapiCredentialStore(base.STORE)
    cred = store.load_active()
    refresh = json.loads((cred.refresh_material or b"{}").decode("utf-8", "replace"))
    jar = base.CookieJar()
    ok, detail = base.login(jar, refresh)
    if not ok:
        print(json.dumps({"login_ok": False, "login": detail}))
        return
    opener = base.build_opener(jar)
    result = {"login_ok": True, "targets": []}
    for path, collect in TARGETS:
        t0 = time.time()
        status, headers, body = base.call(opener, base.BACKEND + path, jar)
        item = {"path": path.split("?", 1)[0], "http": status,
                "body_len": len(body), "duration_ms": int((time.time() - t0) * 1000)}
        item.update(base.summarize(body, collect))
        result["targets"].append(item)
        print(f"{status} len={len(body):7d} {path}")
    Path("/tmp/moma_readonly_probe_extra.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
