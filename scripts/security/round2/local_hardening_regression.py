"""模块五自建配套环境本地加固回归（只读本机配置与监听面，不触网、不读票据值）。"""
from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round2" / "round2-local-hardening-2026-11-23.json"


def main() -> int:
    facts: dict[str, object] = {}

    # 1. 本地凭证库状态（不读取任何值）
    stores = [
        ROOT / "services" / "crm_connector" / "run" / "credential_store.bin",
        Path("/var/lib/crm-connector/credential_store.bin"),
    ]
    facts["credential_stores"] = [
        {"path": str(p), "exists": p.exists(), "size": p.stat().st_size if p.exists() else 0}
        for p in stores
    ]

    # 2. Chromium Cookie 库仅验证容器格式（DPAPI 加密，不解析值）
    cookie_db = ROOT / "run" / "pw-profile" / "Default" / "Network" / "Cookies"
    cookie_fact = {"path": str(cookie_db.relative_to(ROOT)), "exists": cookie_db.exists()}
    if cookie_db.exists():
        with cookie_db.open("rb") as fh:
            cookie_fact["header"] = fh.read(16).decode("latin1", "replace").rstrip("\x00")
        cookie_fact["storage"] = "Chromium SQLite cookie store (Windows DPAPI-encrypted values)"
    facts["browser_cookie_store"] = cookie_fact

    # 3. authd 默认监听地址（源码事实）
    cli = ROOT / "services" / "crm_connector" / "app" / "authd" / "cli.py"
    text = cli.read_text(encoding="utf-8")
    facts["authd_default_bind"] = {
        "loopback_default": 'host or "127.0.0.1"' in text,
        "port_default": 8021,
    }

    # 4. 当前监听 TCP（仅进程名/地址，不读内容）
    listeners: list[dict[str, str]] = []
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True,
                             text=True, timeout=20).stdout
        for line in out.splitlines():
            if "LISTENING" in line:
                parts = line.split()
                if len(parts) >= 4:
                    listeners.append({"local": parts[1], "pid": parts[-1]})
    except Exception as exc:  # noqa: BLE001
        facts["netstat_error"] = type(exc).__name__
    # 只保留非环回绑定（潜在外曝面），环回监听单独计数
    facts["tcp_listeners"] = {
        "total": len(listeners),
        "non_loopback": [l for l in listeners if not l["local"].startswith("127.0.0.1")][:25],
        "loopback_count": sum(1 for l in listeners if l["local"].startswith("127.0.0.1")),
    }

    # 5. 当前生效配置中的非环回明文 HTTP
    import re
    offenders = []
    for rel in (".env", ".mcp.json", "docker-compose.yml", ".env.example"):
        p = ROOT / rel
        if not p.exists():
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            for m in re.finditer(r"http://[a-zA-Z0-9.-]+", line):
                host = m.group(0).split("://", 1)[1]
                if not host.startswith(("127.0.0.1", "localhost")):
                    offenders.append({"file": rel, "line": n, "host": host})
    facts["non_loopback_plaintext_http_in_active_config"] = offenders

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"meta": {"date": "2026-11-23", "mode": "local read-only regression",
                                        "network_requests": 0},
                               "facts": facts}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(OUT)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
