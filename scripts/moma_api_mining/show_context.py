# -*- coding: utf-8 -*-
"""按路径子串打印 live-endpoints.json 中保留的调用上下文。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "outputs/moma-api-mining-2026-12-10/live-endpoints.json"
needle = sys.argv[1] if len(sys.argv) > 1 else ""
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 12
exact = needle.startswith("=")
if exact:
    needle = needle[1:]
eps = json.loads(DATA.read_text(encoding="utf-8"))["endpoints"]
n = 0
for e in eps:
    if (e["path"] != needle) if exact else (needle not in e["path"]):
        continue
    print(f"\n### {','.join(e['methods']) or '-'} {e['path']}  hits={e['hits']}")
    for c in e["contexts"][:3]:
        print(f"  [{c['file']}] {c['text']}")
    n += 1
    if n >= limit:
        break
