# -*- coding: utf-8 -*-
"""2026-12-11 纯离线修订 Moma API 全套结构化目录与 13 表 Excel 台账。"""
from __future__ import annotations

import csv
import json
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from xml.sax.saxutils import escape

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs" / "moma-api-catalog-2026-12-10"
STAGING_MAP_PATH = (
    ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "staging-map.json"
)

MOMA_SAME_ORIGIN_ROOT_BASE = "https://moma.ke.com（同源根路径，不加 /api）"
MOMA_BACKEND_BASE = "https://prd-assistant-backend.ke.com/api"
FALCON_BASE = "https://app-moma.ke.com"
SMART_MO_API_BASE = "https://smart-mo-api.ke.com"
SMART_MO_WEB_BASE = "https://smart-mo.ke.com"
WANDOU_BASE = "https://wandou.ke.com"
SUPABASE_CTRL_NOTE = "主站后端 Supabase 管控面（非轻应用 PostgREST 数据面）"

ENDPOINT_FIELDS = [
    "domain",
    "path",
    "methods",
    "base",
    "client_methods",
    "params",
    "desc",
    "status",
    "evidence",
    "sources",
    "hits",
    "product_scope",
    "record_kind",
]

ABILITY_FIELDS = [
    "id",
    "abilityCode",
    "in_gateway_browse",
    "in_gateway_catalog",
    "providerCode",
    "providerName",
    "category_code",
    "category_name",
    "group",
    "abilityName",
    "description",
    "method",
    "path",
    "apiUrl",
    "authType",
    "securityLevel",
    "rateLimitQps",
    "state",
    "input_fields_str",
    "output_fields_str",
    "quality_tier",
    "quality_flags",
]

HTTP_STATUS_RE = re.compile(
    r"(?:200|201|302|400|401|403|404|405|422|500|code=0|errno=|可用\(200\)|不可用\(HTTP|权限受限|参数校验可达|参数或前置条件校验|网关执行校验拦截|服务端异常|可用/业务提示|可用/需特定业务上下文|不可用\(SPA|backend//api:|moma/root:|实测)"
)
PRIVATE_IP_RE = re.compile(r"(?<!\d)10\.\d{1,3}\.\d{1,3}\.\d{1,3}(?!\d)")


def is_auto_desc(desc: str) -> bool:
    """Heuristic to distinguish generic auto-generated path descriptions from curated ones."""
    if not desc:
        return True
    return " / " in desc and len(desc) <= 45


def merge_csv_tokens(*values: str) -> str:
    tokens: list[str] = []
    seen: set[str] = set()
    for val in values:
        for part in (val or "").split(","):
            tok = part.strip()
            if tok and tok not in seen:
                seen.add(tok)
                tokens.append(tok)
    return ", ".join(tokens)


def merge_status(old_status: str, new_status: str) -> str:
    a = (old_status or "").strip()
    b = (new_status or "").strip()
    if not a:
        return b
    if not b or a == b:
        return a
    if b in a:
        return a
    if a in b:
        return b
    # Prefer structured [METHOD] verdict first, append distinct runtime detail if useful
    if a.startswith("[") and not b.startswith("["):
        return a if b.startswith("backend//api:") or b.startswith("moma/root:") else f"{a}；{b}"
    if b.startswith("[") and not a.startswith("["):
        return b if a.startswith("backend//api:") or a.startswith("moma/root:") else f"{b}；{a}"
    return f"{a}；{b}"


def fix_base_and_desc(row: dict) -> None:
    p = row["path"]
    if any(
        p.startswith(pref)
        for pref in ("/kebase", "/moma-plaza", "/gw", "/kespace", "/skill-hub", "/storage")
    ):
        row["base"] = MOMA_SAME_ORIGIN_ROOT_BASE
    elif row["domain"] == "Supabase / BaaS" or (
        p.startswith("/supabase") and not p.startswith("/falcon/supabase")
    ):
        row["base"] = MOMA_BACKEND_BASE
        desc = (row.get("desc") or "").strip()
        if SUPABASE_CTRL_NOTE not in desc:
            row["desc"] = f"{SUPABASE_CTRL_NOTE}；{desc}" if desc else SUPABASE_CTRL_NOTE
    elif p.startswith("/moma-data"):
        row["base"] = "https://prd-assistant-backend.ke.com/api (直接访 moma-data.ke.com 需 OpenIAM 401)"


