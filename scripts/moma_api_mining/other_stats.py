# -*- coding: utf-8 -*-
import collections
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
p = Path("docs/moma-api-catalog-2026-12-10/catalog-data.json")
d = json.loads(p.read_text(encoding="utf-8"))
c = collections.Counter()
samples = collections.defaultdict(list)
for r in d["endpoints"]:
    if r["domain"].startswith("其他"):
        seg = r["path"].strip("/").split("/")[0]
        c[seg] += 1
        if len(samples[seg]) < 4:
            samples[seg].append(r["path"])
for k, v in c.most_common(60):
    print(f"{k:30s} {v:4d}  e.g. {samples[k]}")
