"""三期 P1-4：两个独立应用 bundle 的 Cookie 写入静态比对（不落任何值）。"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from ke_round3_lib import EVIDENCE_DIR, ROOT, ProbeClient  # noqa: F401  (viewpoint 常量复用)

FILES = {
    "appA_copy": ROOT / "outputs/moma-api-surface-2026-11-23/moma-copy-index.js",
    "appB_ship": ROOT / "outputs/moma-r3-surface-2026-11-24/ship-index-sC9Sp2aO.js",
}


def main() -> int:
    rows = {}
    for tag, path in FILES.items():
        text = path.read_text(encoding="utf-8", errors="replace")
        cookie_writes = sorted(set(m.group(0) for m in re.finditer(
            r'document\.cookie=`[^`]{0,220}`', text)))
        sess_const = sorted(set(m.group(0) for m in re.finditer(
            r'const \w+="ke_sess_bak",\w+=[^,;]{0,40}', text)))
        rows[tag] = {
            "document_cookie_writes": cookie_writes,
            "ke_sess_bak_lifetime_consts": sess_const,
            "has_prd_assistant_token_ref": "prd-assistant-token" in text,
            "csp_refs": len(re.findall(r"Content-Security-Policy", text)),
            "dompurify": text.count("DOMPurify"),
        }
    out = {
        "meta": {
            "evidence_file": "r3-cookie-static-2026-11-24.json",
            "module": "round3-P14-cookie-static",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "network_requests": 0,
            "redaction": "static code markers only; no runtime values",
        },
        "findings": rows,
    }
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    p = EVIDENCE_DIR / "r3-cookie-static-2026-11-24.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