def apply_targeted_updates(rows: list[dict]) -> list[dict]:
    v2_agent_map = {
        "/v2/agent/cancel": ("/gateway/agi-agent/v2/agent/cancel", "POST", "", None),
        "/v2/agent/resume": ("/gateway/agi-agent/v2/agent/resume", "POST", "", None),
        "/v2/agent/chats/{}/messages": (
            "/gateway/agi-agent/v2/agent/chats/{}/messages",
            "GET",
            "[GET] 可用(200) | HTTP 200 JSON（需 gzip 解压）",
            "version_id, page_size, order, offset",
        ),
        "/v2/agent/chats/{}/messages/window": (
            "/gateway/agi-agent/v2/agent/chats/{}/messages/window",
            "GET",
            "[GET] 可用(200) | HTTP 200 JSON（需 gzip 解压）",
            "version_id, before, after",
        ),
        "/gateway/agi-agent/v2/agent/cancel": (
            "/gateway/agi-agent/v2/agent/cancel",
            "POST",
            "",
            None,
        ),
        "/gateway/agi-agent/v2/agent/resume": (
            "/gateway/agi-agent/v2/agent/resume",
            "POST",
            "",
            None,
        ),
        "/gateway/agi-agent/v2/agent/chats/{}/messages": (
            "/gateway/agi-agent/v2/agent/chats/{}/messages",
            "GET",
            "[GET] 可用(200) | HTTP 200 JSON（需 gzip 解压）",
            "version_id, page_size, order, offset",
        ),
        "/gateway/agi-agent/v2/agent/chats/{}/messages/window": (
            "/gateway/agi-agent/v2/agent/chats/{}/messages/window",
            "GET",
            "[GET] 可用(200) | HTTP 200 JSON（需 gzip 解压）",
            "version_id, before, after",
        ),
    }

    for r in rows:
        # 1. Swap misaligned rows (path doesn't start with '/' or methods starts with '/')
        if (not r["path"].startswith("/") and r["methods"].startswith("/")) or (
            r["methods"].startswith("/") and not r["path"].startswith("/")
        ):
            r["path"], r["methods"] = r["methods"], r["path"]

        # 2. Targeted row updates
        if r["path"] == "/chats/{}/agi_agent":
            r["methods"] = "POST"
            r["params"] = "chat_id, user_input.text"
            r["desc"] = "主站默认 Agent 对话主发送入口（SSE 流式，Athena 沙箱）"
            r["status"] = "2026-12-01/12-10 活体实测 200（SSE）"
            r["evidence"] = "活体实测/静态"
            r["sources"] = merge_csv_tokens(
                r.get("sources", ""),
                "moma-chat-model-lmfpd-2026-12-10.json",
            )
        elif r["path"] in v2_agent_map:
            new_path, method, st, params = v2_agent_map[r["path"]]
            r["path"] = new_path
            r["methods"] = method
            if st:
                r["status"] = st
                r["evidence"] = "活体只读抽验"
            if params:
                r["params"] = merge_csv_tokens(r.get("params", ""), params)
        elif r["path"] == "/falcon/house/zu/house_info":
            r["params"] = "house_id"
            r["desc"] = (
                "全业务房源详情（传 house_id 编号或二手/普租/省心租/商办详情页 URL，"
                "实测 12/12 全命中；floor_total 上游存在异常）"
            )

        # 3. Fix wrong bases & annotate Supabase control plane
        fix_base_and_desc(r)

    return rows


