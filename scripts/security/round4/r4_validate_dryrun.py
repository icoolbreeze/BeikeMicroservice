"""r4 dry-run 台账结构校验（纯离线）：确认零请求计划形态与矩阵完整性。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
d = Path(__file__).resolve().parents[3] / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round4"

for f in sorted(d.glob("r4-*-dryrun.json")):
    j = json.loads(f.read_text(encoding="utf-8"))
    meta = j["meta"]
    assert "request_ledger" not in j, f"{f.name} must not contain live ledger in dry-run"
    assert meta["mode"] == "DRY_RUN_ZERO_REQUESTS"
    plan = j.get("plan", [])
    print(f"{f.name}: plan_items={len(plan)} mode={meta['mode']}")
    if plan:
        first = plan[0]
        print("  first:", first["item"], first["method"],
              first["url"].get("host"), first["url"].get("path"))

rl = json.loads((d / "r4-ratelimit-coverage-dryrun.json").read_text(encoding="utf-8"))
cells = rl["findings"]["cells"]
print("\nratelimit cells:", len(cells))
for c in cells:
    if "status" in c:
        print(" -", c["item"], c["plane"], c["status"])
    else:
        print(" -", c["item"], c["plane"],
              "direct=", c["direct"]["status_distribution"],
              "xff=", c["xff_rotate"]["status_distribution"])

sms = json.loads((d / "r4-sms-probe-dryrun.json").read_text(encoding="utf-8"))
print("\nSMS findings keys:", sorted(sms["findings"].keys()))
idt = json.loads((d / "r4-idor-token-probe-dryrun.json").read_text(encoding="utf-8"))
print("IDT findings keys:", sorted(idt["findings"].keys()))
cas = json.loads((d / "r4-cas-probe-dryrun.json").read_text(encoding="utf-8"))
print("CAS findings keys:", sorted(cas["findings"].keys()))
print("\nVALIDATION OK")
