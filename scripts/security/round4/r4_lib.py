"""r4 深度核查公共库（stdlib only）。

设计原则（沿用 round2/round3 红线）：
- 默认 dry-run：不设置 R4_RUN=1 时零网络请求，只产出计划台账；
- 证据只记录 HTTP 状态 / 业务码 / 字段名 / 长度 / SHA-256 / 响应头属性 / 耗时；
- 手机号、验证码、Token、Cookie、签名一律不落盘；
- 所有突发流量有硬上限（默认 12 次/端点），支持 XFF 旋转臂与直连臂对照；
- 写操作不涉及；仅 schema 探测、错误尝试与只读 GET。
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROUND2_DIR = Path(__file__).resolve().parents[1] / "round2"
sys.path.insert(0, str(ROUND2_DIR))

from ke_round2_lib import (  # noqa: E402
    APP_ID, APP_MOMA, MOMA_BACKEND, WANDOU, UA, ProbeClient, redact_url,
    signed_headers, extract_hmac_secret,
)

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_DIR = ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round4"

CAS = "https://login.ke.com"
MOMA_API = MOMA_BACKEND + "/api"
STAGING = "http://prd-assistant-backend.ttb.test.ke.com"

VIEWPOINT = "r4 authorized window (operator-gated; dry-run by default)"

# 硬上限：任何单端点突发不超过该值，避免把探测变成真实爆破
HARD_BURST_CAP = 12


def run_enabled() -> bool:
    return os.getenv("R4_RUN", "0") == "1"


def env_int(name: str, default: int) -> int:
    try:
        return min(HARD_BURST_CAP, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def require_phone() -> str | None:
    """授权手机号只从环境变量读取，绝不写入证据。"""
    phone = os.getenv("R4_SMS_PHONE", "").strip()
    return phone or None


class R4Client(ProbeClient):
    """带 dry-run 计划台账与 XFF 旋转臂的脱敏客户端。"""

    def __init__(self, module: str, *, dry_run: bool | None = None):
        super().__init__(VIEWPOINT)
        self.module = module
        self.dry_run = (not run_enabled()) if dry_run is None else dry_run
        self.plan: list[dict[str, object]] = []
        self.xff_seq = 0

    def xff(self) -> str:
        self.xff_seq += 1
        # 每个请求换一个 TEST-NET-1 源标识，仅用于探测服务端是否信任 XFF
        return f"192.0.2.{1 + (self.xff_seq % 250)}"

    def plan_or_request(self, item: str, method: str, url: str, *,
                        headers: dict[str, str] | None = None,
                        body: bytes | None = None, xff: bool = False,
                        note: str = "") -> dict[str, object]:
        h = dict(headers or {})
        if xff:
            h["X-Forwarded-For"] = self.xff()
            h.setdefault("X-Real-IP", h["X-Forwarded-For"])
        if self.dry_run:
            planned = {
                "item": item, "method": method, "url": redact_url(url),
                "note": note, "xff_rotation": xff,
                "request_header_names": sorted(h),
                "body_len": len(body or b""),
                "status": "PLANNED_DRY_RUN",
            }
            self.plan.append(planned)
            return planned
        return self.request(item, method, url, headers=h, body=body, note=note)

    def burst(self, item_prefix: str, method: str, url: str, count: int, *,
              headers: dict[str, str] | None = None, body: bytes | None = None,
              xff_rotate: bool = False, interval_s: float = 0.0) -> list[dict]:
        """受控突发：count 受 HARD_BURST_CAP 截断；返回每次请求的脱敏台账。"""
        count = min(count, HARD_BURST_CAP)
        out = []
        for i in range(1, count + 1):
            rec = self.plan_or_request(f"{item_prefix}-{i:02d}", method, url,
                                       headers=headers, body=body,
                                       xff=xff_rotate,
                                       note=f"burst {i}/{count} "
                                            f"{'xff-rotate' if xff_rotate else 'direct'}")
            out.append(rec)
            if interval_s and i < count and not self.dry_run:
                time.sleep(interval_s)
        return out

    def save(self, name: str, extra: dict[str, object] | None = None) -> Path:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        if self.dry_run:
            doc = {
                "meta": {
                    "evidence_file": name, "module": self.module,
                    "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "mode": "DRY_RUN_ZERO_REQUESTS",
                    "redaction": "plan-only; no packet sent; URLs redacted to path+param names",
                    "hard_burst_cap": HARD_BURST_CAP,
                },
                "plan": self.plan,
                "findings": extra or {},
            }
        else:
            doc = {
                "meta": {
                    "evidence_file": name, "module": self.module,
                    "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "viewpoint": self.viewpoint,
                    "redaction": ("status/business-code/field-names/lengths/sha256/header-attributes "
                                  "only; no token, cookie, apikey, signature, phone or raw value"),
                    "request_total": len(self.ledger),
                    "retry_policy": "single attempt per item; bursts capped at "
                                    f"{HARD_BURST_CAP} per endpoint",
                },
                "request_ledger": self.ledger,
                "findings": extra or {},
            }
        path = EVIDENCE_DIR / name
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path


def summarize_burst(records: list[dict]) -> dict[str, object]:
    """从突发台账聚合状态码分布、429 与限流头计数。"""
    from collections import Counter
    statuses = Counter(str(r.get("http") or r.get("status")) for r in records)
    rate_headers = 0
    for r in records:
        hdrs = {str(k).lower(): v for k, v in (r.get("response_headers") or {}).items()}
        if any("ratelimit" in k or "rate-limit" in k or "retry-after" in k for k in hdrs):
            rate_headers += 1
    return {
        "count": len(records),
        "status_distribution": dict(statuses),
        "http_429_seen": any(r.get("http") == 429 for r in records),
        "rate_limit_header_responses": rate_headers,
        "elapsed_range_s": [
            min((r.get("elapsed_s", 9) for r in records if isinstance(r.get("elapsed_s"), (int, float))),
                default=None),
            max((r.get("elapsed_s", 0) for r in records if isinstance(r.get("elapsed_s"), (int, float))),
                default=None),
        ],
    }
