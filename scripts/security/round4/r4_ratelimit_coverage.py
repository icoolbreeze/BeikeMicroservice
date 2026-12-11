"""r4-RL：全平面限流/反爬生产生效覆盖矩阵（默认 dry-run，0 请求）。

历史基线（r4-evidence-stats.json）：255 条历史请求 0 个 429、0 个限流响应头。
本探针对代表性端点做受控突发（每端点 ≤ HARD_BURST_CAP），输出覆盖矩阵：
  直连臂 vs XFF 旋转臂；统计 429、Retry-After/X-RateLimit-*、阶梯延迟。
覆盖平面：
  P1 /falcon 网关（公开应用签名面：city/house/AI）
  P2 Moma 后端匿名面（shared/invite/customer_auth schema/admin 门）
  P3 豌豆匿名面、CAS 前置面
AI 大模型端点默认不打（费用面），需 R4_AI_BURST=1 显式解锁且仍受硬上限约束。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r4_lib import (  # noqa: E402
    APP_MOMA, CAS, MOMA_API, WANDOU, R4Client, env_int,
    extract_hmac_secret, run_enabled, signed_headers, summarize_burst,
)

FALCON = f"{APP_MOMA}/falcon"


def main() -> int:
    cli = R4Client("r4-RL-ratelimit-coverage-matrix")
    live = run_enabled()
    burst = env_int("R4_RL_BURST", 8)
    secret = extract_hmac_secret() if live else None
    allow_ai = live and __import__("os").getenv("R4_AI_BURST", "0") == "1"
    matrix: dict[str, object] = {"mode": "live" if live else "dry-run", "burst_per_cell": burst,
                                 "cells": []}

    def sig_get(url: str) -> dict[str, str]:
        return signed_headers("GET", url, secret) if live else {"X-Signature": "<dry-run>"}

    def sig_post(url: str) -> dict[str, str]:
        return signed_headers("POST", url, secret) if live else {"X-Signature": "<dry-run>"}

    # P1 /falcon 网关面
    falcon_targets = [
        ("P1-city-list", "GET", f"{FALCON}/city/list", None),
        ("P1-zu-house-canary", "GET",
         f"{FALCON}/house/zu/house_info?house_id=999999999999", None),
        ("P1-new-house-canary", "GET",
         f"{FALCON}/new_house/house_info?pid=888888888888", None),
    ]
    for item, method, url, _ in falcon_targets:
        hdr = sig_get(url)
        direct = cli.burst(item + "-direct", method, url, burst, headers=hdr)
        xff = cli.burst(item + "-xff", method, url, burst, headers=hdr, xff_rotate=True)
        matrix["cells"].append({"item": item, "plane": "falcon",
                                "direct": summarize_burst(direct),
                                "xff_rotate": summarize_burst(xff)})

    if allow_ai:
        ai_url = f"{FALCON}/ai_endpoints/v1/chat/completions"
        payload = json.dumps({"model": "gpt-3.5-turbo",
                              "messages": [{"role": "user", "content": "ping"}],
                              "max_tokens": 1}).encode()
        hdr = sig_post(ai_url)
        hdr["Content-Type"] = "application/json"
        direct = cli.burst("P1-ai-direct", "POST", ai_url, burst, headers=hdr, body=payload)
        matrix["cells"].append({"item": "P1-ai-chat", "plane": "falcon-ai",
                                "direct": summarize_burst(direct), "xff_rotate": None,
                                "note": "cost-bearing endpoint; armed only by R4_AI_BURST=1"})
    else:
        matrix["cells"].append({"item": "P1-ai-chat", "plane": "falcon-ai",
                                "status": "skipped: R4_AI_BURST not armed (cost-bearing)"})

    # P2 Moma 后端匿名面（不触发短信：send_code 只发空体走 422）
    moma_targets = [
        ("P2-shared-canary", "GET",
         f"{MOMA_API}/moma_agent/html-to-pdf/shared?share_token=r4canary0000000000000000&url=https://example.invalid", None),
        ("P2-invite-accept", "POST", f"{MOMA_API}/invite/accept",
         json.dumps({"invite_code": "r4canary0000000000"}).encode()),
        ("P2-send-code-schema", "POST", f"{MOMA_API}/customer_auth/send_code", b"{}"),
        ("P2-verify-code-schema", "POST", f"{MOMA_API}/customer_auth/verify_code", b"{}"),
    ]
    for item, method, url, payload in moma_targets:
        hdr = {"Content-Type": "application/json"}
        direct = cli.burst(item + "-direct", method, url, burst, headers=hdr, body=payload)
        xff = cli.burst(item + "-xff", method, url, burst, headers=hdr, body=payload,
                        xff_rotate=True)
        matrix["cells"].append({"item": item, "plane": "moma-backend-anon",
                                "direct": summarize_burst(direct),
                                "xff_rotate": summarize_burst(xff)})

    # P2.5 管理面开关匿名门（单次，期望 errno 401；同时验证生产路由存在性）
    for admin in ("chat-api-ratelimit", "antispider-gray", "data-asset-query-rate-limit",
                  "falcon-gateway-acl", "customer-sms-whitelist", "metric-block",
                  "chats/api-ratelimit"):
        cli.plan_or_request(f"P25-admin-gate-{admin}", "GET",
                            f"{MOMA_API}/admin/{admin}" if not admin.startswith("chats/")
                            else f"{MOMA_API}/{admin}",
                            note="admin switch anon gate; expect errno 401; existence != enforcement")

    # P3 豌豆与 CAS 前置面
    cli.plan_or_request("P3-wandou-me-gate", "GET", f"{WANDOU}/api/v1/users/me",
                        note="wandou anon gate baseline")
    cas_init = cli.burst("P3-cas-initialize", "POST", f"{CAS}/authentication/initialize",
                         burst, body=json.dumps({"deviceId": "default",
                                                 "sign": "default"}).encode(),
                         xff_rotate=False)
    cas_init_xff = cli.burst("P3-cas-initialize-xff", "POST",
                             f"{CAS}/authentication/initialize", burst,
                             body=json.dumps({"deviceId": "default",
                                              "sign": "default"}).encode(),
                             xff_rotate=True)
    matrix["cells"].append({"item": "P3-cas-initialize", "plane": "cas",
                            "direct": summarize_burst(cas_init),
                            "xff_rotate": summarize_burst(cas_init_xff)})

    # 汇总判定
    enforced = [c["item"] for c in matrix["cells"]
                if isinstance(c.get("direct"), dict) and c["direct"].get("http_429_seen")]
    matrix["enforced_endpoints"] = enforced
    matrix["coverage_gap"] = (
        "cells without any 429/rate header after capped burst = production enforcement gap; "
        "cross-check with admin switch Redis keys and gray-release membership before remediation")

    name = "r4-ratelimit-coverage-live.json" if live else "r4-ratelimit-coverage-dryrun.json"
    path = cli.save(name, matrix)
    print(json.dumps({"evidence": str(path), "mode": matrix["mode"],
                      "cells": len(matrix["cells"]),
                      "planned_or_sent": len(cli.plan) + len(cli.ledger)},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
