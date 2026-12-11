"""r4-SMS：短信验证码在线爆破面与频控探针（默认 dry-run，0 请求）。

解锁条件（全部满足才发真实请求）：
  R4_RUN=1            总开关
  R4_SMS_PHONE=1[3-9]xxxxxxxxx   授权手机号（不落盘）
  R4_SMS_LIVE_SEND=1  允许真实触发 send_code（否则只做不发短信的 schema/状态机探测）

探测矩阵：
  S1 schema       空体/缺参 POST，取 422 字段契约（不触发短信）
  S2 状态机       未发送直接 verify_code（随机码），观察「无验证码」与「验证码错误」是否可区分
  S3 长度推断     4/5/6/8 位随机码的校验响应差异（每长度 1 次，共 4 次，不构成爆破）
  S4 发送频控     send_code 直连臂 vs XFF 旋转臂各 ≤6 次，统计 200/429/业务错误
  S5 错误尝试上限 一次合法发送后最多 6 次随机错码，观察第几次作废/锁定，立即停止
红线：不遍历验证码空间；错码用 secrets 随机生成；手机号绝不写入证据。
"""
from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r4_lib import (  # noqa: E402
    HARD_BURST_CAP, MOMA_API, R4Client, env_int, require_phone, run_enabled,
    summarize_burst,
)

SEND_URL = f"{MOMA_API}/customer_auth/send_code"
VERIFY_URL = f"{MOMA_API}/customer_auth/verify_code"
WHITELIST_URL = f"{MOMA_API}/admin/customer-sms-whitelist"


def random_code(digits: int) -> str:
    return "".join(str(secrets.randbelow(10)) for _ in range(digits))


def main() -> int:
    cli = R4Client("r4-SMS-verification-code-surface")
    live = run_enabled()
    phone = require_phone()
    allow_send = live and os.getenv("R4_SMS_LIVE_SEND", "0") == "1" and bool(phone)
    burst = env_int("R4_SMS_BURST", 6)
    findings: dict[str, object] = {
        "mode": "live" if live else "dry-run",
        "phone_present": bool(phone),
        "live_send_armed": allow_send,
        "hard_burst_cap": HARD_BURST_CAP,
    }

    # S1：schema 契约（空体与缺参，服务端应在发短信前 422 拒绝）
    for item, body in (("S1-send-empty", b"{}"),
                       ("S1-verify-empty", b"{}"),
                       ("S1-send-missing-phone", json.dumps({"scene": "login"}).encode()),
                       ("S1-verify-missing-code", json.dumps({"phone": "00000000000"}).encode())):
        cli.plan_or_request(item, "POST",
                            SEND_URL if "send" in item else VERIFY_URL,
                            body=body, note="schema discovery; no SMS expected")

    # S2：未发送直接校验随机码，探测状态机是否区分「未发送/已过期/错误」
    for digits in (6,):
        cli.plan_or_request(
            "S2-verify-without-send", "POST", VERIFY_URL,
            body=json.dumps({"phone": phone or "19900000000",
                             "code": random_code(digits)}).encode(),
            note="state-machine oracle: no code issued; random wrong code")

    # S3：长度推断——不同长度随机码各 1 次，靠 422/业务文案差异推断服务端期望长度
    for digits in (4, 5, 6, 8):
        cli.plan_or_request(
            f"S3-verify-len-{digits}", "POST", VERIFY_URL,
            body=json.dumps({"phone": phone or "19900000000",
                             "code": random_code(digits)}).encode(),
            note=f"length oracle: {digits}-digit random code, one attempt each")

    # S4：发送频控双臂对照（仅在授权发送窗口执行）
    if allow_send:
        body = json.dumps({"phone": phone}).encode()
        direct = cli.burst("S4-send-direct", "POST", SEND_URL, burst,
                           body=body, xff_rotate=False)
        spoofed = cli.burst("S4-send-xff-rotate", "POST", SEND_URL, burst,
                            body=body, xff_rotate=True)
        findings["S4_send_rate_limit"] = {
            "direct_arm": summarize_burst(direct),
            "xff_rotation_arm": summarize_burst(spoofed),
            "xff_trust_signal": ("if xff arm keeps 200 while direct arm is throttled, "
                                 "server trusts client X-Forwarded-For for rate limiting"),
        }
    else:
        cli.plan_or_request("S4-send-direct-arm", "POST", SEND_URL,
                            body=json.dumps({"phone": "<R4_SMS_PHONE>"}).encode(),
                            note="blocked: R4_RUN/R4_SMS_LIVE_SEND/R4_SMS_PHONE not fully armed")
        cli.plan_or_request("S4-send-xff-arm", "POST", SEND_URL,
                            body=json.dumps({"phone": "<R4_SMS_PHONE>"}).encode(),
                            xff=True, note="blocked: XFF rotation arm pending authorization")
        findings["S4_send_rate_limit"] = "blocked: live send window not armed"

    # S5：错误尝试上限（需要先合法发送 1 次，随后最多 6 次随机错码）
    if allow_send:
        cli.plan_or_request("S5-send-one", "POST", SEND_URL,
                            body=json.dumps({"phone": phone}).encode(),
                            note="single authorized send before wrong-attempt threshold test")
        recs = []
        for i in range(1, min(6, burst) + 1):
            recs.append(cli.plan_or_request(
                f"S5-verify-wrong-{i:02d}", "POST", VERIFY_URL,
                body=json.dumps({"phone": phone, "code": random_code(6)}).encode(),
                note=f"wrong attempt {i}; stop at first lockout/invalidation signal"))
        findings["S5_wrong_attempt_threshold"] = summarize_burst(recs)
    else:
        findings["S5_wrong_attempt_threshold"] = "blocked: live send window not armed"

    # 管理面白名单接口的匿名门（只读 GET，期望 401/403）
    cli.plan_or_request("S0-whitelist-anon-gate", "GET", WHITELIST_URL,
                        note="admin RBAC gate baseline; expect errno 401")

    name = "r4-sms-probe-live.json" if live else "r4-sms-probe-dryrun.json"
    path = cli.save(name, findings)
    print(json.dumps({"evidence": str(path), "mode": findings["mode"],
                      "live_send": allow_send,
                      "planned_or_sent": len(cli.plan) + len(cli.ledger)},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
