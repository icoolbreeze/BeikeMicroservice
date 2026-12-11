# -*- coding: utf-8 -*-
"""在 moma.ke.com 同源网关上验证独立服务前缀（只读 GET）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, "/tmp")
sys.path.insert(0, "/opt/crm-connector/current")
import moma_readonly_probe as base  # noqa: E402

HOSTS = ["https://moma.ke.com"]
PATHS = [
    "/api/user/info",
    "/storage/api/v1/file/count",
    "/storage/api/v1/spaces/personal/list",
    "/storage/api/v1/file/sug-file?key=a",
    "/web/project/list",
    "/api/web/project/list",
    "/skill-hub/api/v1/user-skill/installed/list",
    "/api/moma-data/teams/my-teams",
    "/api/home-hint/list",
    "/api/scheduled-tasks",
]


def main():
    cred = base.WindowsDpapiCredentialStore(base.STORE).load_active()
    refresh = json.loads((cred.refresh_material or b"{}").decode("utf-8", "replace"))
    jar = base.CookieJar()
    ok, detail = base.login(jar, refresh)
    if not ok:
        print(json.dumps({"login_ok": False, "login": detail}))
        return
    opener = base.build_opener(jar)
    out = []
    for host in HOSTS:
        for path in PATHS:
            status, headers, body = base.call(opener, host + path, jar)
            row = {"url_host": host, "path": path.split("?", 1)[0], "http": status,
                   "body_len": len(body)}
            row.update(base.summarize(body, False))
            out.append(row)
            print(f"{status} len={len(body):7d} {host}{path.split('?')[0]} keys={row.get('data_keys')}")
    Path("/tmp/moma_probe_hosts.json").write_text(
        json.dumps({"login_ok": True, "targets": out}, ensure_ascii=False, indent=2),
        encoding="utf-8")


if __name__ == "__main__":
    main()
