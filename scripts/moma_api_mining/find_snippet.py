# -*- coding: utf-8 -*-
"""在 live-assets 中查找字面量并打印前后文（用于解析 baseURL/服务前缀）。"""
from __future__ import annotations

import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "outputs/moma-api-mining-2026-12-10/live-assets"
needle = sys.argv[1]
radius = int(sys.argv[2]) if len(sys.argv) > 2 else 300
max_hits = int(sys.argv[3]) if len(sys.argv) > 3 else 5
hits = 0
for f in sorted(ASSETS.glob("*.js")):
    t = f.read_text(encoding="utf-8", errors="replace")
    start = 0
    while True:
        i = t.find(needle, start)
        if i < 0:
            break
        s, e = max(0, i - radius), min(len(t), i + len(needle) + radius)
        print(f"\n### {f.name} @ {i}")
        print(t[s:e].replace("\n", " "))
        hits += 1
        start = i + len(needle)
        if hits >= max_hits:
            raise SystemExit
print(f"\ntotal shown={hits}")