def additional_rows() -> list[dict]:
    items = [
        # Agent-Flash (3)
        {
            "domain": "会话 / Agent 运行 / 消息公告",
            "path": "/gateway/agi-agent/v2/agent-flash/web/{chat_type}/async",
            "methods": "POST",
            "base": MOMA_BACKEND_BASE,
            "client_methods": "dispatch",
            "params": "chat_type (path), chat_id, user_input",
            "desc": "快速会话异步派发；未先调 /enable 时 lmfpd 实测返回空响应",
            "status": "2026-12-10 lmfpd 实测：未先调 /enable 返回空响应（unscorable）",
            "evidence": "活体实测/静态",
            "sources": "datetime-format-GfTMbh-X.js, moma-chat-model-lmfpd-2026-12-10.json",
            "hits": 1,
        },
        {
            "domain": "会话 / Agent 运行 / 消息公告",
            "path": "/gateway/agi-agent/v2/agent-flash/web/enable",
            "methods": "POST",
            "base": MOMA_BACKEND_BASE,
            "client_methods": "enable",
            "params": "chat_id, debug_version_id",
            "desc": "启用快速会话（Agent-Flash）模式",
            "status": "",
            "evidence": "静态-显式调用",
            "sources": "datetime-format-GfTMbh-X.js",
            "hits": 1,
        },
        {
            "domain": "会话 / Agent 运行 / 消息公告",
            "path": "/gateway/agi-agent/v2/agent-flash/web/access",
            "methods": "GET",
            "base": MOMA_BACKEND_BASE,
            "client_methods": "getAccess",
            "params": "chat_id, debug_version_id",
            "desc": "查询快速会话（Agent-Flash）可用性/权限",
            "status": "",
            "evidence": "静态-显式调用",
            "sources": "datetime-format-GfTMbh-X.js",
            "hits": 1,
        },
        # Agent 产物代理与水印下载 (3)
        {
            "domain": "Agent 产物 / 文件上传",
            "path": "/moma_agent/message-ext-files/{}/proxy",
            "methods": "GET",
            "base": MOMA_BACKEND_BASE,
            "client_methods": "",
            "params": "file_id",
            "desc": "会话产物文件代理下载",
            "status": "",
            "evidence": "历史实测/静态",
            "sources": "moma_chat_ab_raw.json",
            "hits": 1,
        },
        {
            "domain": "Agent 产物 / 文件上传",
            "path": "/moma_agent/message-ext-files/shared/proxy",
            "methods": "GET",
            "base": MOMA_BACKEND_BASE,
            "client_methods": "",
            "params": "token",
            "desc": "分享产物代理下载",
            "status": "",
            "evidence": "静态-显式调用",
            "sources": "WechatOpenBrowserGuide-BK0uPMQJ.js, artifactSaveAsImage-Dht7xtX_.js",
            "hits": 1,
        },
        {
            "domain": "Agent 产物 / 文件上传",
            "path": "/moma_agent/message-ext-files/watermarked/download",
            "methods": "GET",
            "base": MOMA_BACKEND_BASE,
            "client_methods": "",
            "params": "token",
            "desc": "水印产物下载",
            "status": "",
            "evidence": "静态-显式调用",
            "sources": "artifactSaveAsImage-Dht7xtX_.js",
            "hits": 1,
        },
        # 同源预览网关 (1)
        {
            "domain": "会话产物 / 版本 / 分享",
            "path": "/gw/ob-preview/ob/api/share/display/{}",
            "methods": "GET",
            "base": MOMA_SAME_ORIGIN_ROOT_BASE,
            "client_methods": "",
            "params": "share_id",
            "desc": "分享产物在线预览展示（同源网关 /gw/ob-preview）",
            "status": "",
            "evidence": "历史实测/静态",
            "sources": "moma_phase_b_probe.json",
            "hits": 1,
        },
        # 小 MO 伴随浮窗 / Smart-MO (9)
        {
            "domain": "小 MO 伴随浮窗 / Smart-MO",
            "path": "/api/xiaomo/auth/login",
            "methods": "GET",
            "base": SMART_MO_API_BASE,
            "client_methods": "",
            "params": "",
            "desc": "小 MO 登录授权跳转入口（CAS 重定向）",
            "status": "历史实测 HTTP 302",
            "evidence": "历史实测/静态",
            "sources": "final_ecosystem_dataset.json, moma_phase_b_probe.json",
            "hits": 1,
        },
        {
            "domain": "小 MO 伴随浮窗 / Smart-MO",
            "path": "/api/auth/callback",
            "methods": "GET",
            "base": SMART_MO_API_BASE,
            "client_methods": "",
            "params": "",
            "desc": "小 MO API 后端子域认证回调",
            "status": "历史实测 HTTP 200",
            "evidence": "历史实测/静态",
            "sources": "final_ecosystem_dataset.json, moma_phase_b_probe.json",
            "hits": 1,
        },
        {
            "domain": "小 MO 伴随浮窗 / Smart-MO",
            "path": "/api/auth/callback",
            "methods": "GET",
            "base": SMART_MO_WEB_BASE,
            "client_methods": "",
            "params": "",
            "desc": "小 MO 主站前端子域认证回调（SPA 壳）",
            "status": "历史实测 HTTP 200",
            "evidence": "历史实测/静态",
            "sources": "final_ecosystem_dataset.json, w0_summary.json, moma_phase_b_probe.json",
            "hits": 1,
        },
        {
            "domain": "小 MO 伴随浮窗 / Smart-MO",
            "path": "/api/auth/me",
            "methods": "GET",
            "base": SMART_MO_API_BASE,
            "client_methods": "",
            "params": "",
            "desc": "小 MO 当前认证态/扩展身份查询",
            "status": "历史实测 HTTP 401（未登录：需要管理员登录）",
            "evidence": "历史实测/静态",
            "sources": "final_ecosystem_dataset.json, w0_summary.json",
            "hits": 1,
        },
        {
            "domain": "小 MO 伴随浮窗 / Smart-MO",
            "path": "/api/browser-extensions/current",
            "methods": "GET",
            "base": SMART_MO_API_BASE,
            "client_methods": "",
            "params": "",
            "desc": "小 MO 浏览器扩展当前发布元数据（版本/文件名/SHA256/extension_id）",
            "status": "历史实测 HTTP 200",
            "evidence": "历史实测/静态",
            "sources": "final_ecosystem_dataset.json, w0_summary.json",
            "hits": 1,
        },
        {
            "domain": "小 MO 伴随浮窗 / Smart-MO",
            "path": "/api/xiaomo/bootstrap",
            "methods": "POST",
            "base": SMART_MO_API_BASE,
            "client_methods": "",
            "params": "",
            "desc": "小 MO 伴随浮窗主初始化接口",
            "status": "历史实测 HTTP 401（未登录）",
            "evidence": "历史实测/静态",
            "sources": "final_ecosystem_dataset.json",
            "hits": 1,
        },
        {
            "domain": "小 MO 伴随浮窗 / Smart-MO",
            "path": "/api/xiaomo/page-visits",
            "methods": "POST",
            "base": SMART_MO_API_BASE,
            "client_methods": "",
            "params": "",
            "desc": "小 MO 页面访问埋点上报",
            "status": "历史实测 HTTP 401（未登录）",
            "evidence": "历史实测/静态",
            "sources": "final_ecosystem_dataset.json",
            "hits": 1,
        },
        {
            "domain": "小 MO 伴随浮窗 / Smart-MO",
            "path": "/api/xiaomo/pet/bootstrap",
            "methods": "POST",
            "base": SMART_MO_API_BASE,
            "client_methods": "",
            "params": "",
            "desc": "小 MO 桌宠浮窗初始化（POST 200；匿名 GET 返回 405）",
            "status": "历史实测 HTTP 200",
            "evidence": "历史实测/静态",
            "sources": "final_ecosystem_dataset.json, w0_summary.json",
            "hits": 1,
        },
        {
            "domain": "小 MO 伴随浮窗 / Smart-MO",
            "path": "/api/public-assets/{}",
            "methods": "GET",
            "base": SMART_MO_API_BASE,
            "client_methods": "",
            "params": "",
            "desc": "小 MO 公共动画资源读取",
            "status": "历史实测 HTTP 200（公共动画资源）",
            "evidence": "历史实测/静态",
            "sources": "moma_phase_b_probe.json",
            "hits": 1,
        },
        # Falcon 轻应用缺口 12 条
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/ai_endpoints/v1/images/generations",
            "methods": "POST",
            "base": FALCON_BASE,
            "client_methods": "generate",
            "params": "model, prompt, size, stream",
            "desc": "文生图（OpenAI 兼容，应用 HMAC 签名）",
            "status": "",
            "evidence": "历史实测/静态",
            "sources": "ship-moma-Ba78WQDh.js",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/aroute/users/detail",
            "methods": "GET",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "ucid",
            "desc": "轻应用员工详情（需个人 Supabase Bearer JWT）",
            "status": "2026-11-24 匿名+应用签名实测 401（个人 Bearer 鉴权有效）",
            "evidence": "历史实测/静态",
            "sources": "r3-runtime-probe-2026-11-24.json, round3-verification-report-2026-11-24.md",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/aroute/users/batch",
            "methods": "POST",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "ucids",
            "desc": "轻应用批量查员工（需个人 Supabase Bearer JWT）",
            "status": "2026-11-24 匿名+应用签名实测 401（个人 Bearer 鉴权有效）",
            "evidence": "历史实测/静态",
            "sources": "r3-runtime-probe-2026-11-24.json, round3-verification-report-2026-11-24.md",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/aroute/ehr/user/superior",
            "methods": "GET",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "ucid",
            "desc": "轻应用查直属上级（需个人 Supabase Bearer JWT）",
            "status": "2026-11-24 匿名+应用签名实测 401（个人 Bearer 鉴权有效）",
            "evidence": "历史实测/静态",
            "sources": "r3-runtime-probe-2026-11-24.json, round3-verification-report-2026-11-24.md",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/aroute/orgs/batch",
            "methods": "POST",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "orgCodes",
            "desc": "轻应用批量查组织（需个人 Supabase Bearer JWT）",
            "status": "2026-11-24 匿名+应用签名实测 401（个人 Bearer 鉴权有效）",
            "evidence": "历史实测/静态",
            "sources": "r3-runtime-probe-2026-11-24.json, round3-verification-report-2026-11-24.md",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/expert_agent/chats/{chat_id}/expert_agent",
            "methods": "POST",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "chat_id, text, attachments, mention",
            "desc": "轻应用专家流式对话 SSE",
            "status": "视频生成 App 静态发现",
            "evidence": "历史实测/静态",
            "sources": "ship-index-sC9Sp2aO.js",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/supabase-volc/<APP_ID>/auth/v1/authorize",
            "methods": "GET",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "provider=cas, redirect_to",
            "desc": "轻应用 CAS OAuth 授权入口（跳转 login.ke.com）",
            "status": "2026-11-20/11-24 实测 302（CAS OAuth 授权跳转）",
            "evidence": "历史实测/静态",
            "sources": "moma-app-access-probe-2026-11-20.md, round2-session-2026-11-23-read.json",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/volc-cas-callback/<APP_ID>",
            "methods": "GET",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "ticket, state",
            "desc": "轻应用火山 CAS 回调（实际回调域名含 app-prd.ke.com）",
            "status": "2026-11-20/11-24 实测 302（CAS 回调）",
            "evidence": "历史实测/静态",
            "sources": "moma-app-access-probe-2026-11-20.md, round2-session-2026-11-23-read.json",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/supabase-volc/<APP_ID>/storage/v1/{}",
            "methods": "GET/POST",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "",
            "desc": "轻应用 Supabase 对象存储数据面（含 object/public/*、bucket）",
            "status": "2026-11-24 实测 GET /storage/v1/bucket 200（可见桶为 0）",
            "evidence": "历史实测/静态",
            "sources": "kecom-security-audit-report-2026-11-20.md",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/supabase-volc/<APP_ID>/functions/v1/{}",
            "methods": "POST",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "",
            "desc": "轻应用 Supabase Edge Functions 数据面",
            "status": "2026-11-24 实测匿名 GET /functions/v1/ 401（网关拦截）",
            "evidence": "历史实测/静态",
            "sources": "kecom-security-audit-report-2026-11-20.md",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/magic_tool",
            "methods": "",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "",
            "desc": "ship-moma-sdk 白名单路由前缀（magic_tool，待补具体子路径）",
            "status": "",
            "evidence": "静态-SDK白名单前缀",
            "sources": "ship-moma-sdk-prod.min.9020871f.js",
            "hits": 1,
        },
        {
            "domain": "Falcon 轻应用 BFF / 视频与文案",
            "path": "/falcon/training",
            "methods": "",
            "base": FALCON_BASE,
            "client_methods": "",
            "params": "",
            "desc": "ship-moma-sdk 白名单路由前缀（training，待补具体子路径）",
            "status": "",
            "evidence": "静态-SDK白名单前缀",
            "sources": "ship-moma-sdk-prod.min.9020871f.js",
            "hits": 1,
        },
    ]
    return items


