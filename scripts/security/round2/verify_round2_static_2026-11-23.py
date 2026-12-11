"""二期离线静态核查（2026-11-23）：0 网络请求、不执行目标 JS、不输出凭证值。

在一轮 39 项静态复核之外新增二期关注面：
- 主站无消毒 innerHTML 水槽（MessageCard / MessageCenterDrawer）
- 全包消毒器缺席、react-markdown skipHtml 正对照
- postMessage origin 校验、应用层 WebSocket 缺席
- 豌豆上传/能力 URL、解密/渲染/MCP/Groovy 契约存在性
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SURFACE = ROOT / "outputs" / "moma-api-surface-2026-11-23"
RUNTIME = ROOT / "outputs" / "moma-app-runtime-2026-11-23"
COPY = SURFACE / "moma-copy-index.js"
MAIN = SURFACE / "moma-main-index.js"
WANDOU = SURFACE / "wandou-index.js"
OUT = ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round2" / "round2-static-verification-2026-11-23.json"

copy_text = COPY.read_text(encoding="utf-8", errors="replace")
main_text = MAIN.read_text(encoding="utf-8", errors="replace")
wandou_text = WANDOU.read_text(encoding="utf-8", errors="replace")
runtime_main = (RUNTIME / "moma-Di4whr8o.js").read_text(encoding="utf-8", errors="replace")
runtime_supa = (RUNTIME / "moma-supabase-amvMNND8.js").read_text(encoding="utf-8", errors="replace")

checks: list[dict[str, object]] = []


def check(cid: str, passed: bool, source: Path, needle: str, note: str = "") -> None:
    checks.append({
        "id": cid, "passed": bool(passed),
        "source": source.relative_to(ROOT).as_posix(), "marker": needle[:160], "note": note,
    })


# ---------- R2-01/02 主站无消毒 innerHTML 水槽 ----------
check("r2-01-messagecard-raw-innerhtml",
      '(t.item.content||"").replace(/\\n/g,"<br>")' in main_text and "innerHTML:S.value" in main_text,
      MAIN, 'content.replace(/\\n/g,"<br>") -> innerHTML:S.value',
      "MessageCard 仅做换行替换，无 HTML 消毒，服务端 content 直入 innerHTML")
check("r2-02-msgcenter-raw-innerhtml",
      "function et(P){return P?P.replace(/\\n/g,\"<br>\"):\"\"}" in main_text
      and "innerHTML:et(S.value.content)" in main_text,
      MAIN, "function et(P){return P?P.replace(/\\n/g,'<br>'):''} -> innerHTML:et(content)",
      "消息中心详情同样仅换行替换后直入 innerHTML；数据源 /messages 与 /admin/announcements")

# ---------- R2-03 消毒器缺席（应用 bundle） ----------
for label, text, src in (("copy", copy_text, COPY), ("main", main_text, MAIN),
                         ("wandou", wandou_text, WANDOU)):
    check(f"r2-03-no-sanitizer-{label}",
          all(x not in text for x in ("DOMPurify", "dompurify", "sanitizeHtml", "xss(")),
          src,
          "DOMPurify/dompurify/sanitizeHtml/xss( absent",
          "应用 bundle 内未发现任何 HTML 消毒库调用")

# ---------- R2-04 文案 App Markdown 正对照：skipHtml ----------
check("r2-04-copy-react-markdown-skip-html",
      "skipHtml:!0" in copy_text and "rehypePlugins:[Lr]" in copy_text,
      COPY, "react-markdown ... skipHtml:!0",
      "文案 App Markdown 渲染跳过原始 HTML，阻断内嵌标签（正对照）")

# ---------- R2-05 主站 postMessage 监听 origin 白名单 ----------
check("r2-05-main-message-listener-origin-check",
      "function uo(c)" in main_text and "c.origin===Bt.value" in main_text
      and "c.origin===La.value" in main_text and "contentWindow" in main_text,
      MAIN, "uo(c): c.origin===formBaseUrl.origin && c.source===iframe.contentWindow",
      "弹窗消息同时校验精确 origin 与 source 窗口引用")

# ---------- R2-06 文案 App 弹窗 postMessage 精确 origin ----------
check("r2-06-copy-popup-postmessage-exact-origin",
      "window.opener.postMessage(c,t)" in copy_text and 'const t=window.location.origin' in copy_text,
      COPY, "window.opener.postMessage(c,t) with t=window.location.origin")

# ---------- R2-07 应用层 WebSocket 缺席 ----------
check("r2-07-no-app-websocket-main", "new WebSocket" not in main_text and "wss://" not in main_text,
      MAIN, "new WebSocket/wss absent in main app bundle")
check("r2-07-no-app-websocket-wandou", "new WebSocket" not in wandou_text and "wss://" not in wandou_text,
      WANDOU, "new WebSocket/wss absent in wandou bundle; SSE used for aschat")
check("r2-07b-supabase-realtime-internal-ws-only",
      "new WebSocket" not in main_text and "wss://" in runtime_supa
      and "new WebSocket" not in copy_text,
      RUNTIME / "moma-supabase-amvMNND8.js",
      "wss only inside supabase realtime library (longpoll fallback), no app-level WS contract",
      "CSWSH 无应用层握手面；仅 Supabase Realtime 库内部实现")

# ---------- R2-08 SSE 契约 ----------
check("r2-08-wandou-sse-run-resume",
      "/api/v3/aschat/run" in wandou_text and "/api/v3/aschat/stream/resume?streamId=" in wandou_text
      and 'Accept:"text/event-stream' in wandou_text,
      WANDOU, "aschat/run + stream/resume SSE contracts")
check("r2-08b-moma-sse-resume",
      "agent/resume" in main_text and "text/event-stream" in main_text,
      MAIN, "moma agent/resume SSE contract")

# ---------- R2-09 豌豆上传与能力 URL ----------
check("r2-09-wandou-upload-contract",
      'be.post("/api/v2/note-files/upload",n,{headers:{"Content-Type":"multipart/form-data"}' in wandou_text,
      WANDOU, "POST /api/v2/note-files/upload multipart FormData(file)")
check("r2-09b-wandou-capability-omit",
      'credentials:"omit",cache:"no-store"' in wandou_text,
      WANDOU, "metadata/download capability URLs fetched credentials omit no-store")

# ---------- R2-10 解密/渲染/MCP/Groovy 契约 ----------
check("r2-10-decrypt-contract",
      "/supabase-crypto/decrypt" in copy_text and '"X-Envelope-Key":Gn(r)' in copy_text
      and "chat_id:r,table_name:s,rows:t,columns:null" in copy_text,
      COPY, "POST /supabase-crypto/decrypt envelope contract")
for cid, needle in [
    ("r2-10b-html-to-pdf", 'get("/moma_agent/html-to-pdf"'),
    ("r2-10c-html-to-pdf-shared", 'get("/moma_agent/html-to-pdf/shared"'),
    ("r2-10d-html-to-image", 'post("/moma_agent/html-to-image"'),
    ("r2-10e-custom-mcp-test", 'post("/connector/custom-mcp/test"'),
    ("r2-10f-groovy-test", 'post("/platform-api/test-groovy-filter"'),
]:
    check(cid, needle in main_text, MAIN, needle)

# ---------- R2-11 HMAC 降级与覆盖（呼应 KE-22） ----------
check("r2-11-hmac-fallback-marker", 'return"MOMA-NO-SIGN-WARNING"' in copy_text,
      COPY, "WebCrypto unavailable fallback marker")
check("r2-11b-hmac-no-delimiter", "c=`${s.toUpperCase()}${a}${r}${n}`" in copy_text,
      COPY, "signature string METHOD+path+ts+nonce without delimiters")
check("r2-11c-hmac-public-secret", 'const bt="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"' in copy_text,
      COPY, "HMAC secret is public JWT header constant")

# ---------- R2-12 管理员面 ----------
check("r2-12-admin-password-debug-route",
      '{path:"/admin/password-debug",element:e.jsx(rc,{})}' in copy_text,
      COPY, "unguarded /admin/password-debug SPA route")
check("r2-12b-admin-hash-direct-access",
      'se.from("admins").select("password_hash").eq("username",c).single()' in copy_text
      and 'se.from("admins").update({password_hash:l}).eq("username",c)' in copy_text,
      COPY, "direct admins password_hash select/update from SPA")

# ---------- R2-13 主站消息接口（innerHTML 数据源） ----------
check("r2-13-messages-api",
      'this.get("/messages",{params:t})' in main_text
      and 'this.get(`/messages/${e}`)' in main_text,
      MAIN, "/messages list + detail feeds message center innerHTML sink")
check("r2-13b-admin-announcements-api",
      'this.post("/admin/announcements",e)' in main_text,
      MAIN, "admin announcements write API (RBAC gated)")

result = {
    "meta": {
        "date": "2026-11-23",
        "mode": "offline-static-verification-round2",
        "network_requests": 0,
        "target_javascript_executed": False,
        "secret_values_emitted": False,
        "builds_on": "static-verification-2026-11-23.json (39/39 round-1 checks)",
    },
    "artifacts": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in (COPY, MAIN, WANDOU,
                            RUNTIME / "moma-Di4whr8o.js",
                            RUNTIME / "moma-supabase-amvMNND8.js")},
    "checks": checks,
    "all_checks_passed": all(c["passed"] for c in checks),
    "check_total": len(checks),
}
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"output": str(OUT), "checks": len(checks),
                  "all_passed": result["all_checks_passed"], "network_requests": 0}, ensure_ascii=False))
