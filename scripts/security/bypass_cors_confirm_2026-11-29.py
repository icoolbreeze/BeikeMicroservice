#!/usr/bin/env python3
"""W2b CORS 反射确认（v2，2026-11-30）：第二个合成 Origin + 预检差分，证据落盘。

v2 修复：统一走 bypass_http_lib.safe_request（禁自动重定向、包装 TLS 分类、
七分类、字段白名单）；不再保存响应体片段，仅留 body_bytes 与分类；
反射 Origin 为本脚本自带的合成值，不属于敏感数据。纯 GET/OPTIONS、无 Cookie。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bypass_http_lib as hlib  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = ROOT / "docs" / "ke-bypass-security-testing-2026-11-29" / "evidence"
ORIGIN = "https://evil-example.test"
TARGETS = [
    ("OPTIONS", "https://prd-assistant-backend.ke.com/api/user/info"),
    ("GET", "https://prd-assistant-backend.ke.com/api/user/info"),
    ("OPTIONS", "https://xiaobei.ke.com/web/loginUser/checkUserLogin"),
    ("GET", "https://smart-mo-api.ke.com/api/browser-extensions/current"),
]


def fire(run_id: str, case_id: str, method: str, url: str) -> dict:
    headers = {"Origin": ORIGIN}
    if method == "OPTIONS":
        headers["Access-Control-Request-Method"] = "GET"
    res = hlib.safe_request(
        url, run_id=run_id, attempt_id=case_id, method=method, headers=headers)
    d = res.to_dict()
    meta = d.get("headers") or {}
    cors_headers = None
    # 终态响应头已在采集层过白名单；ACAO/ACAC 为合成 Origin 反射，可安全保留
    if meta.get("acao") is not None:
        cors_headers = {
            "access-control-allow-origin": meta["acao"],
            "access-control-allow-credentials": meta["acac"],
        }
    return {
        "status": d.get("final_status"),
        "cors_headers": cors_headers,
        "origin_reflected": meta.get("acao") == ORIGIN if meta else False,
        "body_bytes": d.get("body_bytes"),
        "classification": (d.get("classification") or {}).get("classification"),
        "authz_signal": (d.get("classification") or {}).get("authz_signal"),
        "blocked_reason": d.get("blocked_reason"),
        "chain": d.get("chain"),
        "ok": d.get("ok"),
        "error_class": d.get("error_class"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--run-id", default=None)
    args = ap.parse_args()
    run_id = args.run_id or hlib.new_run_id()
    records = []
    for i, (method, url) in enumerate(TARGETS):
        rec = {"method": method, "url": url, "origin_sent": ORIGIN,
               "result": fire(run_id, f"w2b-{i}-{method.lower()}", method, url),
               "checked_at_utc": hlib.utc_now_iso()}
        records.append(rec)
        print(method, url, rec["result"]["status"], rec["result"]["cors_headers"],
              file=sys.stderr, flush=True)
    payload = {"probe": "w2b_cors_origin_reflection_confirm",
               "schema_version": "2026-11-30-v2-safe-redirect",
               "run_id": run_id,
               "generated_at_utc": hlib.utc_now_iso(),
               "vantage": "workstation_egress_anonymous_no_cookies",
               "records": records}
    out = args.out or (EVIDENCE_DIR / run_id / "w2b_cors_confirm.json")
    hlib.write_evidence(out, payload)
    print(f"wrote {out} (run_id={run_id})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
