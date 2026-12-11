"""r4-CAS：KE-11 登录前置接口占位签名与撞库防护探针（默认 dry-run，0 请求）。

背景（任务基线）：login.ke.com 的 /authentication/initialize 与 /authentication/authenticate
已被前期实证接受固定占位值 {"deviceId":"default","sign":"default"}。本探针量化其下游防护：
  C1 契约基线     GET/POST initialize 的无参/空参响应
  C2 占位签名接受面 default/default、随机垃圾值、缺字段三种请求体的响应差异
  C3 authenticate 占位值能否进入认证流程（合成 canary 手机号，不关联真实用户）
  C4 撞库防护     对同一 canary 身份 ≤6 次失败尝试：阶梯延迟/锁定/CAPTCHA/风控标记
  C5 XFF 旋转臂   同样失败序列带旋转 XFF，检验 IP 维度锁定是否可被头伪造绕过
红线：只使用合成手机号（19900000000 段 canary），不碰真实账号；不提交真实密码字典；
失败次数硬上限 6；证据仅状态码/业务码/长度/sha256/耗时/Set-Cookie 属性。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r4_lib import CAS, R4Client, env_int, run_enabled, summarize_burst  # noqa: E402

INIT_URL = f"{CAS}/authentication/initialize"
AUTH_URL = f"{CAS}/authentication/authenticate"
CANARY_PHONE = "19900000000"  # 合成 canary，非真实用户；可用 R4_CANARY_PHONE 覆盖

RISK_MARKERS = ("captcha", "verify", "risk", "block", "lock", "frozen", "滑块", "验证", "风控", "锁定")


def body(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode()


def main() -> int:
    cli = R4Client("r4-CAS-KE11-placeholder-sign")
    live = run_enabled()
    attempts = env_int("R4_CAS_ATTEMPTS", 6)
    canary = os.getenv("R4_CANARY_PHONE", CANARY_PHONE)
    findings: dict[str, object] = {"mode": "live" if live else "dry-run", "canary_phone_shape": "11-digit"}

    # C1 契约基线
    cli.plan_or_request("C1-initialize-get", "GET", INIT_URL,
                        note="baseline contract discovery")
    cli.plan_or_request("C1-initialize-empty", "POST", INIT_URL, body=b"{}",
                        note="empty body validation response")

    # C2 占位签名接受面（三档对照）
    variants = [
        ("C2-placeholder-default", {"deviceId": "default", "sign": "default"}),
        ("C2-garbage-values", {"deviceId": "r4-garbage-device", "sign": "r4-garbage-sign"}),
        ("C2-missing-sign", {"deviceId": "r4-garbage-device"}),
        ("C2-empty-strings", {"deviceId": "", "sign": ""}),
    ]
    c2 = []
    for item, payload in variants:
        c2.append(cli.plan_or_request(item, "POST", INIT_URL, body=body(payload),
                                      note="acceptance matrix for client-controlled sign fields"))
    findings["C2_placeholder_acceptance"] = "compare http/biz_code/body_sha across variants in evidence"

    # C3 authenticate 占位值进入认证流程（合成身份 + 随机错码，单次）
    c3_payload = {
        "deviceId": "default", "sign": "default",
        "phone": canary, "code": "000000", "scene": "login",
    }
    cli.plan_or_request("C3-authenticate-placeholder", "POST", AUTH_URL,
                        body=body(c3_payload),
                        note="canary identity; does placeholder sign reach auth business logic")

    # C4 撞库防护：同一 canary 的受控失败序列（直连臂）
    direct = []
    for i in range(1, attempts + 1):
        direct.append(cli.plan_or_request(
            f"C4-failed-login-{i:02d}", "POST", AUTH_URL,
            body=body({"deviceId": "default", "sign": "default",
                       "phone": canary, "code": f"{i:06d}", "scene": "login"}),
            note=f"failed attempt {i}/{attempts}; watch lockout/captcha/delay ladder"))
    findings["C4_lockout_ladder_direct"] = summarize_burst(direct)

    # C5 XFF 旋转臂：若直连臂出现锁定而旋转臂不锁定，即 IP 锁信任伪造头
    spoofed = cli.burst("C5-failed-login-xff", "POST", AUTH_URL, attempts,
                        body=body({"deviceId": "default", "sign": "default",
                                   "phone": canary, "code": "111111", "scene": "login"}),
                        xff_rotate=True)
    findings["C5_lockout_ladder_xff_rotation"] = summarize_burst(spoofed)
    findings["C5_verdict_guide"] = (
        "compare biz_code/body_sha between arms: identical throttling => XFF ignored (good); "
        "xff arm continues while direct arm locks => server rate limit trusts X-Forwarded-For")

    # C6 风控/CAPTCHA 标记扫描在 live 模式由人工按证据 text_* 字段对照 RISK_MARKERS
    findings["C6_risk_markers_watchlist"] = list(RISK_MARKERS)

    name = "r4-cas-probe-live.json" if live else "r4-cas-probe-dryrun.json"
    path = cli.save(name, findings)
    print(json.dumps({"evidence": str(path), "mode": findings["mode"],
                      "planned_or_sent": len(cli.plan) + len(cli.ledger)},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
