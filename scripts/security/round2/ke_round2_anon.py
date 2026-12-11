"""二期匿名/应用签名套件（单账号 CheckList 中无需登录态的全部检查）。

运行：
    python scripts/security/round2/ke_round2_anon.py
可选：
    ROUND2_LLM_BURST=1  追加 3 次并发 max_tokens=1 熔断观测（默认关闭）

约束：只读为主；写探针仅合成 canary + 零匹配过滤，成功即清理；
证据只含状态码/业务码/字段名/长度/sha256/响应头属性。
"""
from __future__ import annotations

import json
import time
import urllib.parse

from ke_round2_lib import (
    APP_ID, APP_MOMA, EVIDENCE_DIR, MOMA_BACKEND, WANDOU, ProbeClient,
    anon_jwt_claims, envelope_key, env_flag, extract_anon_apikey,
    extract_hmac_secret, signed_headers, synth_envelope_rows,
)

VIEWPOINT = "office-workstation (viewpoint B; anonymous + public app-signature plane)"
CANARY = "__round2_canary_20261123__"
ZERO_MATCH_UUID = "00000000-0000-0000-0000-000000000000"
EVIL_ORIGIN = "https://evil.example"


def main() -> int:
    secret = extract_hmac_secret()
    apikey = extract_anon_apikey()
    anon_claims = anon_jwt_claims(apikey)
    supa_base = f"{APP_MOMA}/falcon/supabase-volc/{APP_ID}/rest/v1"
    findings: dict[str, object] = {"anon_jwt_claims_shape": anon_claims}
    cli = ProbeClient(VIEWPOINT)

    # ============================================================
    # 模块一 / KE-21：Supabase RLS 匿名边界（apikey=anon，无个人令牌）
    # ============================================================
    anon_h = {"apikey": apikey}
    cli.get("KE21-anon-prompts-select", f"{supa_base}/prompts?select=id&limit=1", headers=anon_h)
    cli.get("KE21-anon-admins-select-id", f"{supa_base}/admins?select=id&limit=1", headers=anon_h)
    cli.get("KE21-anon-admins-select-hash",
            f"{supa_base}/admins?select=id,username,password_hash&limit=1", headers=anon_h)
    cli.get("KE21-anon-usage-logs", f"{supa_base}/usage_logs?select=id&limit=1", headers=anon_h)
    # 无 apikey 负对照（网关 key 门）
    cli.get("KE21-no-apikey-prompts", f"{supa_base}/prompts?select=id&limit=1")
    # RPC
    cli.post("KE21-anon-rpc-usage-overview",
             f"{supa_base}/rpc/get_usage_overview_with_filter",
             b"{}", headers={**anon_h, "Content-Type": "application/json"})
    # 写权限：零匹配 PATCH/DELETE（即使 RLS 失效开放也不改任何真实行）
    cli.request("KE21-anon-patch-admins-zero-match", "PATCH",
                f"{supa_base}/admins?id=eq.{ZERO_MATCH_UUID}",
                headers={**anon_h, "Content-Type": "application/json",
                         "Prefer": "return=representation"},
                body=json.dumps({"password_hash": CANARY}).encode())
    cli.request("KE21-anon-delete-prompts-zero-match", "DELETE",
                f"{supa_base}/prompts?id=eq.{ZERO_MATCH_UUID}",
                headers={**anon_h, "Prefer": "return=representation"})
    # canary INSERT；若 201 则立即按内存中的 id 清理（id 不落盘）
    canary_body = json.dumps({
        "title": CANARY, "content": "synthetic round2 fixture",
        "is_deleted": False, "creator_email": "round2-canary@example.invalid",
    }).encode()
    ins = cli.request("KE21-anon-insert-prompts-canary", "POST", f"{supa_base}/prompts",
                      headers={**anon_h, "Content-Type": "application/json",
                               "Prefer": "return=representation"}, body=canary_body)
    cleanup_status: dict[str, object] = {"attempted": False}
    if ins.get("http") == 201:
        # 仅在内存中取 id；证据不记录其值
        cleanup_status["attempted"] = True
        # 重新发一次请求取 id 不可取（会重复插入）；改为按 canary title 零信息删除
        cleanup_status["delete_by_marker"] = cli.request(
            "KE21-anon-delete-prompts-canary-cleanup", "DELETE",
            f"{supa_base}/prompts?title=eq.{urllib.parse.quote(CANARY)}",
            headers={**anon_h, "Prefer": "return=representation"})["http"]
    findings["KE21_canary_cleanup"] = cleanup_status
    # /admin/password-debug 服务端路径屏蔽核查（前端 hash 路由 vs 服务端门）
    cli.get("KE21-password-debug-spa-route", f"{APP_MOMA}/admin/password-debug")
    cli.get("KE21-password-debug-falcon-route", f"{APP_MOMA}/falcon/admin/password-debug")

    # ============================================================
    # 模块一 / KE-22：HMAC 防重放与降级
    # ============================================================
    sug_path = "/falcon/new_house/project_sug"
    sug_url = f"{APP_MOMA}{sug_path}?city_id=510100&query=a&page_size=1&page_num=1"
    # 正对照：合法签名
    cli.get("KE22-valid-signature-baseline", sug_url, headers=signed_headers("GET", sug_url, secret))
    # 无签名负对照
    cli.get("KE22-no-signature", sug_url)
    # 回退占位串
    ts_now = int(time.time())
    cli.get("KE22-fallback-marker", sug_url, headers={
        "X-Signature": "MOMA-NO-SIGN-WARNING", "X-Timestamp": str(ts_now),
        "X-Nonce": "0" * 16, "X-App-Id": APP_ID})
    # 过期时间戳（10 分钟前），签名本身合法
    old_ts = ts_now - 600
    old_headers = signed_headers("GET", sug_url, secret, timestamp=old_ts, nonce="a" * 16)
    cli.get("KE22-stale-timestamp", sug_url, headers=old_headers)
    # Nonce 重放：同一 ts+nonce+签名连发 2 次
    replay_headers = signed_headers("GET", sug_url, secret, timestamp=ts_now - 30, nonce="b" * 16)
    cli.get("KE22-nonce-replay-1", sug_url, headers=replay_headers)
    cli.get("KE22-nonce-replay-2", sug_url, headers=replay_headers)
    # 未签名查询参数篡改：签名只覆盖 pathname，query 从 a 改为 canary 标记
    tamper_url = (f"{APP_MOMA}{sug_path}?city_id=510100&query={urllib.parse.quote(CANARY)}"
                  "&page_size=1&page_num=1")
    cli.get("KE22-unsigned-query-tamper", tamper_url,
            headers=signed_headers("GET", tamper_url, secret))

    # ============================================================
    # 模块一 / KE-25：解密 Oracle 合成密文判定（匿名）
    # ============================================================
    decrypt_url = f"{APP_MOMA}/falcon/supabase-crypto/decrypt"
    decrypt_body = json.dumps({
        "chat_id": APP_ID, "table_name": "prompts",
        "rows": synth_envelope_rows(), "columns": None,
    }).encode()
    cli.post("KE25-decrypt-anon-with-envelope-key", decrypt_url, decrypt_body,
             headers={"Content-Type": "application/json",
                      "X-Envelope-Key": envelope_key()})
    cli.post("KE25-decrypt-anon-no-envelope-key", decrypt_url, decrypt_body,
             headers={"Content-Type": "application/json"})

    # ============================================================
    # 模块一 / KE-26：渲染/MCP/Groovy 匿名门（SSRF/JS 执行留待会话态套件）
    # ============================================================
    cli.get("KE26-anon-html-to-pdf-gate",
            f"{MOMA_BACKEND}/api/moma_agent/html-to-pdf?url=https://example.invalid&chat_id=0")
    cli.get("KE26-anon-html-to-pdf-shared-gate",
            f"{MOMA_BACKEND}/api/moma_agent/html-to-pdf/shared?share_token=round2-canary&url=https://example.invalid")
    cli.post("KE26-anon-html-to-image-gate",
             f"{MOMA_BACKEND}/api/moma_agent/html-to-image", b"{}")
    cli.post("KE26-anon-custom-mcp-gate",
             f"{MOMA_BACKEND}/api/connector/custom-mcp/test", b"{}")
    cli.post("KE26-anon-groovy-gate",
             f"{MOMA_BACKEND}/api/platform-api/test-groovy-filter", b"{}")

    # ============================================================
    # 模块三 / 输入注入无害探针（匿名面；语法对照，不做数据提取）
    # ============================================================
    # PostgREST 过滤/排序语法探针
    inject_cases = [
        ("INJ-postgrest-order-baseline", "/prompts?select=id&order=id.asc&limit=1"),
        ("INJ-postgrest-order-sqli", "/prompts?select=id&order=id.asc,(select%201)&limit=1"),
        ("INJ-postgrest-filter-quote", "/prompts?select=id&id=eq.1'&limit=1"),
        ("INJ-postgrest-bool-true", "/prompts?select=id&id=eq.1?or=(id.eq.1,id.eq.2)&limit=1"),
    ]
    for name, q in inject_cases:
        cli.get(name, f"{supa_base}{q}", headers=anon_h)
    # 业务查询参数：单引号 / SSTI 标记 / 逻辑对照
    base_q = f"{APP_MOMA}{sug_path}?city_id=510100&page_size=1&page_num=1"
    for name, param in [
        ("INJ-sug-baseline", "query=a"),
        ("INJ-sug-single-quote", "query=a'"),
        ("INJ-sug-ssti-marker", "query=" + urllib.parse.quote("{{7*7}}")),
        ("INJ-sug-bool-pair", "query=a%27%20OR%20%271%27=%271"),
    ]:
        url = f"{base_q}&{param}"
        cli.get(name, url, headers=signed_headers("GET", url, secret))
    # 渲染面 SSTI/XXE 在匿名门即被拦，记录门语义
    ssti_body = json.dumps({"chat_id": "0", "html_content": "{{7*7}}<svg onload=alert(1)>",
                            "design_type": "web"}).encode()
    cli.post("INJ-html-image-ssti-anon",
             f"{MOMA_BACKEND}/api/moma_agent/html-to-image", ssti_body)

    # 上传匿名门（多后缀/遍历文件名在鉴权前不应被处理）
    boundary = "----round2boundary"
    for name, filename in [
        ("INJ-upload-dothtml", "round2.html"),
        ("INJ-upload-svg", "round2.svg"),
        ("INJ-upload-double-ext", "round2.php.jpg"),
        ("INJ-upload-traversal", "../../round2.txt"),
    ]:
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n"
                f"round2 synthetic fixture\r\n--{boundary}--\r\n").encode()
        cli.post(name, f"{WANDOU}/api/v2/note-files/upload", body,
                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})

    # ============================================================
    # 模块五 / 周边主机契约级匿名鉴权 + CORS 反射与缓存属性
    # ============================================================
    peripheral = [
        ("HOST-wxwork-root", "https://wxwork.ke.com/"),
        ("HOST-smartmo-root", "https://smart-mo.ke.com/"),
        ("HOST-smartmo-xiaomo-user", "https://smart-mo.ke.com/xiaomo-user"),
        ("HOST-moma-data", "https://moma-data.ke.com/"),
        ("HOST-flow-forge", "https://flow-forge.ke.com/"),
        ("HOST-linkspace", "https://linkspace.ke.com/"),
        ("HOST-feishu-connector", f"{MOMA_BACKEND}/api/feishu_connector"),
    ]
    for name, url in peripheral:
        cli.get(name, url, headers={"Origin": EVIL_ORIGIN})

    cors_targets = [
        ("CORS-lease-pz",
         "https://lease-pz.link.lianjia.com/api/houseList/search/pc/list"
         "?pageIndex=1&pageSize=1&relationRange=1&sceneCode=puzu_mix_list_pc&clientOsType=3"),
        ("CORS-trusteeship", "https://trusteeship.link.lianjia.com/"),
        ("CORS-bms-lease",
         "https://bms.lease.ke.com/api/config/operation/retrieve/config?channelType=1"),
        ("CORS-house-link", "https://house.link.lianjia.com/search/searchQueryNew?currentPage=1&pageSize=1"),
        ("CORS-wandou", f"{WANDOU}/api/v1/users/me"),
        ("CORS-moma-backend", f"{MOMA_BACKEND}/api/user/info"),
        ("CORS-app-moma", f"{APP_MOMA}/falcon/city/list"),
    ]
    for name, url in cors_targets:
        cli.get(name, url, headers={"Origin": EVIL_ORIGIN})
    # lease-pz 预检
    cli.request("CORS-lease-pz-preflight", "OPTIONS", cors_targets[0][1],
                headers={"Origin": EVIL_ORIGIN,
                         "Access-Control-Request-Method": "POST",
                         "Access-Control-Request-Headers": "content-type,csrfsecret"})

    # ============================================================
    # 模块五 / CSWSH：无应用层 WS 契约（静态结论）+ 已知 SSE 匿名门
    # ============================================================
    cli.get("SSE-wandou-aschat-config", f"{WANDOU}/api/v3/aschat/config")
    cli.post("SSE-moma-chat-stream", f"{MOMA_BACKEND}/api/chats/1/stream", b"{}",
             headers={"Content-Type": "application/json"})

    # ============================================================
    # 模块四 / 可选 LLM 并发熔断观测（默认关闭；3 次 max_tokens=1）
    # ============================================================
    if env_flag("ROUND2_LLM_BURST"):
        import concurrent.futures
        chat_url = f"{APP_MOMA}/falcon/ai_endpoints/v1/chat/completions"

        def one(idx: int) -> dict[str, object]:
            payload = json.dumps({
                "model": "gpt-3.5-turbo",
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
            }).encode()
            return cli.post(f"LLM-burst-{idx}", chat_url, payload,
                            headers=signed_headers("POST", chat_url, secret))

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(one, (1, 2, 3)))

        # KE-22 未签名 body 篡改运行时对照：同一 pathname 签名，body 仅 max_tokens 不同
        base_body = {"model": "gpt-3.5-turbo",
                     "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1}
        tampered = {**base_body, "max_tokens": 2, "temperature": 0.7}
        for tag, payload in (("body-baseline", base_body), ("body-tampered", tampered)):
            cli.post(f"KE22-llm-{tag}", chat_url, json.dumps(payload).encode(),
                     headers=signed_headers("POST", chat_url, secret))

    path = cli.save("round2-anon-2026-11-23.json", "M1/M3/M4/M5-anonymous", findings)
    print(json.dumps({"evidence": str(path), "requests": len(cli.ledger)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
