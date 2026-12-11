"""三期运行时主探针：P0-1 aroute 匿名门 / P0-2 跨 chat_id 隔离 / P1-5 预览与 Expert / P2-6 CORS 与配额。

全部匿名（无任何个人 Token/Cookie），仅使用发布 bundle 内的公开应用级材料；
参数全部合成/零匹配；证据只留状态码、业务码、结构形状、长度、sha256、响应头属性。
"""
from __future__ import annotations

import hashlib
import hmac as _hmac
import json
import re
import secrets
import time
import urllib.parse

from datetime import datetime, timezone

from ke_round3_lib import (
    APP_ID, APP_MOMA, EVIDENCE_DIR, EVIL_ORIGIN, EXPERT_UUID, MOMA_BACKEND,
    ROOT, ZERO_UUID, ProbeClient, envelope_key, extract_anon_apikey,
    run_hmac16, synth_envelope_rows,
)

VIEWPOINT = "office-workstation (viewpoint B; round3 anonymous runtime verification)"
HMAC_PUBLIC = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"  # 两个 bundle 共用的公开 JWT 头常量
APP_B = "5610092c-9d28-4bbf-87e3-3c64ce4c9172"
BUNDLE_B = ROOT / "outputs/moma-r3-surface-2026-11-24/ship-index-sC9Sp2aO.js"
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


def extract_b_apikey() -> str:
    text = BUNDLE_B.read_text(encoding="utf-8", errors="replace")
    return sorted(set(JWT_RE.findall(text)))[0]


def sign(method: str, pathname: str, app_id: str, *, secret: str = HMAC_PUBLIC) -> dict[str, str]:
    ts = int(time.time())
    nc = secrets.token_hex(8)
    msg = f"{method.upper()}{pathname}{ts}{nc}".encode()
    sig = _hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()
    return {"X-Signature": sig, "X-Timestamp": str(ts), "X-Nonce": nc, "X-App-Id": app_id}


