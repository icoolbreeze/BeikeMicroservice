#!/usr/bin/env python3
"""修正版离线汇总与 185/173 台账对账（2026-11-30 最小修正包 F/G 阶段，纯离线）。

输入（只读，绝不修改或覆盖原始证据）：
  - evidence/ 下 2026-11-29 五份 v1 证据（W1/W2-W4/W2b/W5-W6/w0_summary 旧版）；
  - evidence/run-*/ 下 2026-11-30 v2 新 run 证据（若已生成）；
  - 外部 185 行 online_coverage_tracker CSV（路径参数化）。

输出（新 run 目录，禁止覆盖）：
  - w0_summary_corrected.json：修正 105/101、22=12+10、W2b 纳入、248 方法口径、
    KE-37 归档事实、v2 实际 urlopen 计数等；
  - reconciliation_185_vs_173.json：逐主机差集（应为指定 12 个 historical_unretested）。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bypass_http_lib as hlib  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
EV = ROOT / "docs" / "ke-bypass-security-testing-2026-11-29" / "evidence"
DEFAULT_LEDGER = (Path(r"C:/Users/shipi/AI-work/ke-arch-20261127/online-coverage-2026-11-29")
                  / "online_coverage_tracker_20261129.csv")
EXPECTED_12 = {
    "aplus-im.ke.com", "databoard.lianjia.com", "hestia.lianjia.com",
    "i.nts.jiaoyi.ke.com", "jiayou.lianjia.com", "lj.lianjia.com",
    "mail.homelink.com.cn", "reds.lianjia.com", "rfq.ke.com",
    "sm.lianjia.com", "te.lianjia.com", "xss.lianjia.com",
}


def load(name: str) -> dict:
    return json.loads((EV / name).read_text(encoding="utf-8"))


def corrected_legacy_summary() -> dict:
    w1 = load("w1_exposure_sweep_2026-11-29.json")
    w2 = load("w2_w3_w4_backend_anon_2026-11-29.json")
    w2b = load("w2b_cors_confirm.json")
    w5 = load("w5_w6_intranet_anon_2026-11-29.json")
    recs = w1["records"]
    ok = [r for r in recs if r["http"].get("ok")]
    err = [r for r in recs if not r["http"].get("ok")]

    dns_cross = Counter((r["doh"]["class"], "response" if r["http"].get("ok") else "error")
                        for r in recs)
    e_rows = [r for r in recs if r["grade"] == "E"
              and r["doh"]["class"] == "public" and r["http"].get("ok")]
    e_login = [r["host"] for r in e_rows if r["http"].get("login_page")]
    e_other = [r["host"] for r in e_rows if not r["http"].get("login_page")]

    # KE-37：归档中 rule-chat 的唯一事实是证书失败，不存在 HTTP 回跳链记录
    rule_chat = [r for blob in (w2, w5) for r in blob["records"]
                 if r["host"] == "rule-chat.ttb.test.ke.com"]
    ke37_archived = [{
        "group": r["group"], "ok": r["result"].get("ok"),
        "status": r["result"].get("status"),
        "location": r["result"].get("location"),
        "error_class": r["result"].get("error_class"),
        "tls_verify_failed": r["result"].get("tls_verify_failed"),
    } for r in rule_chat]
    http_chain_evidence = any(r["result"].get("status") is not None
                              and r["result"].get("ok") for r in rule_chat)

    methods = Counter()
    for blob in (w1, w2, w5):
        methods["GET"] += blob.get("target_count", len(blob["records"])) \
            if "target_count" in blob else len(blob["records"])
    for r in w2b["records"]:
        methods[r["method"]] += 1

    return {
        "section": "legacy_2026-11-29_offline_rebuild_corrected",
        "w1_records": len(recs),
        "w2_w3_w4_records": len(w2["records"]),
        "w2b_records": len(w2b["records"]),
        "w5_w6_records": len(w5["records"]),
        "logical_primary_probes": sum(methods.values()),
        "logical_probe_methods": dict(methods),
        "logical_probe_caveat": (
            "248 为逻辑探针数；v1 采集器未禁用自动重定向，实际 urlopen 调用数"
            "（含自动跳数）未完整计入，不能称为完整实际 HTTP 请求数"),
        "dns_classes": dict(Counter(r["doh"]["class"] for r in recs)),
        "dns_http_crosstab": {f"{k[0]}|{k[1]}": v for k, v in sorted(dns_cross.items())},
        "w1_reachable": len(ok),
        "w1_failures": len(err),
        "failure_breakdown_corrected": {
            "rfc1918_error": dns_cross[("rfc1918", "error")],
            "public_error": dns_cross[("public", "error")],
            "nxdomain_error": dns_cross[("nxdomain", "error")],
        },
        "failure_correction_note": (
            "105 失败 = 101 rfc1918 + 1 public(bpm-m.ke.com) + 3 nxdomain；"
            "旧报告“与 101 个 rfc1918 完全重合”不成立"),
        "w1_error_classes": dict(Counter(r["http"].get("error_class") for r in err)),
        "w1_login_page_records": sum(1 for r in ok if r["http"].get("login_page")),
        "e_grade_total": len(e_rows),
        "e_grade_login_pages": sorted(e_login),
        "e_grade_other_html": sorted(e_other),
        "e_grade_correction_note": (
            "22 条 E 级响应 = 12 登录页 + 10 其他 HTML；旧命名 e_grade_public_shells "
            "已作废，终态归属仍受 v1 重定向缺陷影响，API 级绕过未证"),
        "ke37_archived_facts": ke37_archived,
        "ke37_http_downgrade_chain_evidence_present": http_chain_evidence,
        "ke37_status": "部分证实（仅证书失败）；302/HTTP 回跳/第三测试资产退回待证"
                       if not http_chain_evidence else "含 HTTP 证据，需人工复核",
        "legacy_redirect_chains_observed": sum(
            1 for r in recs if r["http"].get("ok")
            and len(r["http"].get("chain", [])) > 1),
        "legacy_redirect_note": (
            "v1 归档全部为单跳记录；自动重定向缺陷仅有合成复现证据，"
            "生产目标是否发生跳转须由 v2 采集器定向补采建立"),
    }


def v2_run_summaries() -> list[dict]:
    out = []
    for run_dir in sorted(EV.glob("run-*")):
        if not run_dir.is_dir():
            continue
        files = sorted(p.name for p in run_dir.glob("*.json"))
        entry: dict = {"run_id": run_dir.name, "files": files,
                       "total_urlopen_calls": 0, "records": 0,
                       "classification_counts": {}, "blocked": {},
                       "tls_diagnostic_retries": 0}
        for p in sorted(run_dir.glob("*.json")):
            try:
                blob = json.loads(p.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            if blob.get("probe") == "bypass_offline_regression":
                entry["offline_regression"] = {
                    "total": blob.get("total"), "passed": blob.get("passed_count"),
                    "failed": blob.get("failed_count")}
                continue
            for r in blob.get("records", []):
                entry["records"] += 1
                res = r.get("http") or r.get("result") or {}
                entry["total_urlopen_calls"] += res.get("urlopen_calls", 0) or 0
                if res.get("tls_diagnostic_retry"):
                    entry["tls_diagnostic_retries"] += 1
                cls = (res.get("classification") or {}).get("classification")
                if cls:
                    entry["classification_counts"][cls] = \
                        entry["classification_counts"].get(cls, 0) + 1
                if res.get("blocked_reason"):
                    entry["blocked"][res["blocked_reason"]] = \
                        entry["blocked"].get(res["blocked_reason"], 0) + 1
        out.append(entry)
    return out


def reconcile_185_173(ledger: Path) -> dict:
    w1_hosts = {r["host"] for r in load("w1_exposure_sweep_2026-11-29.json")["records"]}
    with ledger.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    ledger_hosts = {r["host"] for r in rows}
    diff = sorted(ledger_hosts - w1_hosts)
    cohort_counts = Counter(r["cohorts"] for r in rows)
    diff_rows = [
        {"host": r["host"], "name": r["name"], "cohorts": r["cohorts"],
         "direct_attempted": r["direct_attempted"],
         "direct_observation": r["direct_observation"],
         "browser_attempted": r["browser_attempted"],
         "business_permission_status": r["business_permission_status"]}
        for r in rows if r["host"] in EXPECTED_12]
    return {
        "section": "reconciliation_185_overlay_vs_173_w1",
        "ledger_rows": len(rows),
        "w1_hosts": len(w1_hosts),
        "difference_count": len(diff),
        "difference_hosts": diff,
        "difference_matches_expected_12": set(diff) == EXPECTED_12,
        "all_difference_historical_unretested": all(
            r["cohorts"] == "historical_unretested" for r in diff_rows),
        "difference_detail": diff_rows,
        "ledger_cohort_distribution": dict(cohort_counts),
        "inheritance_note": (
            "12 个差集主机继承此前补测尝试（台账 direct_attempted=True），"
            "准确表述为“未纳入本轮 173 项扫描”，不得写从未测试；"
            "原 76 个直连队列与 23 个 HIP 队列已全部尝试，不重复计为未尝试"),
        "denominator_note": "185 增量台账与 156 深扫/89 入口组/146 HTTP 主统计对象不同，禁止混用分母",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    ap.add_argument("--run-id", default=None)
    args = ap.parse_args()
    run_id = args.run_id or hlib.new_run_id()
    run_dir = EV / run_id
    summary = {
        "schema_version": "2026-11-30-corrected",
        "run_id": run_id,
        "generated_at_utc": hlib.utc_now_iso(),
        "inputs_immutable": [
            "w1_exposure_sweep_2026-11-29.json",
            "w2_w3_w4_backend_anon_2026-11-29.json", "w2b_cors_confirm.json",
            "w5_w6_intranet_anon_2026-11-29.json"],
        "legacy": corrected_legacy_summary(),
        "v2_runs": v2_run_summaries(),
        "cors_dedupe_note": (
            "KE-34 反射观察保留；Moma 同站兄弟域根因继承第六轮浏览器证据并与 KE-18 去重，"
            "新宿主（smart-mo-api/xiaobei/prd-assistant）为扩展实例，全 Origin/带凭据"
            "利用链未收口；两个合成 Origin 仅证明样本反射"),
        "cookie_note": (
            "KE-40 仅成立名称与响应头属性；三域同值/host-only/浏览器接受/活性均未证，"
            "签发来源受 v1 重定向缺陷影响，须按 v2 终态重新归属"),
        "metadata_vs_vuln_note": (
            "KE-35/36/38/41/42 保留为差分/元数据/DNS/配置/台账事实，不直接等同可利用漏洞"),
    }
    hlib.write_evidence(run_dir / "w0_summary_corrected.json", summary)
    recon = {"run_id": run_id, "generated_at_utc": hlib.utc_now_iso(),
             **reconcile_185_173(args.ledger)}
    hlib.write_evidence(run_dir / "reconciliation_185_vs_173.json", recon)
    leg = summary["legacy"]
    print(json.dumps({
        "run_id": run_id,
        "failures": leg["failure_breakdown_corrected"],
        "e_grade": [len(leg["e_grade_login_pages"]),
                    len(leg["e_grade_other_html"])],
        "logical_probes": leg["logical_primary_probes"],
        "diff12_ok": recon["difference_matches_expected_12"],
        "v2_runs": len(summary["v2_runs"])}, ensure_ascii=False, indent=2))
    return 0 if recon["difference_matches_expected_12"] \
        and recon["all_difference_historical_unretested"] else 1


if __name__ == "__main__":
    sys.exit(main())
