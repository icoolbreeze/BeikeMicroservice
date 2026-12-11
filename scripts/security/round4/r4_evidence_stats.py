"""r4 全证据库量化统计（0 网络请求）：429/限流头观测、请求量、管理面 Redis 键。

输出 docs/.../evidence/round4/r4-evidence-stats.json，作为「限流生产生效状态」结论的量化底座。
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EVID = ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence"
OUT = EVID / "round4" / "r4-evidence-stats.json"

RATE_HEADERS = ("retry-after", "x-ratelimit", "x-rate-limit", "ratelimit-limit",
                "ratelimit-remaining", "x-ratelimit-limit", "x-ratelimit-remaining",
                "x-ratelimit-reset", "ratelimit-reset")


def walk_ledger(node, sink):
    if isinstance(node, dict):
        if "item" in node and ("http" in node or "transport_error" in node):
            sink.append(node)
        for v in node.values():
            walk_ledger(v, sink)
    elif isinstance(node, list):
        for v in node:
            walk_ledger(v, sink)


def main() -> None:
    records: list[dict] = []
    files = [f for f in sorted(EVID.rglob("*.json")) if "round4" not in f.parts]
    for f in files:
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            continue
        before = len(records)
        walk_ledger(doc, records)
        for rec in records[before:]:
            rec["_src"] = f.name

    status_counter = Counter(r.get("http") for r in records)
    host_counter = Counter((r.get("url") or {}).get("host", "?") for r in records)
    total = len(records)
    http429 = [r for r in records if r.get("http") == 429]
    rate_header_hits = []
    for r in records:
        hdrs = r.get("response_headers") or {}
        low = {str(k).lower(): v for k, v in hdrs.items()}
        hit = [h for h in RATE_HEADERS if any(h in k for k in low)]
        if hit:
            rate_header_hits.append({"item": r.get("item"), "http": r.get("http"),
                                     "src": r.get("_src"), "headers": hit})

    # 按 host 统计 200 量级（采样覆盖观察，不作为熔断结论）
    host_200 = Counter((r.get("url") or {}).get("host", "?")
                       for r in records if r.get("http") == 200)

    # 管理面路由元数据（Redis 键 / 权限）从 expert-index 离线 bundle 提取
    expert = ROOT / "outputs" / "moma-r3-surface-2026-11-24" / "expert-index-Cb136QvW.js"
    admin_meta = []
    if expert.exists():
        text = expert.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r'\{path:"([^"]*(?:ratelimit|antispider|metric-block|falcon-gateway-acl|sms-whitelist|security-gray|app-blacklist)[^"]*)"[^}]*?meta:\{title:"([^"]*)",description:"([^"]*)"', text):
            admin_meta.append({"path": m.group(1), "title": m.group(2),
                               "description": m.group(3)[:300]})
        redis_keys = sorted(set(re.findall(r"Redis：([^\"，）]+)", text)))
    else:
        redis_keys = []

    # 归集口径限制（2026-11-24 核查整改）：walk_ledger 只识别 item+http 结构，
    # 非 request_ledger 形态的一期证据条目不会被计入，255 条是可解析子集而非全量。
    unknown_host = sum(1 for r in records if (r.get("url") or {}).get("host", "?") == "?")
    out = {
        "meta": {"mode": "r4_evidence_stats", "network_requests": 0,
                 "evidence_files_scanned": len(files), "records_total": total,
                 "scope_limitation": (
                     "仅统计含 item+http/transport_error 字段的台账条目；"
                     "非 request_ledger 结构的历史证据未被识别，records_total 是可解析子集而非全证据库请求量"
                     "（一/二/三期台账口径合计已超过 300 条）。"
                 ),
                 "sampling_caveat": (
                     "样本为单端点单次、无重试、跨 15+ 主机的低频探针，"
                     "且含大量 401/404/400/传输错误，0 个 429 不构成全站限流缺失的强证据；"
                     "熔断缺失强证据以 M4 五路并发突发与 KE-01 翻页为准。"
                 ),
                 "unknown_host_records": unknown_host},
        "status_counter": {str(k): v for k, v in status_counter.most_common()},
        "http_429_count": len(http429),
        "rate_limit_header_observations": rate_header_hits[:20],
        "rate_limit_header_total": len(rate_header_hits),
        "host_request_top": host_counter.most_common(15),
        "host_http200_top": host_200.most_common(15),
        "admin_route_metadata": admin_meta,
        "admin_redis_keys": redis_keys,
        "conclusion_hint": (
            "可解析子集（非全量）内 0 个 HTTP 429、0 个限流响应头；受低频单次采样口径限制，"
            "仅作弱旁证，熔断缺失的强证据为 M4 并发突发（KE-30）与 KE-01 翻页；"
            "本轮静态观测到客户端 SDK 限流实现与管理面配置，生产强制态待覆盖矩阵实测或服务端白盒核实。"
            if not http429 and not rate_header_hits else "存在限流观测，需人工复核"),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"records": total, "http429": len(http429),
                      "rate_header_hits": len(rate_header_hits),
                      "status_top": status_counter.most_common(8),
                      "admin_routes": len(admin_meta), "redis_keys": redis_keys},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
