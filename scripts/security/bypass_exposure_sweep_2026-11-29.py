#!/usr/bin/env python3
"""W1 企业生态旁路安全检测：匿名暴露面普查（v2，2026-11-30 最小修正包）。

v2 修复（回应 09 独立复核 REV-01/02/06/10）：
  - 禁用 urllib 默认自动重定向，统一走 bypass_http_lib.safe_request：
    逐跳审查 Location、拦截 logout/signout/logoff 与跨企业后缀跳转、循环/限跳保护，
    终态头/Cookie/分类只归属于实际最终响应主机；
  - URLError.reason 包装的证书异常正确分类，严格校验失败后仅做一次显式诊断重试并计数；
  - 响应七分类，JSON 解析不依赖 Content-Type，业务码字段白名单，不保存响应前缀/凭证/PII；
  - 每次运行带唯一 run_id，证据文件禁止覆盖。

两个数据源合并目标主机（156 浏览器深扫 + 17 HTTP 快筛退出），每主机：
  1. 公共 DoH 判定公网 DNS 暴露分类（只记分类与 CNAME 名称，绝不记录 IP 原值）；
  2. 无 Cookie/凭据匿名 GET，人工逐跳记录。
红线：纯 GET；不发送业务 Cookie/Bearer；不跟随 logout；不枚举真实 ID。仅依赖标准库。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime
import json
import random
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bypass_http_lib as hlib  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "docs" / "ke-ecosystem-architecture-2026-11-27" / "final_ecosystem_dataset.json"
EVIDENCE_DIR = ROOT / "docs" / "ke-bypass-security-testing-2026-11-29" / "evidence"
DOH_ENDPOINTS = ("https://1.1.1.1/dns-query", "https://8.8.8.8/resolve")
RESOLVER_LABELS = {"1.1.1.1": "cloudflare-doh", "8.8.8.8": "google-doh"}


def load_targets() -> list[dict]:
    d = json.loads(DATASET.read_text(encoding="utf-8"))
    targets: dict[str, dict] = {}
    for s in d["deep_profiled_sites"]:
        targets[s["host"]] = {
            "host": s["host"], "name": s.get("name", ""), "grade": s.get("grade"),
            "entry_url": s.get("entry_url") or f"https://{s['host']}/",
            "source": "deep_profiled",
            "dataset_verdict": s.get("final_access_verdict"),
            "dataset_network": s.get("network_observation_status"),
            "direct_tested": bool(s.get("direct_tested")),
        }
    for s in d["screened_out_p1p2"]:
        h = s["host"]
        targets.setdefault(h, {
            "host": h, "name": s.get("name", ""), "grade": "screen_out",
            "entry_url": s.get("entry_url") or f"https://{h}/",
            "source": "screened_out",
            "dataset_verdict": s.get("screen_verdict"),
            "dataset_network": None, "direct_tested": False,
        })
    return sorted(targets.values(), key=lambda x: x["host"])


def classify_ip(ip: str) -> str:
    try:
        socket.inet_aton(ip)
    except OSError:
        return "non_ip"
    if ip.startswith(("10.", "192.168.")) or re.match(r"^172\.(1[6-9]|2\d|3[01])\.", ip):
        return "rfc1918"
    if ip.startswith(("127.", "169.254.", "100.64.")):
        return "special"
    return "public"


def doh_lookup(host: str) -> dict:
    last_err = "no_resolver"
    for base in DOH_ENDPOINTS:
        q = urllib.parse.urlencode({"name": host, "type": "A"})
        req = urllib.request.Request(
            f"{base}?{q}",
            headers={"accept": "application/dns-json", "user-agent": hlib.UA})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                msg = json.load(r)
        except Exception as e:  # noqa: BLE001 - 记录错误类别后尝试下一解析器
            last_err = type(e).__name__
            continue
        status = msg.get("Status")
        resolver_label = RESOLVER_LABELS.get(urllib.parse.urlparse(base).hostname,
                                             "doh-resolver")
        if status == 3:
            return {"class": "nxdomain", "cname": [], "resolver": resolver_label}
        answers = msg.get("Answer") or []
        a_recs = [a["data"] for a in answers if a.get("type") == 1]
        cnames = [a["data"].rstrip(".") for a in answers if a.get("type") == 5]
        if not a_recs:
            return {"class": "no_answer", "cname": cnames, "resolver": resolver_label}
        classes = sorted({classify_ip(ip) for ip in a_recs})
        label = "rfc1918" if classes == ["rfc1918"] else (
            "mixed_private_public" if "rfc1918" in classes and "public" in classes else
            classes[0] if len(classes) == 1 else "mixed")
        return {"class": label, "cname": cnames, "resolver": resolver_label}
    return {"class": "error:" + last_err, "cname": [], "resolver": None}


def probe(t: dict, run_id: str, do_doh: bool) -> dict:
    doh = doh_lookup(t["host"]) if do_doh else {"class": "skipped_reuse_archived",
                                                "cname": [], "resolver": None}
    time.sleep(random.uniform(0.2, 0.6))
    fetch = hlib.safe_request(
        t["entry_url"], run_id=run_id,
        attempt_id=f"w1-{t['host'].replace('.', '-')}")
    time.sleep(random.uniform(0.3, 0.9))
    return {**t, "doh": doh, "http": fetch.to_dict(),
            "checked_at_utc": hlib.utc_now_iso()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--limit", type=int, default=0, help="只取前 N 个目标（冒烟用）")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--skip-doh", action="store_true", help="复用归档 DoH 分类，不重发 DoH")
    ap.add_argument("--hosts", default="", help="逗号分隔的定向主机清单（H 阶段补采用）")
    args = ap.parse_args()
    run_id = args.run_id or hlib.new_run_id()
    targets = load_targets()
    if args.hosts:
        wanted = {h.strip() for h in args.hosts.split(",") if h.strip()}
        targets = [t for t in targets if t["host"] in wanted]
    if args.limit:
        targets = targets[: args.limit]
    records = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(probe, t, run_id, not args.skip_doh): t["host"]
                for t in targets}
        for i, f in enumerate(concurrent.futures.as_completed(futs), 1):
            rec = f.result()
            records.append(rec)
            h = rec["http"]
            print(f"[{i}/{len(targets)}] {rec['host']} doh={rec['doh']['class']} "
                  f"http={'ERR:' + str(h.get('error_class')) if not h.get('ok') else h.get('final_status')}",
                  file=sys.stderr, flush=True)
    records.sort(key=lambda x: x["host"])
    payload = {
        "probe": "bypass_exposure_sweep_w1",
        "schema_version": "2026-11-30-v2-safe-redirect",
        "run_id": run_id,
        "generated_at_utc": hlib.utc_now_iso(),
        "vantage": "workstation_egress_anonymous_no_cookies",
        "target_count": len(records),
        "collector_fixes": ["no_auto_redirect", "hop_by_hop_review", "logout_block",
                            "wrapped_tls_classification", "diagnostic_retry_counted",
                            "seven_way_classification", "field_allowlist"],
        "records": records,
    }
    out = args.out or (EVIDENCE_DIR / run_id / "w1_exposure_sweep.json")
    hlib.write_evidence(out, payload)
    print(f"wrote {out} ({len(records)} records, run_id={run_id})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
