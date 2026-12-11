"""三期补充：Expert 相关 API 匿名门快速判定（零参数写操作，仅 GET/零匹配）。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from ke_round3_lib import EVIDENCE_DIR, EXPERT_UUID, MOMA_BACKEND, ProbeClient

VIEWPOINT = "office-workstation (viewpoint B; round3 expert/preview anonymous gates)"


def main() -> int:
    cli = ProbeClient(VIEWPOINT)
    targets = [
        ("P15-expert-candidates-anon", "GET",
         f"{MOMA_BACKEND}/api/experts/{EXPERT_UUID}/api-service-candidates?keyword="),
        ("P15-expert-grants-anon-2", "GET",
         f"{MOMA_BACKEND}/api/experts/{EXPERT_UUID}/api-services"),
        ("P15-user-experts-anon", "GET",
         f"{MOMA_BACKEND}/api/user/api-services/{EXPERT_UUID}/experts"),
        ("P15-experts-list-anon", "GET", f"{MOMA_BACKEND}/api/experts"),
    ]
    rows = []
    for item, method, url in targets:
        rec = cli.request(item, method, url)
        rows.append({"item": item, "http": rec.get("http"),
                     "errno": rec.get("biz_errno"), "code": rec.get("biz_code"),
                     "msg": rec.get("text_message") or rec.get("text_msg"),
                     "body_len": rec.get("body_len"), "data_shape": rec.get("data_shape")})
    out = {
        "meta": {
            "evidence_file": "r3-expert-gate-2026-11-24.json",
            "module": "round3-P15-expert-gates",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": VIEWPOINT,
            "redaction": "status/business-code/shapes/lengths only; no token, cookie or raw value",
            "request_total": len(cli.ledger), "retry_policy": "single attempt per item",
        },
        "findings": {"expert_anon_gates": rows}, "request_ledger": cli.ledger,
    }
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE_DIR / "r3-expert-gate-2026-11-24.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"evidence": str(path), "rows": rows}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
