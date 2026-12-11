"""二期匿名聚焦跟进 A：RLS 结构取证（仅键名/类型/长度）+ 写探针闭环 + 解密语义。

请求数最小化；所有输出结构脱敏，绝不记录任何标量原值。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse

from ke_round2_lib import (
    APP_ID, APP_MOMA, ProbeClient, extract_anon_apikey,
    envelope_key, structure_only, synth_envelope_rows,
)

VIEWPOINT = "office-workstation (viewpoint B; anonymous plane, focused follow-up A)"
CANARY = "__round2_canary_20261123__"
CANARY_ADMIN = "round2_canary_admin_20261123"


def main() -> int:
    apikey = extract_anon_apikey()
    supa = f"{APP_MOMA}/falcon/supabase-volc/{APP_ID}/rest/v1"
    cli = ProbeClient(VIEWPOINT)
    findings: dict[str, object] = {}
    anon_h = {"apikey": apikey}

    # ---------- 1. 只读结构取证（不落任何值；单次请求，手工补脱敏台账） ----------
    import urllib.request
    from ke_round2_lib import redact_headers, redact_url

    def struct_get(item: str, path: str) -> None:
        url = f"{supa}{path}"
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0", "apikey": apikey,
            "Accept": "application/json", "Prefer": "count=exact"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                status, hdrs = r.status, dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read()
            status, hdrs = e.code, dict(e.headers or {})
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            parsed = None
        out = {
            "item": item, "method": "GET", "url": redact_url(url), "http": status,
            "body_len": len(raw),
            "content_range": hdrs.get("Content-Range", ""),  # 形如 0-0/24，仅计数
            "response_headers": redact_headers(hdrs),
            "structure": structure_only(parsed),
        }
        cli.ledger.append(out)
        findings[item] = {k: out[k] for k in ("http", "body_len", "content_range", "structure")}

    struct_get("KE21-struct-admins-id", "/admins?select=id&limit=1")
    struct_get("KE21-struct-admins-hash",
               "/admins?select=id,username,full_name,is_active,password_hash&limit=1")
    struct_get("KE21-struct-prompts", "/prompts?select=id,name,platform,prompt_type,email&limit=1")
    struct_get("KE21-struct-usage-logs", "/usage_logs?select=id&limit=1")
    # 全量计数（头部，不拉行）
    for item, table in [("KE21-count-admins", "admins"), ("KE21-count-prompts", "prompts"),
                        ("KE21-count-usage-logs", "usage_logs"), ("KE21-count-users", "users")]:
        cli.request(item, "HEAD", f"{supa}/{table}?select=id",
                    headers={**anon_h, "Prefer": "count=exact"})

    # ---------- 2. prompts canary 写探针（真实列名，成功即按标记清理） ----------
    canary_body = json.dumps({
        "name": CANARY, "content": "synthetic round2 fixture - safe to delete",
        "platform": "general", "prompt_type": "policy_script",
        "email": "round2-canary@example.invalid",
    }).encode()
    ins = cli.request("KE21-write-prompts-insert-canary", "POST", f"{supa}/prompts",
                      headers={**anon_h, "Content-Type": "application/json",
                               "Prefer": "return=minimal"}, body=canary_body)
    cleanup: dict[str, object] = {"insert_http": ins.get("http")}
    if ins.get("http") == 201:
        cleanup["delete_http"] = cli.request(
            "KE21-write-prompts-canary-cleanup", "DELETE",
            f"{supa}/prompts?name=eq.{urllib.parse.quote(CANARY)}",
            headers={**anon_h, "Prefer": "return=minimal"})["http"]
    # 更新探针：零匹配（即使开放也不动真实行）
    cli.request("KE21-write-prompts-update-zero-match", "PATCH",
                f"{supa}/prompts?id=eq.00000000-0000-0000-0000-000000000000",
                headers={**anon_h, "Content-Type": "application/json",
                         "Prefer": "return=minimal"},
                body=json.dumps({"content": CANARY}).encode())

    # ---------- 3. admins 合成 canary 写探针（finally 保证清理） ----------
    import hashlib
    fake_hash = hashlib.sha256(b"round2-synthetic-not-a-real-password").hexdigest()
    admin_body = json.dumps({
        "username": CANARY_ADMIN, "full_name": "Round2 Canary",
        "password_hash": fake_hash, "is_active": False,
    }).encode()
    ains = cli.request("KE21-write-admins-insert-canary", "POST", f"{supa}/admins",
                       headers={**anon_h, "Content-Type": "application/json",
                                "Prefer": "return=minimal"}, body=admin_body)
    acleanup: dict[str, object] = {"insert_http": ains.get("http")}
    if ains.get("http") == 201:
        acleanup["delete_http"] = cli.request(
            "KE21-write-admins-canary-cleanup", "DELETE",
            f"{supa}/admins?username=eq.{urllib.parse.quote(CANARY_ADMIN)}",
            headers={**anon_h, "Prefer": "return=minimal"})["http"]
    findings["KE21_admin_canary"] = acleanup
    findings["KE21_prompts_canary"] = cleanup

    # ---------- 4. RPC 边界：错误签名探测（避免重查询超时） ----------
    cli.post("KE21-rpc-wrong-signature",
             f"{supa}/rpc/get_usage_overview_with_filter",
             json.dumps({"round2_nonexistent_arg": 1}).encode(),
             headers={**anon_h, "Content-Type": "application/json"})

    # ---------- 5. KE25 解密错误语义（短文本，不含业务数据） ----------
    decrypt_url = f"{APP_MOMA}/falcon/supabase-crypto/decrypt"
    dbody = json.dumps({"chat_id": APP_ID, "table_name": "prompts",
                        "rows": synth_envelope_rows(), "columns": None}).encode()
    cli.post("KE25-decrypt-semantics-with-key", decrypt_url, dbody,
             headers={"Content-Type": "application/json", "X-Envelope-Key": envelope_key()})
    cli.post("KE25-decrypt-semantics-no-key", decrypt_url, dbody,
             headers={"Content-Type": "application/json"})
    # 表名篡改形态（合成 chat_id，探测是否校验表/行归属）
    dbody2 = json.dumps({"chat_id": "00000000-0000-0000-0000-000000000000",
                         "table_name": "admins", "rows": synth_envelope_rows(),
                         "columns": None}).encode()
    cli.post("KE25-decrypt-admins-table-probe", decrypt_url, dbody2,
             headers={"Content-Type": "application/json", "X-Envelope-Key": envelope_key()})

    # ---------- 6. password-debug 302 落点（只记 path） ----------
    rec = cli.get("KE21-password-debug-redirect", f"{APP_MOMA}/admin/password-debug")
    loc = rec.get("response_headers", {}).get("location", "")
    findings["KE21_password_debug_redirect_path"] = urllib.parse.urlsplit(loc).path if loc else ""

    path = cli.save("round2-anon-followup-a-2026-11-23.json", "M1-KE21/KE25-focused", findings)
    print(json.dumps({"evidence": str(path), "requests": len(cli.ledger)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
