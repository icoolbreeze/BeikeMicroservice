#!/usr/bin/env python3
"""汇总 W1/W2-W4/W5-W6 三份证据为只读聚合视图（2026-11-29 旁路检测）。

纯离线：读取 docs/ke-bypass-security-testing-2026-11-29/evidence/ 下三份探针产物，
输出同目录 w0_summary.json（计数、分类、逐端点评级索引），不产生任何网络请求。
所有输入证据本身已按构造脱敏，本脚本只做聚合并继续丢弃任何潜在原值。
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EV = ROOT / "docs" / "ke-bypass-security-testing-2026-11-29" / "evidence"


def main() -> int:
    w1 = json.loads((EV / "w1_exposure_sweep_2026-11-29.json").read_text(encoding="utf-8"))
    w2 = json.loads((EV / "w2_w3_w4_backend_anon_2026-11-29.json").read_text(encoding="utf-8"))
    w5 = json.loads((EV / "w5_w6_intranet_anon_2026-11-29.json").read_text(encoding="utf-8"))
    recs = w1["records"]
    ok = [r for r in recs if r["http"].get("ok")]
    err = [r for r in recs if not r["http"].get("ok")]

    def host_brief(r: dict) -> dict:
        h = r["http"]
        return {
            "host": r["host"], "grade": r["grade"], "source": r["source"],
            "doh_class": r["doh"]["class"], "doh_cname": r["doh"].get("cname", []),
            "http_ok": h.get("ok", False),
            "status": h.get("final_status") if h.get("ok") else None,
            "error_class": h.get("error_class") if not h.get("ok") else None,
            "login_page": h.get("login_page") if h.get("ok") else None,
            "title": h.get("title") if h.get("ok") else None,
            "body_bytes": h.get("body_bytes") if h.get("ok") else None,
        }

    endpoint_rows = []
    for blob in (w2, w5):
        for r in blob["records"]:
            res = r["result"]
            row = {
                "group": r["group"], "host": r["host"], "path": r["path"],
                "vantage": blob["vantage"], "ok": res.get("ok", False),
                "status": res.get("status"), "error_class": res.get("error_class"),
                "tls_verify_failed": res.get("tls_verify_failed"),
                "content_type": res.get("content_type"), "body_bytes": res.get("body_bytes"),
                "json_shape": res.get("json_shape"), "snippet": res.get("snippet"),
                "html_title": res.get("html_title"), "location": res.get("location"),
                "acao": res.get("acao"), "acac": res.get("acac"),
                "www_authenticate": res.get("www_authenticate"),
            }
            if r["group"] == "W3-falcon-oracle":
                row["case"] = r.get("case")
            endpoint_rows.append(row)

    summary = {
        "generated_from": ["w1_exposure_sweep_2026-11-29.json",
                           "w2_w3_w4_backend_anon_2026-11-29.json",
                           "w5_w6_intranet_anon_2026-11-29.json"],
        "request_budget": {
            "w1_targets": len(recs), "w2_w3_w4_requests": len(w2["records"]),
            "w5_w6_requests": len(w5["records"]),
            "total_primary_http_get": len(recs) + len(w2["records"]) + len(w5["records"]),
            "method": "GET only, no cookies, no bearer tokens, no real-id enumeration",
        },
        "w1_doh_classes": dict(Counter(r["doh"]["class"] for r in recs)),
        "w1_http_error_classes": dict(Counter(r["http"].get("error_class") for r in err)),
        "w1_reachable_count": len(ok),
        "w1_login_page_count": sum(1 for r in ok if r["http"].get("login_page")),
        "w1_grade_reachability": {
            str(k): v for k, v in sorted(Counter((r["grade"], bool(r["http"].get("ok")))
                                                  for r in recs).items())
        },
        "w1_nxdomain_hosts": [r["host"] for r in recs if r["doh"]["class"] == "nxdomain"],
        "w1_e_grade_public_shells": sorted(
            r["host"] for r in recs
            if r["grade"] == "E" and r["doh"]["class"] == "public" and r["http"].get("ok")),
        "w1_reachable_hosts": [host_brief(r) for r in recs if r["http"].get("ok")],
        "w1_security_header_counts": {
            "hsts_present": sum(1 for r in ok if r["http"]["headers"].get("hsts_present")),
            "csp_present": sum(1 for r in ok if r["http"]["headers"].get("csp_present")),
            "x_frame_options_present": sum(1 for r in ok if r["http"]["headers"].get("x_frame_options")),
            "nosniff_present": sum(1 for r in ok if r["http"]["headers"].get("nosniff")),
            "acao_present_hosts": [r["host"] for r in ok if r["http"]["headers"].get("acao")],
        },
        "w1_anonymous_token_cookies": sorted({
            c["name"]
            for r in ok for c in r["http"].get("set_cookies", [])
            if "token" in c["name"].lower()
        }),
        "endpoint_results": endpoint_rows,
    }
    out = EV / "w0_summary.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"wrote": out.name, "reachable": len(ok),
                      "endpoint_rows": len(endpoint_rows)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
