"""ke.com 三期（待核实清单 6 项）公共库：复用 round2 脱敏探针能力。

红线（与 round2 一致）：
- 证据仅记录 HTTP 状态码 / 业务码 / 字段名 / 长度 / SHA-256 / 响应头属性；
- 绝不落盘 Token、Cookie、apikey、签名值、手机号、证件、姓名、房源/客源原值；
- URL 只记录 path 与 query 参数名，query 值以长度+sha256 代替；
- 写/解密探针仅使用合成 canary、零匹配参数与随机密文。
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

ROUND2_DIR = Path(__file__).resolve().parents[1] / "round2"
sys.path.insert(0, str(ROUND2_DIR))

from ke_round2_lib import (  # noqa: E402  (path bootstrap above)
    APP_ID, APP_MOMA, MOMA_BACKEND, UA, WANDOU,
    EVIDENCE_DIR as ROUND2_EVIDENCE_DIR,
    ProbeClient, envelope_key, extract_anon_apikey, extract_hmac_secret,
    redact_headers, redact_url, run_hmac16, signed_headers, synth_envelope_rows,
)

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_DIR = ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round3"
SURFACE_DIR = ROOT / "outputs" / "moma-r3-surface-2026-11-24"

VIEWPOINT = "office-workstation (viewpoint B; round3 checklist verification, anonymous plane)"
EVIL_ORIGIN = "https://evil.example"
ZERO_UUID = "00000000-0000-0000-0000-000000000000"
CANARY_ORG = "R3CANARYORG000"
APP_B = "5610092c-9d28-4bbf-87e3-3c64ce4c9172"  # 应用 B（房源视频生成器，/shipinshengcheng）
EXPERT_UUID = "6af06116-939a-4d84-a04e-188617d9fd98"  # 自有测试 App bundle 中公开发布的外链 Expert

JWT_RE = r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"


def jwt_claims_shape(token: str) -> dict[str, object]:
    """只返回 JWT claim 形状与盐化本体指纹，绝不返回令牌原值。"""
    try:
        header_b, payload_b = token.split(".")[:2]
        pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
        header = json.loads(base64.urlsafe_b64decode(pad(header_b)))
        payload = json.loads(base64.urlsafe_b64decode(pad(payload_b)))
        return {
            "alg": header.get("alg"), "typ": header.get("typ"),
            "claims_keys": sorted(payload.keys()),
            "iss": payload.get("iss"), "role": payload.get("role"),
            "exp": payload.get("exp"),
            "token_hmac16": run_hmac16(token),
            "token_len": len(token),
        }
    except Exception as exc:  # noqa: BLE001
        return {"parse_error": type(exc).__name__,
                "token_hmac16": run_hmac16(token)}


def extract_jwt_literals(bundle_text: str) -> list[str]:
    import re
    return sorted(set(re.findall(JWT_RE, bundle_text)))


def classify_bundle_jwts(bundle_text: str) -> list[dict[str, object]]:
    return [jwt_claims_shape(t) for t in extract_jwt_literals(bundle_text)]
