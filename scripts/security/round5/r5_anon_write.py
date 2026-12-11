"""五期匿名写权精确判定补充探针（视点 B，匿名面）。

T15 修正：r5_anon_deep 的 PATCH 用了不存在的合成列，PGRST204 在 RLS 之前被
schema 校验拦截，不能判定写权。本探针改用空对象 INSERT {}：
  - RLS 拒绝 INSERT            -> 42501 insufficient_privilege（写权被策略拦截）
  - RLS 放行但约束拦截         -> 23502 not_null_violation / 23505 等（证明有 INSERT 权，无行产生）
  - 真的写入成功               -> 201（理论兜底；空体在这些表上预期不会发生）
空对象不提供任何业务值，NOT NULL/主键约束保证不会产生真实数据行。
另用 Prefer: count=exact 精确复核 T1 prompts canary 残留行数。
纯 stdlib；证据只存状态码/PGRST 码/短消息/计数，无原值。
"""
from __future__ import annotations

import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EVID = ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round5"
BUNDLE_A = ROOT / "outputs" / "moma-api-surface-2026-11-23" / "moma-copy-index.js"
BUNDLE_B = ROOT / "outputs" / "moma-r3-surface-2026-11-24" / "ship-index-sC9Sp2aO.js"
APP_MOMA = "https://app-moma.ke.com"
APP_A = "60758c5d-5f65-47aa-8238-645d8caaffb1"
APP_B = "5610092c-9d28-4bbf-87e3-3c64ce4c9172"
CANARY = "__round2_canary_20261123__"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/138.0.0.0 Safari/537.36"
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_RUN_SALT = secrets.token_bytes(16)


def anon_key(bundle: Path) -> str:
    return sorted(set(JWT_RE.findall(bundle.read_text(encoding="utf-8", errors="replace"))))[0]


def pool(app_id: str) -> str:
    return f"{APP_MOMA}/falcon/supabase-volc/{app_id}/rest/v1"


def call(method: str, url: str, key: str, body: bytes | None = None,
         extra: dict | None = None) -> dict:
    headers = {"User-Agent": UA, "Accept": "application/json",
               "apikey": key, "Authorization": f"Bearer {key}"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if extra:
        headers.update(extra)
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            raw, status, hdrs = r.read(8192), r.status, r.headers
    except urllib.error.HTTPError as e:
        raw, status, hdrs = e.read(8192), e.code, e.headers
    except Exception as exc:  # noqa: BLE001
        return {"http": None, "transport_error": type(exc).__name__}
    rec = {"http": status, "code": None, "message": None,
           "content_range": hdrs.get("content-range", "")}
    try:
        jj = json.loads(raw.decode("utf-8"))
        if isinstance(jj, dict):
            rec["code"] = jj.get("code")
            msg = jj.get("message")
            rec["message"] = msg[:120] if isinstance(msg, str) else msg
    except Exception:  # noqa: BLE001
        rec["body_len"] = len(raw)
    return rec


def insert_verdict(rec: dict) -> str:
    code = rec.get("code") or ""
    if code == "42501" or rec.get("http") in (401, 403):
        return "rls_denied_no_insert_privilege"
    if rec.get("http") == 201:
        return "insert_accepted_review_required"
    if code in ("23502", "23505", "23514", "23503", "42703", "22P02"):
        # 通过了 RLS 才会到达约束/类型检查；证明 anon 持 INSERT 权，约束阻止真实落行
        return "insert_privilege_present_constraint_blocks"
    return f"unclassified_{code or rec.get('http')}"


def main() -> int:
    key_a, key_b = anon_key(BUNDLE_A), anon_key(BUNDLE_B)
    ledger: list[dict] = []
    t15 = []
    plan = [("A", APP_A, key_a, ["users", "usage_logs", "prompts", "policy_news", "admins"]),
            ("B", APP_B, key_b, ["properties", "smart_clip_jobs"])]
    for tag, app_id, key, tables in plan:
        for table in tables:
            rec = call("POST", f"{pool(app_id)}/{table}", key, b"{}",
                       {"Prefer": "return=minimal"})
            rec["item"] = f"T15-{tag}-{table}-empty-insert"
            ledger.append(rec)
            t15.append({"pool": tag, "table": table, "http": rec.get("http"),
                        "code": rec.get("code"), "message": rec.get("message"),
                        "insert_verdict": insert_verdict(rec)})

    # T1 精确计数：HEAD + count=exact（不拉图，仅头部计数）
    q = urllib.parse.quote(f"name=eq.{CANARY}", safe="=.")
    t1_head = call("HEAD", f"{pool(APP_A)}/prompts?{q}", key_a,
                   extra={"Prefer": "count=exact"})
    t1_head["item"] = "T1-prompts-canary-exact-count"
    ledger.append(t1_head)
    # 再取一次 GET 限定 select=id，确认行数（不落 name 原值，只数数组长度）
    t1_get = call("GET", f"{pool(APP_A)}/prompts?select=id&{q}", key_a)
    t1_get["item"] = "T1-prompts-canary-id-only"
    ledger.append(t1_get)
    try:
        req = urllib.request.Request(
            f"{pool(APP_A)}/prompts?select=id&{q}",
            headers={"User-Agent": UA, "apikey": key_a, "Authorization": f"Bearer {key_a}"})
        with urllib.request.urlopen(req, timeout=25) as r:
            rows = json.loads(r.read().decode("utf-8"))
        residual = len(rows) if isinstance(rows, list) else None
    except Exception:  # noqa: BLE001
        residual = None

    findings = {
        "identity_plane": "anonymous; public anon JWT only",
        "T15_empty_insert": t15,
        "T1_canary_exact": {
            "head_content_range": t1_head.get("content_range"),
            "id_only_rows": residual,
            "marker_len": len(CANARY),
        },
    }
    out = {
        "meta": {
            "evidence_file": "r5-anon-write-2026-11-24.json",
            "module": "round5-anon-write-privilege (T15 empty-insert classification + T1 exact count)",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": "office-workstation (viewpoint B; anonymous plane)",
            "redaction": ("status/PGRST-code/short-message/count only; empty-object inserts create "
                          "no row (constraint-backed); no token/cookie/raw value persisted"),
            "request_total": len(ledger), "retry_policy": "single attempt per item",
        },
        "findings": findings, "request_ledger": ledger,
    }
    EVID.mkdir(parents=True, exist_ok=True)
    path = EVID / "r5-anon-write-2026-11-24.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"evidence": str(path), "requests": len(ledger),
                      "T1_residual_rows": residual}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