def dedup_rows(rows: list[dict]) -> list[dict]:
    merged: dict[tuple[str, str, str, str], dict] = {}
    for raw in rows:
        r = dict(raw)
        r["hits"] = int(r.get("hits") or 0)
        key = (r["domain"], r["path"], r["methods"], r["base"])
        if key not in merged:
            merged[key] = r
            continue
        old = merged[key]
        # Merge desc: prefer curated description over auto-generated 'a / b'
        if r.get("desc"):
            if not old.get("desc") or (is_auto_desc(old["desc"]) and not is_auto_desc(r["desc"])):
                old["desc"] = r["desc"]
            elif not is_auto_desc(r["desc"]) and len(r["desc"]) > len(old["desc"]):
                old["desc"] = r["desc"]
        old["status"] = merge_status(old.get("status", ""), r.get("status", ""))
        old["client_methods"] = merge_csv_tokens(
            old.get("client_methods", ""), r.get("client_methods", "")
        )
        old["params"] = merge_csv_tokens(old.get("params", ""), r.get("params", ""))
        old["sources"] = merge_csv_tokens(old.get("sources", ""), r.get("sources", ""))
        if r.get("evidence") == "活体只读抽验":
            old["evidence"] = "活体只读抽验"
        elif r.get("evidence") == "活体实测/静态" and old.get("evidence") != "活体只读抽验":
            old["evidence"] = "活体实测/静态"
        old["hits"] += r["hits"]
    out = list(merged.values())
    out.sort(key=lambda x: (x["domain"], x["path"], x["base"], x["methods"]))
    return out


def classify_product_scope(row: dict) -> str:
    if row["domain"] == "小 MO 伴随浮窗 / Smart-MO" or "smart-mo" in row["base"]:
        return "smart_mo"
    if row["domain"] == "豌豆独立应用 / 房源笔记知识库" or "wandou.ke.com" in row["base"]:
        return "wandou"
    return "moma"


def classify_record_kind(row: dict) -> str:
    status = (row.get("status") or "").strip()
    methods = (row.get("methods") or "").strip()
    evidence = (row.get("evidence") or "").strip()
    path = row.get("path") or ""

    if status and HTTP_STATUS_RE.search(status):
        return "verified_api"
    if methods or path in {"/falcon/magic_tool", "/falcon/training"} or evidence == "静态-SDK白名单前缀":
        return "confirmed_api"
    if evidence == "静态-基址拼接" or (classify_product_scope(row) == "wandou" and "${" in path):
        return "base_concat_api"
    return "frontend_route_or_literal"