def main() -> int:
    key_a = extract_anon_apikey()
    key_b = extract_b_apikey()
    cli = ProbeClient(VIEWPOINT)
    findings: dict[str, object] = {
        "app_a": {"chat_id": APP_ID, "anon_key_hmac16": run_hmac16(key_a)},
        "app_b": {"chat_id": APP_B, "anon_key_hmac16": run_hmac16(key_b)},
        "anon_keys_distinct": key_a != key_b,
    }

    # ============================================================
    # P0-1：/falcon/aroute/* 5 接口匿名鉴权门（两个应用各一轮）
    # ============================================================
    aroute_cases = [
        ("users-page", "/aroute/users/page?pageNum=1&pageSize=1"),
        ("users-detail", "/aroute/users/detail?userCode=R3CANARYUSER0"),
        ("users-batch", f"/aroute/users/batch?ids={ZERO_UUID}"),
        ("ehr-superior", f"/aroute/ehr/user/superior?ids={ZERO_UUID}"),
        ("orgs-batch", "/aroute/orgs/batch?orgCodes=R3CANARYORG000"),
    ]
    p01: dict[str, object] = {}
    for tag, app_id in (("appA", APP_ID), ("appB", APP_B)):
        rows = []
        for name, path in aroute_cases:
            url = f"{APP_MOMA}/falcon{path}"
            pn = urllib.parse.urlsplit(url).path
            rec = cli.get(f"P01-{tag}-signed-{name}", url,
                          headers={"Content-Type": "application/json", **sign("GET", pn, app_id)})
            rows.append({"case": name, "condition": "signed_app_only",
                         "http": rec.get("http"), "biz_code": {k: rec.get(k) for k in
                         ("biz_code", "biz_errno", "biz_success") if k in rec},
                         "data_shape": rec.get("data_shape"),
                         "text_message": rec.get("text_message") or rec.get("text_msg")})
        # 无任何签名/应用头负对照（仅 users/page）
        url = f"{APP_MOMA}/falcon/aroute/users/page?pageNum=1&pageSize=1"
        rec = cli.get(f"P01-{tag}-unsigned-users-page", url,
                      headers={"Content-Type": "application/json"})
        rows.append({"case": "users-page", "condition": "no_signature_no_appid",
                     "http": rec.get("http"),
                     "biz_code": {k: rec.get(k) for k in
                                  ("biz_code", "biz_errno", "biz_success") if k in rec},
                     "text_message": rec.get("text_message") or rec.get("text_msg")})
        p01[tag] = rows
    findings["P01_arote_gates"] = p01

    # ============================================================
    # P0-2：跨 chat_id 隔离（PostgREST 池 anon key 交叉 + 解密代理）
    # ============================================================
    pool_a = f"{APP_MOMA}/falcon/supabase-volc/{APP_ID}/rest/v1"
    pool_b = f"{APP_MOMA}/falcon/supabase-volc/{APP_B}/rest/v1"
    p02 = []

    def pool_get(item: str, base: str, key: str | None, query: str = "/prompts?select=id&limit=1"):
        h = {"Accept": "application/json"}
        if key:
            h["apikey"] = key
        rec = cli.get(item, base + query, headers=h)
        p02.append({"item": item, "http": rec.get("http"),
                    "biz": {k: rec.get(k) for k in ("biz_code", "biz_errno", "biz_message",
                                                    "text_detail", "text_message") if k in rec},
                    "body_len": rec.get("body_len"), "data_shape": rec.get("data_shape")})

    pool_get("P02-B-same-key-prompts", pool_b, key_b)
    pool_get("P02-B-same-key-admins", pool_b, key_b, "/admins?select=id&limit=1")
    pool_get("P02-B-same-key-usage-logs", pool_b, key_b, "/usage_logs?select=id&limit=1")
    pool_get("P02-cross-key-A-into-B", pool_b, key_a)          # A 的 anon key 打 B 的池
    pool_get("P02-cross-key-B-into-A", pool_a, key_b)          # B 的 anon key 打 A 的池
    pool_get("P02-no-key-into-B", pool_b, None)                # 无 key 门
    pool_get("P02-cross-key-A-into-B-root", pool_b, key_a, "/")  # 交叉 key 取根 OpenAPI

    decrypt_url = f"{APP_MOMA}/falcon/supabase-crypto/decrypt"

    def decrypt_case(item: str, chat_id: str, key_header: str | None, table: str = "prompts"):
        body = json.dumps({"chat_id": chat_id, "table_name": table,
                           "rows": synth_envelope_rows(), "columns": None}).encode()
        h = {"Content-Type": "application/json"}
        if key_header:
            h["X-Envelope-Key"] = key_header
        rec = cli.post(item, decrypt_url, body, headers=h)
        p02.append({"item": item, "http": rec.get("http"),
                    "biz": {k: rec.get(k) for k in ("biz_code", "biz_errno", "biz_success",
                                                    "text_message") if k in rec},
                    "body_len": rec.get("body_len"), "data_shape": rec.get("data_shape")})

    decrypt_case("P02-decrypt-B-own-key", APP_B, envelope_key(APP_B))
    decrypt_case("P02-decrypt-B-with-A-key", APP_B, envelope_key(APP_ID))   # 信封密钥与 chat_id 不匹配
    decrypt_case("P02-decrypt-zero-uuid-admins", ZERO_UUID, envelope_key(APP_ID), "admins")
    decrypt_case("P02-decrypt-B-no-key", APP_B, None)
    findings["P02_cross_chat"] = p02

    # ============================================================
    # P2-6：CORS 反射/缓存 + X-App-Id 配额绑定
    # ============================================================
    p26: dict[str, object] = {"cors": [], "quota_binding": []}
    cors_targets = [
        ("GET", f"{APP_MOMA}/falcon/aroute/users/page?pageNum=1&pageSize=1",
         sign("GET", "/falcon/aroute/users/page", APP_ID)),
        ("GET", f"{APP_MOMA}/falcon/house/zu/house_info?house_id=0",
         sign("GET", "/falcon/house/zu/house_info", APP_ID)),
        ("GET", f"{pool_b}/prompts?select=id&limit=1", {"apikey": key_b}),
    ]
    for method, url, extra in cors_targets:
        rec = cli.request(f"P26-cors-{method}-{url.split('/falcon/')[-1].split('?')[0][:40]}",
                          method, url, headers={**extra, "Origin": EVIL_ORIGIN})
        rh = rec.get("response_headers", {})
        p26["cors"].append({"url_path": urllib.parse.urlsplit(url).path, "method": method,
                            "http": rec.get("http"),
                            "acao": rh.get("access-control-allow-origin"),
                            "acac": rh.get("access-control-allow-credentials"),
                            "vary": rh.get("vary"), "cache_control": rh.get("cache-control"),
                            "csp": rh.get("content-security-policy")})
    # decrypt POST CORS
    dbody = json.dumps({"chat_id": APP_ID, "table_name": "prompts",
                        "rows": synth_envelope_rows(), "columns": None}).encode()
    rec = cli.post("P26-cors-decrypt-post", decrypt_url, dbody,
                   headers={"Content-Type": "application/json",
                            "X-Envelope-Key": envelope_key(APP_ID), "Origin": EVIL_ORIGIN})
    rh = rec.get("response_headers", {})
    p26["cors"].append({"url_path": "/falcon/supabase-crypto/decrypt", "method": "POST",
                        "http": rec.get("http"), "acao": rh.get("access-control-allow-origin"),
                        "acac": rh.get("access-control-allow-credentials"),
                        "vary": rh.get("vary"), "cache_control": rh.get("cache-control"),
                        "csp": rh.get("content-security-policy")})
    # aroute 预检
    cli.request("P26-cors-aroute-preflight", "OPTIONS",
                f"{APP_MOMA}/falcon/aroute/users/page",
                headers={"Origin": EVIL_ORIGIN,
                         "Access-Control-Request-Method": "GET",
                         "Access-Control-Request-Headers": "content-type,x-signature,x-app-id"})

    # X-App-Id 配额/租户绑定：city/list 公开端点，同一签名换 App-Id
    city_url = f"{APP_MOMA}/falcon/city/list"
    base_sig = sign("GET", "/falcon/city/list", APP_ID)
    for tag, override in [
        ("correct-app-a", {"X-App-Id": APP_ID}),
        ("foreign-app-b", {"X-App-Id": APP_B}),
        ("garbage-app-id", {"X-App-Id": ZERO_UUID}),
        ("no-app-id", {}),
    ]:
        h = {k: v for k, v in base_sig.items() if k != "X-App-Id"}
        h.update(override)
        rec = cli.get(f"P26-quota-{tag}", city_url, headers=h)
        p26["quota_binding"].append({"case": tag, "http": rec.get("http"),
                                     "biz": {k: rec.get(k) for k in
                                            ("biz_code", "biz_errno", "biz_success") if k in rec},
                                     "body_len": rec.get("body_len")})
    findings["P26_cors_quota"] = p26

    # ============================================================
    # P1-5：预览路由与 Expert 入口授权边界（匿名）
    # ============================================================
    p15 = []
    # Expert 外壳：有效 UUID vs 零 UUID（仅比对外壳可达性，数据门在 API）
    for tag, uuidv in [("valid", EXPERT_UUID), ("zero", ZERO_UUID)]:
        rec = cli.get(f"P15-expert-shell-{tag}", f"https://moma.ke.com/expert/{uuidv}")
        p15.append({"case": f"expert-shell-{tag}", "http": rec.get("http"),
                    "body_len": rec.get("body_len"),
                    "csp": rec.get("response_headers", {}).get("content-security-policy"),
                    "set_cookie_present": "set-cookie" in rec.get("response_headers", {})})
    # friday 预览网关：两个候选宿主，GET/POST 匿名
    for host in (APP_MOMA, MOMA_BACKEND):
        preview = f"{host}/api/gateway/friday/v1/product/preview"
        rec = cli.get(f"P15-preview-get-{host.split('//')[1].split('.')[0]}", preview)
        p15.append({"case": "preview-get", "host": urllib.parse.urlsplit(host).netloc,
                    "http": rec.get("http"), "body_len": rec.get("body_len"),
                    "biz": {k: rec.get(k) for k in
                            ("biz_code", "biz_errno", "text_message", "text_detail") if k in rec}})
        rec = cli.post(f"P15-preview-post-{host.split('//')[1].split('.')[0]}", preview,
                       json.dumps({"product_id": ZERO_UUID}).encode(),
                       headers={"Content-Type": "application/json"})
        p15.append({"case": "preview-post", "host": urllib.parse.urlsplit(host).netloc,
                    "http": rec.get("http"), "body_len": rec.get("body_len"),
                    "biz": {k: rec.get(k) for k in
                            ("biz_code", "biz_errno", "text_message", "text_detail") if k in rec}})
    # Expert 管理类 API 匿名门
    rec = cli.get("P15-expert-grants-anon",
                  f"{MOMA_BACKEND}/api/experts/{EXPERT_UUID}/api-services")
    p15.append({"case": "expert-management-grants-anon", "http": rec.get("http"),
                "body_len": rec.get("body_len"),
                "biz": {k: rec.get(k) for k in
                        ("biz_code", "biz_errno", "text_message") if k in rec}})
    findings["P15_preview_expert"] = p15

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    out = {
        "meta": {
            "evidence_file": "r3-runtime-probe-2026-11-24.json",
            "module": "round3-P01/P02/P15/P26-runtime",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": VIEWPOINT,
            "redaction": ("status/business-code/field-names/lengths/sha256/header-attributes "
                          "only; no token, cookie, apikey, signature, PII or business raw value"),
            "request_total": len(cli.ledger), "retry_policy": "single attempt per item",
            "identity_plane": "anonymous; no personal Bearer/Cookie attached",
        },
        "findings": findings, "request_ledger": cli.ledger,
    }
    path = EVIDENCE_DIR / "r3-runtime-probe-2026-11-24.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"evidence": str(path), "requests": len(cli.ledger)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
