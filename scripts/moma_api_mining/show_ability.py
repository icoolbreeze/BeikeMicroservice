# -*- coding: utf-8 -*-
"""按名称/提供方/路径过滤网关能力，打印功能与真实上游 URL（去 query）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
d = json.loads((ROOT / "outputs/moma-api-mining-2026-12-10/gateway-abilities-raw.json").read_text(encoding="utf-8"))
needle = sys.argv[1] if len(sys.argv) > 1 else ""
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 20
n = 0
for r in d["abilities"]:
    blob = " ".join(str(r.get(k) or "") for k in ("abilityName", "description", "providerCode", "group", "path", "apiUrl"))
    if needle and needle.lower() not in blob.lower():
        continue
    print(f"\n### {r.get('abilityName')}  [{r.get('providerCode')} / {r.get('group')}]")
    print(f"  {r.get('method')} {r.get('path')}")
    print(f"  upstream: {r.get('apiUrl')}")
    if r.get("description"):
        print(f"  desc: {r['description'][:240]}")
    if r.get("input_fields"):
        print(f"  in: {', '.join(r['input_fields'][:25])}")
    if r.get("output_fields"):
        print(f"  out: {', '.join(r['output_fields'][:25])}")
    n += 1
    if n >= limit:
        break
print(f"\nshown={n}")
