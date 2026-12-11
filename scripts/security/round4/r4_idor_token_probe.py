"""r4-IDT：数字型业务 ID BOLA 面与分享/邀请 Token 强度探针（默认 dry-run，0 请求）。

红线对齐：
- 不做编号 ±1 枚举；所有数字 ID 探测只使用 0、非数字、随机大值 canary 与自有 ID；
- 匿名面只读 GET/合成 canary POST；跨账号 BOLA 需要第二授权账号，本脚本仅留 harness；
- Token 只记录长度/字符集/形状/熵估计，原值不落盘。

探测矩阵：
  T1 /falcon 房源数字 ID 门：签名缺失对照、畸形 ID 状态机、同形 canary 突发测 429 覆盖
  T2 分享/邀请匿名门：6 个 /shared 面 + invite/accept 随机码 oracle + 错误尝试限流
  T3 豌豆数字 ID（会话面，凭证恢复后解锁）：noteId/fileId/sessionId 自有对照与单 canary
  T4 自有 Token 熵/TTL 采集（会话面）：两次生成比对，输出熵 bit 估计与 128bit 基线差距
"""
from __future__ import annotations

import json
import math
import secrets
import string
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r4_lib import (  # noqa: E402
    APP_ID, APP_MOMA, MOMA_API, WANDOU, R4Client, env_int,
    extract_hmac_secret, run_enabled, signed_headers, summarize_burst,
)

FALCON = f"{APP_MOMA}/falcon"
SHARED_ENDPOINTS = [
    "/moma_agent/shared",
    "/prd/shared",
    "/prototype/shared",
    "/research/shared",
    "/moma_agent/html-to-pdf/shared",
    "/moma_agent/html-to-image/shared",
]
INVITE_ACCEPT = f"{MOMA_API}/invite/accept"
USER_INVITE = f"{MOMA_API}/user/invite"
CHAT_INVITE_GEN = f"{MOMA_API}/chats/{{chat_id}}/invite/generate"


def entropy_bits(token: str) -> dict[str, object]:
    """只按观测字符集与长度给熵下界估计，不回传 token 原值。"""
    if not token:
        return {"len": 0}
    classes = {
        "digit": sum(c.isdigit() for c in token),
        "lower": sum(c.islower() for c in token),
        "upper": sum(c.isupper() for c in token),
        "symbol": sum(not (c.isalnum()) for c in token),
    }
    alphabet = len(set(token))
    # Shannon per-char entropy * len，以及按字符集空间的理论上界
    counts = Counter(token)
    shannon = -sum((n / len(token)) * math.log2(n / len(token)) for n in counts.values())
    return {
        "len": len(token),
        "distinct_chars": alphabet,
        "class_counts": classes,
        "shannon_bits_observed": round(shannon * len(token), 1),
        "alphabet_space_bits_upper": round(len(token) * math.log2(max(alphabet, 2)), 1),
        "meets_128bit_lower_bound": shannon * len(token) >= 128,
    }


def canary_token(n: int = 22) -> str:
    alphabet = string.ascii_letters + string.digits + "-_"
    return "r4canary-" + "".join(secrets.choice(alphabet) for _ in range(n))