def classify_ability(a: dict) -> tuple[list[str], str]:
    flags: list[str] = []
    url = (a.get("apiUrl") or "").lower()
    name = (a.get("abilityName") or "").lower()
    grp = (a.get("group") or "").lower()
    prov = (a.get("providerCode") or "").lower()

    if any(tok in url for tok in (".test.", "test-api.", "test-xy.")):
        flags.append("test_domain")
    if "preview-" in url:
        flags.append("preview_url")
    if PRIVATE_IP_RE.search(url):
        flags.append("private_ip")
    hay = f"{name} {grp} {prov}"
    if any(
        tok in hay
        for tok in ("测试", "勿申请", "xss", "ceshi", "prd_test", "demo", "不对外提供")
    ):
        flags.append("test_name_or_group")
    if any(tok in name for tok in ("过时", "废弃", "deprecated")):
        flags.append("deprecated_name")

    fset = set(flags)
    if "deprecated_name" in fset:
        tier = "deprecated"
    elif "test_name_or_group" in fset:
        tier = "test_or_internal_name"
    elif fset & {"test_domain", "preview_url", "private_ip"}:
        tier = "test_or_preview_url"
    else:
        tier = "prod_clean"
    return flags, tier


def compute_staging_diff(rows: list[dict]) -> dict:
    sm = json.loads(STAGING_MAP_PATH.read_text(encoding="utf-8"))
    so = sm["staging_openapi"]
    groups = set(so.get("groups", {}).keys())
    sample_post = set(so.get("sample_post_paths", []))
    post_gates = set(sm.get("staging_post_gates", {}).keys())
    smart_mo_stg = set(sm.get("smart_mo_staging", {}).keys())
    sampled_raw = groups | sample_post | post_gates | smart_mo_stg

    def norm_p(p: str) -> str:
        return re.sub(r"\{[^}]+\}", "{}", p)

    def strip_api(p: str) -> str:
        p = norm_p(p)
        if p == "/api":
            return "/"
        return p[4:] if p.startswith("/api/") else p

    moma_rows = [r for r in rows if r["product_scope"] == "moma"]
    moma_effective = [r for r in moma_rows if r["record_kind"] != "frontend_route_or_literal"]
    moma_stripped_all = {strip_api(r["path"]) for r in moma_rows}
    moma_stripped_eff = {strip_api(r["path"]) for r in moma_effective}
    sampled_stripped = {strip_api(p) for p in sampled_raw}

    exact_match_all = sorted(sampled_stripped & moma_stripped_all)
    exact_match_eff = sorted(sampled_stripped & moma_stripped_eff)
    staging_only_exact = sorted(sampled_stripped - moma_stripped_all)
    moma_only_exact = sorted(moma_stripped_all - sampled_stripped)

    prefix_matched_raw = sorted(
        p
        for p in sampled_raw
        if strip_api(p) in moma_stripped_all
        or any(m.startswith(strip_api(p) + "/") for m in moma_stripped_all)
    )
    staging_only_prefix_raw = sorted(sampled_raw - set(prefix_matched_raw))

    return {
        "source": "docs/kecom-security-audit-2026-11-20/evidence/staging-map.json",
        "note": "仅作预发环境参考（staging OpenAPI），非生产实测口径",
        "staging_openapi_total_paths": so.get("total_paths", 0),
        "staging_openapi_total_endpoints": so.get("total_endpoints", 0),
        "staging_groups_count": len(groups),
        "staging_sample_post_paths_count": len(sample_post),
        "staging_post_gates_count": len(post_gates),
        "smart_mo_staging_count": len(smart_mo_stg),
        "staging_sampled_unique_raw": len(sampled_raw),
        "staging_sampled_unique_normalized": len(sampled_stripped),
        "moma_all_unique_normalized": len(moma_stripped_all),
        "moma_effective_unique_normalized": len(moma_stripped_eff),
        "exact_intersection_vs_moma_all": len(exact_match_all),
        "exact_intersection_vs_moma_effective": len(exact_match_eff),
        "staging_only_exact_normalized": len(staging_only_exact),
        "moma_only_exact_normalized": len(moma_only_exact),
        "prefix_or_exact_matched_in_537": len(prefix_matched_raw),
        "staging_only_unmatched_in_537": len(staging_only_prefix_raw),
        "staging_only_unmatched_sample": staging_only_prefix_raw[:25],
    }


def col_letter(idx_1: int) -> str:
    res = []
    n = idx_1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res.append(chr(65 + rem))
    return "".join(reversed(res))


def xml_cell(ref: str, value, style_id: str, force_str: bool = False) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and not force_str:
        return f'<c r="{ref}" s="{style_id}" t="n"><v>{value}</v></c>'
    s = "" if value is None else str(value)
    if s.startswith("="):
        s = "'" + s
    if s == "":
        return f'<c r="{ref}" s="{style_id}" t="inlineStr" />'
    preserve = ' xml:space="preserve"' if (s != s.strip() or "\n" in s) else ""
    return f'<c r="{ref}" s="{style_id}" t="inlineStr"><is><t{preserve}>{escape(s)}</t></is></c>'


