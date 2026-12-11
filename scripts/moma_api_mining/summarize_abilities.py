# -*- coding: utf-8 -*-
"""汇总 gateway-abilities-raw.json：去重、提供方/分组分布、样例、专家绑定。"""
from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
p = ROOT / "outputs/moma-api-mining-2026-12-10/gateway-abilities-raw.json"
d = json.loads(p.read_text(encoding="utf-8"))
rows = d["abilities"]
print(f"raw rows={len(rows)}")
seen = set()
uniq = []
for r in rows:
    key = r.get("abilityCode") or f"{r.get('method')} {r.get('path')} {r.get('providerCode')}"
    if key in seen:
        continue
    seen.add(key)
    uniq.append(r)
print(f"unique={len(uniq)}")
print("abilityCode missing:", sum(1 for r in uniq if not r.get("abilityCode")))

print("\nPROVIDERS")
for k, v in collections.Counter((r.get("providerName") or r.get("providerCode") or "?") for r in uniq).most_common(40):
    print(f"{k:40s} {v}")
print("\nGROUPS")
for k, v in collections.Counter(str(r.get("group") or "?") for r in uniq).most_common(40):
    print(f"{k:40s} {v}")
print("\nMETHODS")
print(collections.Counter(str(r.get("method")) for r in uniq))
print("\nSTATES")
print(collections.Counter(str(r.get("state")) for r in uniq))

print("\nSAMPLE ROWS")
for r in uniq[:25]:
    print(f"- [{r.get('providerName')}/{r.get('group')}] {r.get('method')} {r.get('path')} :: {r.get('abilityName')}")

print("\nEXPERT CONNECTORS")
for e in d.get("expert_connectors", []):
    print(f"\n## {e['expert_name']}")
    print(json.dumps(e, ensure_ascii=False)[:3000])