def main() -> int:
    cli = R4Client("r4-IDT-numeric-id-and-share-token")
    live = run_enabled()
    burst = env_int("R4_IDT_BURST", 8)
    findings: dict[str, object] = {"mode": "live" if live else "dry-run"}

    # ---- T1 /falcon 房源数字 ID 面（匿名 + 公开应用签名）----
    secret = None
    if live:
        secret = extract_hmac_secret()
    zu_url = f"{FALCON}/house/zu/house_info"
    nh_url = f"{FALCON}/new_house/house_info"

    # T1.0 无签名对照（历史已证 401「缺少签名头」，保留回归基线）
    cli.plan_or_request("T1-zu-no-signature", "GET", f"{zu_url}?house_id=0",
                        note="control: expect 401 missing signature")
    # T1.1 畸形/越界 ID 状态机（不做相邻枚举）
    for item, url, param in (
            ("T1-zu-zero", f"{zu_url}?house_id=0", "house_id"),
            ("T1-zu-nonnumeric", f"{zu_url}?house_id=abc", "house_id"),
            ("T1-zu-huge-canary", f"{zu_url}?house_id=999999999999", "house_id"),
            ("T1-nh-zero", f"{nh_url}?pid=0", "pid"),
            ("T1-nh-nonnumeric", f"{nh_url}?pid=xyz", "pid"),
            ("T1-nh-huge-canary", f"{nh_url}?pid=888888888888", "pid")):
        hdr = signed_headers("GET", url, secret) if live else {"X-Signature": "<dry-run>"}
        cli.plan_or_request(item, "GET", url, headers=hdr,
                            note="malformed/boundary canary; no +/-1 enumeration")
    # T1.2 同形 canary 突发：量化 /falcon 网关 429 覆盖（直连 + XFF 旋转各一臂）
    canary_url = f"{zu_url}?house_id=999999999999"
    hdr = signed_headers("GET", canary_url, secret) if live else {"X-Signature": "<dry-run>"}
    findings["T1_falcon_rate_coverage"] = {
        "direct": summarize_burst(cli.burst(
            "T1-burst-direct", "GET", canary_url, burst, headers=hdr)),
        "xff_rotate": summarize_burst(cli.burst(
            "T1-burst-xff", "GET", canary_url, burst, headers=hdr, xff_rotate=True)),
        "interpretation": "any 200/400 business response without 429 across the burst means "
                          "the falcon gateway path has no effective per-IP throttle",
    }

    # ---- T2 分享/邀请匿名门与 Token 猜测限流 ----
    for ep in SHARED_ENDPOINTS:
        token = canary_token()
        url = f"{MOMA_API}{ep}?share_token={token}&token={token}"
        cli.plan_or_request(f"T2-anon-gate-{ep.strip('/').replace('/', '-')}", "GET", url,
                            note="random canary token; expect 401/403 or 'invalid/expired'")
    # invite/accept 随机码错误尝试（≤burst），观察是否 429 / 锁定
    accept_recs = []
    for i in range(1, burst + 1):
        accept_recs.append(cli.plan_or_request(
            f"T2-invite-accept-wrong-{i:02d}", "POST", INVITE_ACCEPT,
            body=json.dumps({"invite_code": canary_token(12)}).encode(),
            note="random invite code; wrong-attempt rate-limit oracle"))
    findings["T2_invite_accept_rate_limit"] = summarize_burst(accept_recs)
    # 管理/会话面门
    cli.plan_or_request("T2-user-invite-anon", "GET", USER_INVITE,
                        note="own invite_code issuance endpoint; expect errno 401 anonymously")
    cli.plan_or_request("T2-chat-invite-gen-anon", "POST",
                        CHAT_INVITE_GEN.format(chat_id="r4-canary-chat"),
                        body=b"{}", note="invite generation requires chat ownership; expect 401")

    # ---- T3 豌豆数字 ID（会话面，凭证恢复后用 R4_WANDOU=1 解锁）----
    wandou_armed = live and __import__("os").getenv("R4_WANDOU", "0") == "1"
    findings["T3_wandou_numeric_id"] = (
        "armed: session required; probe own noteId first, then ONE random non-owned canary"
        if wandou_armed else
        "blocked: credential store logged out (KE-24 window); harness ready for R4_WANDOU=1")
    if wandou_armed:
        own_note = __import__("os").getenv("R4_OWN_NOTE_ID", "")
        if own_note:
            cli.plan_or_request("T3-own-note-control", "GET",
                                f"{WANDOU}/api/v2/notes/detail/{own_note}",
                                note="own resource positive control")
        cli.plan_or_request("T3-random-note-canary", "GET",
                            f"{WANDOU}/api/v2/notes/detail/{secrets.randbelow(9_000_000) + 1_000_000}",
                            note="single non-owned 7-digit canary; NOT enumeration")

    # ---- T4 自有 Token 熵/TTL（会话面；dry-run 仅输出方法学与 128bit 基线）----
    findings["T4_token_entropy_baseline"] = {
        "required_min_bits": 128,
        "typical_6digit_numeric_bits": round(6 * math.log2(10), 1),
        "typical_8char_alnum_bits": round(8 * math.log2(62), 1),
        "typical_22char_base64url_bits": round(22 * math.log2(64), 1),
        "collection_method": ("with live session: call invite/generate twice and share-token once, "
                              "feed returned tokens (in-memory only) into entropy_bits(); "
                              "then re-GET after TTL to verify expiry and second-use rejection"),
        "canary_self_check": entropy_bits(canary_token()),
    }

    name = "r4-idor-token-probe-live.json" if live else "r4-idor-token-probe-dryrun.json"
    path = cli.save(name, findings)
    print(json.dumps({"evidence": str(path), "mode": findings["mode"],
                      "planned_or_sent": len(cli.plan) + len(cli.ledger)},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
