# -*- coding: utf-8 -*-
"""把 endpoints.json 按 bundle / 一级路径段渲染成可读清单。"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "outputs/moma-api-mining-2026-12-10/endpoints.json"
OUTDIR = ROOT / "outputs/moma-api-mining-2026-12-10/catalog"
OUTDIR.mkdir(parents=True, exist_ok=True)

data = json.loads(SRC.read_text(encoding="utf-8"))

# 判定前端路由 vs API：路径段里出现这些前缀视为 API
API_MARK = (
    "api", "falcon", "moma_agent", "connector", "platform-api", "supabase-volc",
    "auth", "rest", "v1", "v2", "xiaomo", "cloud_vod", "ai_endpoints", "moma-data",
)

for label, rep in data.items():
    groups: dict[str, list[dict]] = defaultdict(list)
    for ep in rep["endpoints"]:
        p = ep["path"]
        segs = [s for s in p.split("/") if s]
        top = segs[0] if segs else "/"
        groups[top].append(ep)
    lines = [f"# {label} — {rep['file']}", f"端点 {rep['endpoint_count']} 个", ""]
    for top in sorted(groups):
        lines.append(f"## /{top}")
        for ep in sorted(groups[top], key=lambda e: e["path"]):
            method = ",".join(ep["methods"]) if ep["methods"] else "---"
            tpl = " [模板]" if ep["template"] else ""
            mark = ""
            segs = [s for s in ep["path"].split("/") if s]
            if any(s in API_MARK for s in segs):
                mark = " *"
            lines.append(f"- `{method:9s}` {ep['path']}{tpl}{mark}")
        lines.append("")
    (OUTDIR / f"{label}.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {label}.md ({rep['endpoint_count']})")
