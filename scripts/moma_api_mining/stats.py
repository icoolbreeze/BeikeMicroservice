# -*- coding: utf-8 -*-
"""输出端点统计：一级前缀与 admin 二级前缀。"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
d = json.loads((ROOT / "outputs/moma-api-mining-2026-12-10/live-endpoints.json").read_text(encoding="utf-8"))
eps = d["endpoints"]
level1 = collections.Counter(e["path"].strip("/").split("/")[0] for e in eps)
print("LEVEL1")
for k, v in level1.most_common(50):
    print(f"{k:32s} {v}")
print("\nADMIN LEVEL2")
level2 = collections.Counter(
    e["path"].strip("/").split("/")[1]
    for e in eps if e["path"].startswith("/admin/") and len(e["path"].strip("/").split("/")) > 1
)
for k, v in level2.most_common():
    print(f"{k:42s} {v}")
