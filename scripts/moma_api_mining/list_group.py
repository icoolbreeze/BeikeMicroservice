# -*- coding: utf-8 -*-
"""列出指定一级前缀下的归一化端点。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "outputs/moma-api-mining-2026-12-10/live-endpoints.json"
prefix = sys.argv[1].strip("/")
show_ctx = len(sys.argv) > 2 and sys.argv[2] == "ctx"
eps = json.loads(DATA.read_text(encoding="utf-8"))["endpoints"]
rows = [e for e in eps if e["path"].strip("/").split("/")[0] == prefix]
print(f"### /{prefix} ({len(rows)})")
for e in rows:
    methods = ",".join(e["methods"]) or "-"
    print(f"{methods:14s} {e['path']}")
    if show_ctx:
        for c in e["contexts"][:1]:
            print(f"    {c['text'][:230]}")