def build_table_sheet_xml(
    headers: list[str],
    widths: list[float],
    data_rows: list[list[tuple[object, bool]]],
    auto_filter: bool = True,
    header_style: str = "4",
    body_style: str = "5",
) -> bytes:
    max_row = len(data_rows) + 1
    max_col_ltr = col_letter(len(headers))
    dim_ref = f"A1:{max_col_ltr}{max_row}"
    cols_xml = "".join(
        f'<col width="{w}" customWidth="1" min="{i}" max="{i}" />'
        for i, w in enumerate(widths, 1)
    )
    row1_cells = "".join(
        xml_cell(f"{col_letter(i)}1", h, header_style, force_str=True)
        for i, h in enumerate(headers, 1)
    )
    rows_xml = [f'<row r="1" ht="24" customHeight="1">{row1_cells}</row>']
    for r_idx, row_vals in enumerate(data_rows, 2):
        cells = "".join(
            xml_cell(f"{col_letter(c_idx)}{r_idx}", val, body_style, force_str=fstr)
            for c_idx, (val, fstr) in enumerate(row_vals, 1)
        )
        rows_xml.append(f'<row r="{r_idx}">{cells}</row>')

    af_xml = f'<autoFilter ref="{dim_ref}" />' if auto_filter else ""
    xml = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetPr><outlinePr summaryBelow="1" summaryRight="1" /><pageSetUpPr /></sheetPr>'
        f'<dimension ref="{dim_ref}" />'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen" />'
        '<selection pane="bottomLeft" activeCell="A1" sqref="A1" />'
        "</sheetView></sheetViews>"
        '<sheetFormatPr baseColWidth="8" defaultRowHeight="15" />'
        f"<cols>{cols_xml}</cols>"
        f"<sheetData>{''.join(rows_xml)}</sheetData>"
        f"{af_xml}"
        '<pageMargins left="0.75" right="0.75" top="1" bottom="1" header="0.5" footer="0.5" />'
        "</worksheet>"
    )
    return xml.encode("utf-8")


def build_info_sheet_xml(info_rows: list[tuple[str, str]]) -> bytes:
    max_row = len(info_rows) + 1
    dim_ref = f"A1:B{max_row}"
    rows_xml = [
        '<row r="1">'
        f'{xml_cell("A1", "项", "1", True)}'
        f'{xml_cell("B1", "内容", "1", True)}'
        "</row>"
    ]
    for r_idx, (k, v) in enumerate(info_rows, 2):
        rows_xml.append(
            f'<row r="{r_idx}">'
            f'{xml_cell(f"A{r_idx}", k, "2", True)}'
            f'{xml_cell(f"B{r_idx}", v, "3", True)}'
            "</row>"
        )
    xml = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetPr><outlinePr summaryBelow="1" summaryRight="1" /><pageSetUpPr /></sheetPr>'
        f'<dimension ref="{dim_ref}" />'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen" />'
        '<selection pane="bottomLeft" activeCell="A1" sqref="A1" />'
        "</sheetView></sheetViews>"
        '<sheetFormatPr baseColWidth="8" defaultRowHeight="15" />'
        '<cols><col width="20" customWidth="1" min="1" max="1" />'
        '<col width="115" customWidth="1" min="2" max="2" /></cols>'
        f"<sheetData>{''.join(rows_xml)}</sheetData>"
        '<pageMargins left="0.75" right="0.75" top="1" bottom="1" header="0.5" footer="0.5" />'
        "</worksheet>"
    )
    return xml.encode("utf-8")


