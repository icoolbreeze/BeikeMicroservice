"""三期聚焦跟进：修正解密入参契约后的跨 chat_id 归属校验 + 应用 B 自有表 RLS。

- 解密 rows 采用 round2 已验证可达处理逻辑的 list[dict] 形态（合成随机密文）；
- 应用 B 池：根 OpenAPI 仅取 schema 元数据，再对其真实表做 anon 只读 limit=1 探测；
- 证据只留状态码、业务码、表名/列名元数据、结构形状、长度、sha256、响应头。
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timezone

from ke_round3_lib import (
    APP_ID, APP_MOMA, EVIDENCE_DIR, MOMA_BACKEND, ROOT, ZERO_UUID,
    ProbeClient, envelope_key, extract_anon_apikey,
)

APP_B = "5610092c-9d28-4bbf-87e3-3c64ce4c9172"
BUNDLE_B = ROOT / "outputs/moma-r3-surface-2026-11-24/ship-index-sC9Sp2aO.js"
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
VIEWPOINT = "office-workstation (viewpoint B; round3 decrypt cross-chat + app-B RLS)"


def synth_envelope() -> str:
    return "\\x" + (secrets.token_bytes(12) + secrets.token_bytes(32)).hex()


def main() -> int:
    key_a = extract_anon_apikey()
    key_b = sorted(set(JWT_RE.findall(BUNDLE_B.read_text(encoding="utf-8", errors="replace"))))[0]
    pool_b = f"{APP_MOMA}/falcon/supabase-volc/{APP_B}/rest/v1"
    decrypt_url = f"{APP_MOMA}/falcon/supabase-crypto/decrypt"
    cli = ProbeClient(VIEWPOINT)
    findings: dict[str, object] = {}

    # ---------- 1. 解密跨 chat_id（list[dict] 正确契约） ----------
    rows_correct = [{"content": synth_envelope()}]
    cases = [
        ("D1-B-own-key", APP_B, envelope_key(APP_B), "prompts", rows_correct),
        ("D2-B-with-A-key", APP_B, envelope_key(APP_ID), "prompts", rows_correct),
        ("D3-A-with-B-key", APP_ID, envelope_key(APP_B), "prompts", rows_correct),
        ("D4-zero-uuid-admins-A-key", ZERO_UUID, envelope_key(APP_ID), "admins", rows_correct),
        ("D5-B-no-key", APP_B, None, "prompts", rows_correct),
        ("D6-bad-table-B-own-key", APP_B, envelope_key(APP_B), "round2_nonexistent_table", rows_correct),
    ]
    decrypt_rows = []
    for name, chat_id, env_key, table, rows in cases:
        body = json.dumps({"chat_id": chat_id, "table_name": table,
                           "rows": rows, "columns": None}).encode()
        h = {"Content-Type": "application/json"}
        if env_key:
            h["X-Envelope-Key"] = env_key
        rec = cli.post(f"P02F-{name}", decrypt_url, body, headers=h)
        decrypt_rows.append({
            "case": name, "http": rec.get("http"),
            "biz_status": rec.get("biz_status"), "biz_code": rec.get("biz_code"),
            "msg": rec.get("text_msg") or rec.get("text_message"),
            "data_shape": rec.get("data_shape"), "body_len": rec.get("body_len"),
            "body_sha16": (rec.get("body_sha256") or "")[:16],
        })
    findings["decrypt_cross_chat_wellformed"] = decrypt_rows

    # ---------- 2. 应用 B 池 schema 元数据（仅表名/列名/类型） ----------
    rec = cli.get("P03B-openapi-metadata", pool_b + "/", headers={"apikey": key_b})
    schema_meta: dict[str, object] = {"http": rec.get("http"), "body_len": rec.get("body_len")}
    # 单独拉一次原文做本地元数据提取（不落盘原文）
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(pool_b + "/", headers={"User-Agent": "Mozilla/5.0", "apikey": key_b})
        with urllib.request.urlopen(req, timeout=25) as r:
            spec = json.loads(r.read().decode("utf-8"))
        defs = spec.get("definitions", {})
        schema_meta["table_count"] = len(defs)
        schema_meta["tables"] = {
            name: {"columns": sorted((body.get("properties", {}) or {}).keys())[:30]}
            for name, body in defs.items() if isinstance(body, dict)
        }
        paths = spec.get("paths", {})
        schema_meta["rpc_names"] = sorted(p.split("/rpc/")[1] for p in paths if "/rpc/" in p)
    except urllib.error.HTTPError as e:
        schema_meta["http_error"] = e.code
    except Exception as exc:  # noqa: BLE001
        schema_meta["parse_error"] = type(exc).__name__
    findings["app_b_schema_metadata"] = schema_meta

    # ---------- 3. 应用 B 真实表 anon RLS 只读探测（limit=1，结构不落值） ----------
    rls_rows = []
    candidate_tables = list(schema_meta.get("tables", {}).keys())[:6]
    for table in candidate_tables:
        rec = cli.get(f"P03B-anon-read-{table}",
                      f"{pool_b}/{table}?select=*&limit=1", headers={"apikey": key_b})
        rls_rows.append({"table": table, "http": rec.get("http"),
                         "biz_code": rec.get("biz_code"), "body_len": rec.get("body_len"),
                         "data_shape": rec.get("data_shape"),
                         "msg": rec.get("text_message") or rec.get("text_msg")})
    findings["app_b_anon_rls"] = rls_rows

    out = {
        "meta": {
            "evidence_file": "r3-decrypt-crosschat-2026-11-24.json",
            "module": "round3-P02-followup/P03-appB-RLS",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": VIEWPOINT,
            "redaction": ("status/business-code/schema-metadata/shapes/lengths/sha256 only; "
                          "synthetic ciphertext; no token, cookie, PII or business raw value"),
            "request_total": len(cli.ledger), "retry_policy": "single attempt per item",
        },
        "findings": findings, "request_ledger": cli.ledger,
    }
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE_DIR / "r3-decrypt-crosschat-2026-11-24.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"evidence": str(path), "requests": len(cli.ledger)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