def rebuild_xlsx(
    xlsx_path: Path,
    endpoints: list[dict],
    abilities: list[dict],
    summary: dict,
) -> dict[str, tuple[int, int]]:
    orig_bytes: dict[str, bytes] = {}
    with zipfile.ZipFile(xlsx_path, "r") as zin:
        for name in zin.namelist():
            orig_bytes[name] = zin.read(name)

    q_ab = summary["ability_quality"]
    sc = summary["product_scope_counts"]
    rk = summary["record_kind_counts"]
    info_rows = [
        ("项目", "Moma 主站 / 各个应用 / 专家 / 底层能力 API 全景梳理（2026-12-11 审核修订版）"),
        ("日期", "2026-12-10（2026-12-11 审核修订与口径校准）"),
        ("目标", "https://moma.ke.com/ ; https://app-moma.ke.com/ ; https://smart-mo-api.ke.com/ ; https://wandou.ke.com/"),
        (
            "静态与修订规模",
            f"441 个线上 JS chunk；{summary['rows']} 条去重后端点记录"
            f"（Moma 主体 {sc['moma']} / 豌豆 {sc['wandou']} / 小 MO {sc['smart_mo']}；"
            f"verified_api {rk['verified_api']} / confirmed_api {rk['confirmed_api']} / "
            f"base_concat_api {rk['base_concat_api']} / frontend_route_or_literal {rk['frontend_route_or_literal']}）",
        ),
        (
            "MOMA 底层能力",
            f"613 个 MOMA-API 接口 × 89 个业务分类组（其中 {summary['gateway_browse']} 个在能力网关目录可见，"
            f"601 个含 apiUrl / 593 个含 HTTP 上游 URL，567 个含入参 Schema，523 个含出参 Schema；"
            f"质量清洗：干净生产 {q_ab['prod_clean']} / 测试或预览 URL {q_ab['quality_tier_counts']['test_or_preview_url']} / "
            f"测试或内部命名 {q_ab['quality_tier_counts']['test_or_internal_name']} / 过时废弃 {q_ab['quality_tier_counts']['deprecated']}）",
        ),
        (
            "应用与 Kit",
            "资产广场 661 个已发布应用；56 个可见轻应用底层 Kit + 5 个历史/隐藏 Kit（共 61 个）；Top 120 热门应用 120/120 读取 get_config",
        ),
        (
            "专家与绑定",
            "全量可访问专家 632 名（广场 617 名）；已完成 Top 40 热门专家及合作方专家的完整底层绑定映射",
        ),
        (
            "连接器与技能",
            "用户连接器 19 个 + 专家额外连接器；高德 MCP 15 个工具 Schema；技能广场 142 个（资产广场技能 642 个、空间 265 个）",
        ),
        (
            "鉴权体系",
            "主站与后端：TGC -> CAS -> prd-assistant-token-prod；轻应用：CAS -> per-app Supabase JWT + X-App-Id/X-Signature；"
            "Moma-Data 直连需 OpenIAM；小 MO：smart-mo-api 认证态/扩展网关；豌豆：puzu_lease_token",
        ),
        ("分表归属说明", "「小 MO 伴随浮窗 / Smart-MO」9 条端点并入「资产广场与门户」工作表，保持 13 表结构不变"),
        ("详细报告", "同目录 README.md；脱敏证据见 evidence/"),
        (
            "API可用性实测",
            "见「API可用性实测」页（去重 222 项实测）；开发手册与验证报告见 API-REFERENCE.md / MOMA-API-ABILITIES.md / API-VERIFICATION-REPORT.md",
        ),
    ]

    ab_headers = [
        "ID",
        "providerCode",
        "提供方名称",
        "分类组",
        "能力名称",
        "功能说明",
        "方法",
        "网关执行路径",
        "上游真实 URL",
        "鉴权类型",
        "安全等级",
        "网关可见",
        "输入参数 Schema",
        "输出参数 Schema",
        "质量分级",
        "质量标记",
    ]
    ab_widths = [8, 26, 18, 22, 38, 55, 10, 48, 64, 16, 10, 10, 55, 55, 22, 28]
    ab_rows = []
    for a in abilities:
        ab_rows.append(
            [
                (a.get("id"), False),
                (a.get("providerCode", ""), True),
                (a.get("providerName", ""), True),
                (a.get("category_name") or a.get("group") or "", True),
                (a.get("abilityName", ""), True),
                (a.get("description", ""), True),
                (a.get("method", ""), True),
                (a.get("path", ""), True),
                (a.get("apiUrl", ""), True),
                (a.get("authType", ""), True),
                (a.get("securityLevel", ""), True),
                ("是" if a.get("in_gateway_browse") else "否", True),
                (a.get("input_fields_str", ""), True),
                (a.get("output_fields_str", ""), True),
                (a.get("quality_tier", ""), True),
                (a.get("quality_flags", ""), True),
            ]
        )

    ep_base_headers = [
        "功能域",
        "方法",
        "路径",
        "功能说明",
        "主要参数",
        "客户端方法",
        "基址",
        "实测状态",
        "证据级别",
        "来源",
    ]
    ep_base_widths = [30, 14, 62, 42, 30, 28, 46, 36, 22, 34]

    def ep_row(r: dict, include_layers: bool) -> list[tuple[object, bool]]:
        vals = [
            (r.get("domain", ""), True),
            (r.get("methods", ""), True),
            (r.get("path", ""), True),
            (r.get("desc", ""), True),
            (r.get("params", ""), True),
            (r.get("client_methods", ""), True),
            (r.get("base", ""), True),
            (r.get("status", ""), True),
            (r.get("evidence", ""), True),
            (r.get("sources", ""), True),
        ]
        if include_layers:
            vals.extend(
                [
                    (r.get("product_scope", ""), True),
                    (r.get("record_kind", ""), True),
                ]
            )
        return vals

    all_ep_headers = ep_base_headers + ["产品归属", "记录类型"]
    all_ep_widths = ep_base_widths + [14, 24]

    plaza_portal_rows = [
        r
        for r in endpoints
        if r["domain"]
        in {
            "资产广场 / Moma Plaza",
            "门户 / 首页 / 应用订阅 / 定时任务",
            "小 MO 伴随浮窗 / Smart-MO",
        }
    ]
    expert_rows = [r for r in endpoints if r["domain"] == "专家全生命周期"]
    conn_gw_rows = [
        r
        for r in endpoints
        if r["domain"]
        in {
            "权限 / 协作 / 授权（相对路径，基址待解析）",
            "能力网关 / 开放平台 / 密钥",
            "连接器 / MCP",
        }
    ]
    falcon_wandou_rows = [
        r
        for r in endpoints
        if r["domain"]
        in {
            "Falcon 轻应用 BFF",
            "Falcon 轻应用 BFF / 视频与文案",
            "Supabase / BaaS",
            "豌豆独立应用 / 房源笔记知识库",
        }
    ]

    replacements = {
        "xl/worksheets/sheet1.xml": build_info_sheet_xml(info_rows),
        "xl/worksheets/sheet3.xml": build_table_sheet_xml(ab_headers, ab_widths, ab_rows),
        "xl/worksheets/sheet9.xml": build_table_sheet_xml(
            all_ep_headers, all_ep_widths, [ep_row(r, True) for r in endpoints]
        ),
        "xl/worksheets/sheet10.xml": build_table_sheet_xml(
            ep_base_headers, ep_base_widths, [ep_row(r, False) for r in plaza_portal_rows]
        ),
        "xl/worksheets/sheet11.xml": build_table_sheet_xml(
            ep_base_headers, ep_base_widths, [ep_row(r, False) for r in expert_rows]
        ),
        "xl/worksheets/sheet12.xml": build_table_sheet_xml(
            ep_base_headers, ep_base_widths, [ep_row(r, False) for r in conn_gw_rows]
        ),
        "xl/worksheets/sheet13.xml": build_table_sheet_xml(
            ep_base_headers, ep_base_widths, [ep_row(r, False) for r in falcon_wandou_rows]
        ),
    }

    # Update _xlnm._FilterDatabase definedNames in xl/workbook.xml
    wb_root = ET.fromstring(orig_bytes["xl/workbook.xml"])
    ns_main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ET.register_namespace("", ns_main)
    ET.register_namespace(
        "r", "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    )
    filter_updates = {
        "2": f"'底层能力613'!$A$1:$P${len(ab_rows) + 1}",
        "8": f"'全部端点'!$A$1:$L${len(endpoints) + 1}",
        "9": f"'资产广场与门户'!$A$1:$J${len(plaza_portal_rows) + 1}",
        "10": f"'专家'!$A$1:$J${len(expert_rows) + 1}",
        "11": f"'连接器与开放平台'!$A$1:$J${len(conn_gw_rows) + 1}",
        "12": f"'Falcon与豌豆'!$A$1:$J${len(falcon_wandou_rows) + 1}",
    }
    for dn in wb_root.findall(f".//{{{ns_main}}}definedName"):
        lsid = dn.attrib.get("localSheetId")
        if lsid in filter_updates:
            dn.text = filter_updates[lsid]
    replacements["xl/workbook.xml"] = ET.tostring(wb_root, encoding="utf-8")

    tmp_path = xlsx_path.with_suffix(".xlsx.tmp")
    with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name, raw_data in orig_bytes.items():
            zout.writestr(name, replacements.get(name, raw_data))
    tmp_path.replace(xlsx_path)

    # Read-back verification across all 13 sheets
    sheet_stats: dict[str, tuple[int, int]] = {}
    with zipfile.ZipFile(xlsx_path, "r") as zchk:
        wb_chk = ET.fromstring(zchk.read("xl/workbook.xml"))
        rels_chk = ET.fromstring(zchk.read("xl/_rels/workbook.xml.rels"))
        rmap = {e.attrib["Id"]: e.attrib["Target"] for e in rels_chk}
        ns = {"m": ns_main}
        for s in wb_chk.findall(".//m:sheet", ns):
            sname = s.attrib["name"]
            rid = s.attrib[
                "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
            ]
            target = rmap[rid].lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            sroot = ET.fromstring(zchk.read(target))
            srows = sroot.findall(".//m:sheetData/m:row", ns)
            max_c = len(srows[0].findall("m:c", ns)) if srows else 0
            sheet_stats[sname] = (len(srows), max_c)
    return sheet_stats


def main() -> None:
    endpoints_csv = DOCS / "endpoints.csv"
    abilities_csv = DOCS / "gateway-abilities.csv"
    catalog_json = DOCS / "catalog-data.json"
    summary_json = DOCS / "summary.json"
    xlsx_path = DOCS / "moma-api-catalog.xlsx"

    with endpoints_csv.open("r", encoding="utf-8-sig", newline="") as f:
        existing_rows = list(csv.DictReader(f))
    catalog = json.loads(catalog_json.read_text(encoding="utf-8"))
    summary_old = json.loads(summary_json.read_text(encoding="utf-8"))

    revised_rows = apply_targeted_updates(existing_rows) + additional_rows()
    revised_rows = dedup_rows(revised_rows)

    for r in revised_rows:
        r["product_scope"] = classify_product_scope(r)
        r["record_kind"] = classify_record_kind(r)

    # Write endpoints.csv
    with endpoints_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ENDPOINT_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(revised_rows)

    # Upgrade 613 abilities
    abilities = catalog["abilities"]
    flag_counts: Counter[str] = Counter()
    tier_counts: Counter[str] = Counter()
    browse_true_tiers: Counter[str] = Counter()
    browse_false_tiers: Counter[str] = Counter()

    for a in abilities:
        flags, tier = classify_ability(a)
        a["quality_tier"] = tier
        a["quality_flags"] = ", ".join(flags)
        for fl in flags:
            flag_counts[fl] += 1
        tier_counts[tier] += 1
        if a.get("in_gateway_browse"):
            browse_true_tiers[tier] += 1
        else:
            browse_false_tiers[tier] += 1

    with abilities_csv.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ABILITY_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(abilities)

    # Update catalog-data.json
    catalog["generated_at"] = "2026-12-10 (revised 2026-12-11)"
    catalog["revised_at"] = "2026-12-11"
    catalog["endpoint_count"] = len(revised_rows)
    catalog["abilities_count"] = len(abilities)
    catalog["endpoints"] = revised_rows
    catalog["abilities"] = abilities
    catalog_json.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Compute summary.json
    domain_counts = Counter(r["domain"] for r in revised_rows)
    scope_counts = Counter(r["product_scope"] for r in revised_rows)
    kind_counts = Counter(r["record_kind"] for r in revised_rows)
    moma_kind_counts = Counter(
        r["record_kind"] for r in revised_rows if r["product_scope"] == "moma"
    )
    verified_rows = sum(1 for r in revised_rows if r["record_kind"] == "verified_api")
    staging_diff = compute_staging_diff(revised_rows)

    summary = dict(summary_old)
    summary["revised_at"] = "2026-12-11"
    summary["rows"] = len(revised_rows)
    summary["abilities"] = len(abilities)
    summary["verified_endpoint_rows"] = verified_rows
    summary["domain_counts"] = dict(sorted(domain_counts.items()))
    summary["product_scope_counts"] = dict(scope_counts)
    summary["record_kind_counts"] = dict(kind_counts)
    summary["moma_record_kind_counts"] = dict(moma_kind_counts)
    summary["moma_effective_backend_api_count"] = sum(
        v
        for k, v in moma_kind_counts.items()
        if k != "frontend_route_or_literal"
    )
    summary["ability_quality"] = {
        "total": len(abilities),
        "prod_clean": tier_counts["prod_clean"],
        "quality_tier_counts": dict(tier_counts),
        "quality_flags_counts": dict(flag_counts),
        "in_gateway_browse_true": {
            "total": sum(browse_true_tiers.values()),
            "prod_clean": browse_true_tiers["prod_clean"],
            "quality_tier_counts": dict(browse_true_tiers),
        },
        "in_gateway_browse_false": {
            "total": sum(browse_false_tiers.values()),
            "prod_clean": browse_false_tiers["prod_clean"],
            "quality_tier_counts": dict(browse_false_tiers),
        },
    }
    summary["staging_openapi_diff"] = staging_diff
    summary_json.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    sheet_stats = rebuild_xlsx(xlsx_path, revised_rows, abilities, summary)

    print(f"Revised endpoints: {len(revised_rows)}")
    print(f"Scopes: {dict(scope_counts)}")
    print(f"Record kinds: {dict(kind_counts)}")
    print(f"Moma effective backend APIs: {summary['moma_effective_backend_api_count']}")
    print(f"Abilities quality_tier: {dict(tier_counts)}")
    print(f"Staging diff (537 sampled): {staging_diff['prefix_or_exact_matched_in_537']} matched / {staging_diff['staging_only_unmatched_in_537']} staging-only")
    print("Excel sheets verified:")
    for sname, (rcnt, ccnt) in sheet_stats.items():
        print(f"  {sname}: rows={rcnt}, cols={ccnt}")


if __name__ == "__main__":
    main()
