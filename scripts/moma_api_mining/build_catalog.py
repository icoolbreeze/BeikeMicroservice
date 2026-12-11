# -*- coding: utf-8 -*-
"""把静态端点、网关能力、活体探测与 Falcon/豌豆历史结果汇编成交付目录。"""
from __future__ import annotations

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
MINING = ROOT / "outputs/moma-api-mining-2026-12-10"
DOCS = ROOT / "docs/moma-api-catalog-2026-12-10"
EVID = DOCS / "evidence"
DOCS.mkdir(parents=True, exist_ok=True)
EVID.mkdir(parents=True, exist_ok=True)

endpoints_doc = json.loads((MINING / "live-endpoints.json").read_text(encoding="utf-8"))
endpoints = endpoints_doc["endpoints"]
abilities_doc = json.loads((MINING / "gateway-abilities-raw.json").read_text(encoding="utf-8"))
abilities = abilities_doc["abilities"]
old_doc = json.loads((MINING / "endpoints.json").read_text(encoding="utf-8"))

# ---------------------------------------------------------------- 功能域归类
def domain_of(path: str) -> str:
    p = path
    if p.startswith("/experts") or p.startswith("/expert"):
        return "专家全生命周期"
    if p.startswith("/skill-hub") or p.startswith("/skills") or p.startswith("/skill"):
        return "技能广场与 Skill 管理"
    if p.startswith("/connector") or p.startswith("/connectors"):
        return "连接器 / MCP"
    if p.startswith("/gateway/semi-managed") or p.startswith("/web/"):
        return "应用生成 / BTG 沙箱与发布"
    if p.startswith("/gateway/ability") or p.startswith("/platform-api") \
            or p.startswith("/api-services") or p.startswith("/services-key") \
            or p.startswith("/user/api-services") or p.startswith("/user/api-keys") \
            or p.startswith("/user/platform-keys"):
        return "能力网关 / 开放平台 / 密钥"
    if p.startswith("/moma-data") or p.startswith("/ai-analysis"):
        return "数据 Agent / ChatBI / 资产分析"
    if p.startswith("/kebase") or p.startswith("/knowledge") or p.startswith("/storage") \
            or p.startswith("/documents"):
        return "知识库 / Wiki / 文件存储"
    if p.startswith("/chats") or p.startswith("/chat") or p.startswith("/messages") \
            or p.startswith("/announcements") or p.startswith("/recent-artifacts"):
        return "会话 / Agent 运行 / 消息公告"
    if p.startswith("/moma_agent") or p.startswith("/upload"):
        return "Agent 产物 / 文件上传"
    if p.startswith("/design") or p.startswith("/studio") or p.startswith("/moma/studio") \
            or p.startswith("/creator") or p.startswith("/voices") or p.startswith("/looks") \
            or p.startswith("/recording-scripts") or p.startswith("/lynx") or p.startswith("/wps"):
        return "设计 / 视频 / 数字人 / 创作工具"
    if p.startswith("/tab-display") or p.startswith("/home-hint") \
            or p.startswith("/homepage-cards") or p.startswith("/app-subscriptions") \
            or p.startswith("/public") or p.startswith("/config") \
            or p.startswith("/scheduled-tasks") or p.startswith("/cron"):
        return "门户 / 首页 / 应用订阅 / 定时任务"
    if p.startswith("/aroute") or p.startswith("/user") or p.startswith("/xiaomo-user") \
            or p.startswith("/v1/switchable-models") or p.startswith("/v1/model") \
            or p.startswith("/v1/admin/model") or p.startswith("/v1/friday-ai"):
        return "用户 / 组织 / 模型与配额"
    if p.startswith("/wechat") or p.startswith("/qywx") or p.startswith("/app/"):
        return "企业微信 / 微信 / 移动集成"
    if p.startswith("/offline"):
        return "离线集群迁移与运维"
    if p.startswith("/data-security"):
        return "数据安全扫描"
    if p.startswith("/gateway/agi-agent") or p.startswith("/v1/admin/phoenix") \
            or p.startswith("/v1/admin/redis") or p.startswith("/v1/admin/sandbox") \
            or p.startswith("/v1/admin/vip"):
        return "Phoenix / 模型网关运维"
    if p.startswith("/agentic") or p.startswith("/v2/agent") \
            or p.startswith("/lifecycle") or p.startswith("/x_user_id_config"):
        return "会话 / Agent 运行 / 消息公告"
    if p.startswith("/prd") or p.startswith("/research-versions") \
            or p.startswith("/picture-versions") or p.startswith("/versions") \
            or p.startswith("/share") or p.startswith("/shares") \
            or p.startswith("/sync-to-app"):
        return "会话产物 / 版本 / 分享"
    if p.startswith("/plan"):
        return "个人待办 / 计划"
    if p.startswith("/data-app") or p.startswith("/data-board") \
            or p.startswith("/data_sync") or p.startswith("/column-permission"):
        return "数据 Agent / ChatBI / 资产分析"
    if p.startswith("/domain-mapping") or p.startswith("/volc") \
            or p.startswith("/backups") or p.startswith("/accelerator"):
        return "应用生成 / BTG 沙箱与发布"
    if p.startswith("/manage") or p.startswith("/load-test") or p.startswith("/cuckoo"):
        return "管理后台 / 权限与治理"
    if p.startswith("/encryption-config") or p.startswith("/security"):
        return "数据安全扫描"
    if p.startswith("/customer_auth"):
        return "C 端客户认证辅助"
    if p.startswith("/im-default-expert") or p.startswith("/workbench"):
        return "专家全生命周期"
    if p.startswith("/feature") or p.startswith("/settings"):
        return "用户功能开关与设置"
    if p.startswith("/store-advisor"):
        return "门店顾问工具"
    if p.startswith("/assistant-grant") or p.startswith("/invite") \
            or p.startswith("/permission") or p.startswith("/access") \
            or p.startswith("/collaborators") or p.startswith("/members") \
            or p.startswith("/grants") or p.startswith("/policies") \
            or p.startswith("/visibility") or p.startswith("/host-mapping") \
            or p.startswith("/my-permission") or p.startswith("/transfer"):
        return "权限 / 协作 / 授权（相对路径，基址待解析）"
    if p.startswith("/v1/deploy"):
        return "应用部署与回滚"
    if p.startswith("/v1/admin/metric"):
        return "模型执行指标"
    if p.startswith("/falcon"):
        return "Falcon 轻应用 BFF"
    if p.startswith("/supabase"):
        return "Supabase / BaaS"
    if p.startswith("/admin"):
        return "管理后台 / 权限与治理"
    if p.startswith("/v1"):
        return "模型平台 / 其他 v1 接口"
    if p.startswith("/api/gateway/friday"):
        return "应用产品预览"
    return "其他 / 待解析运行时基址"


NOUN = {
    "experts": "专家", "expert": "专家", "chats": "会话", "chat": "会话",
    "messages": "消息", "announcements": "公告", "connectors": "连接器",
    "connector": "连接器", "users": "用户", "user": "用户", "orgs": "组织",
    "roles": "角色", "permissions": "权限", "access": "访问权限", "grants": "授权",
    "files": "文件", "file": "文件", "spaces": "空间", "space": "空间",
    "pages": "页面", "page": "页面", "versions": "版本", "version": "版本",
    "usage": "用量", "stats": "统计", "statistics": "统计", "feedbacks": "反馈",
    "collaborators": "协作者", "members": "成员", "teams": "团队",
    "skills": "技能", "skill": "技能", "skill-space": "技能空间",
    "skill-square": "技能广场", "skill-version": "技能版本",
    "knowledge": "知识", "wiki": "Wiki", "documents": "文档", "folders": "目录",
    "templates": "模板", "template": "模板", "design": "设计", "studio": "工作室",
    "avatars": "数字人", "voices": "声音", "video": "视频", "videos": "视频",
    "projects": "项目", "project": "项目", "deploy": "部署", "deployment": "部署",
    "serverless": "Serverless", "database": "数据库", "table": "数据表",
    "tables": "数据表", "supabase": "Supabase", "storage": "存储",
    "abilities": "能力", "ability": "能力", "policies": "策略", "visibility": "可见范围",
    "categories": "分类", "providers": "提供方", "keys": "密钥", "key": "密钥",
    "sessions": "会话", "tasks": "任务", "jobs": "任务", "runs": "运行记录",
    "reports": "报告", "report": "报告", "assets": "资产", "asset": "资产",
    "shares": "分享", "share": "分享", "invitations": "邀请", "invite": "邀请",
    "comments": "评论", "tags": "标签", "models": "模型", "model": "模型",
    "quota": "配额", "points": "积分", "config": "配置", "settings": "设置",
    "homepage": "首页", "cards": "卡片", "subscriptions": "订阅", "groups": "分组",
    "notifications": "通知", "orders": "订单", "customers": "客户", "houses": "房源",
    "house": "房源", "neighborhoods": "小区", "new_house": "新房",
}
ACTION = {
    "list": "列表", "page": "分页", "search": "搜索", "query": "查询",
    "detail": "详情", "info": "信息", "create": "创建", "add": "添加",
    "update": "更新", "edit": "编辑", "delete": "删除", "remove": "移除",
    "enable": "启用", "disable": "禁用", "start": "启动", "stop": "停止",
    "cancel": "取消", "run": "运行", "execute": "执行", "preview": "预览",
    "publish": "发布", "unpublish": "下架", "stage": "暂存", "submit": "提交",
    "approve": "审批通过", "reject": "驳回", "review": "审核", "share": "分享",
    "install": "安装", "uninstall": "卸载", "upload": "上传", "download": "下载",
    "export": "导出", "import": "导入", "sync": "同步", "scan": "扫描",
    "test": "测试", "check": "检查", "status": "状态", "history": "历史",
    "versions": "版本", "diff": "差异", "restore": "恢复", "rollback": "回滚",
    "copy": "复制", "move": "移动", "rename": "重命名", "favorite": "收藏",
    "read": "已读", "accept": "接受", "leave": "退出", "transfer": "转移",
    "rotate-key": "轮换密钥", "reset": "重置", "clear": "清空", "apply": "申请",
    "bind": "绑定", "unbind": "解绑", "connect": "连接", "disconnect": "断开",
}

EXACT_DESC = {
    "/user/info": "当前登录用户、认证状态与邀请信息",
    "/user/homepage/personal-bootstrap": "个人首页聚合：公告、吉祥物、未读消息",
    "/public/homepage/bootstrap": "公开/登录后首页聚合配置、公告与未读摘要",
    "/public/homepage/config": "首页二维码、气泡与侧边菜单配置",
    "/tab-display/my-apps": "我发布/可用的应用 Tab 列表",
    "/tab-display/mine-entries": "我的入口/应用快捷方式",
    "/tab-display/access": "当前用户是否有 Tab 展示管理权限",
    "/tab-display/overview": "Tab 展示配置总览（管理端）",
    "/experts": "GET 分页查询我的专家；POST 创建专家",
    "/experts/accessible": "专家广场：分页、关键字、排序、标签与可见性筛选",
    "/experts/recent": "最近使用的专家",
    "/experts/tags": "专家标签/分类（12 个一级分类）",
    "/experts/instantiate": "从专家模板实例化一个专家",
    "/experts/{}": "专家详情 / 更新 / 删除",
    "/experts/{}/stage": "保存专家草稿/版本",
    "/experts/{}/publish": "发布专家",
    "/experts/{}/unpublish": "下架专家",
    "/experts/{}/access": "专家访问授权列表/新增授权",
    "/experts/{}/access/batch": "批量新增专家访问授权",
    "/experts/{}/collaborators": "专家协作者列表/新增协作者",
    "/experts/{}/versions": "专家版本列表",
    "/experts/{}/versions/diff": "两个专家版本的配置差异",
    "/experts/{}/usage-stats": "专家用量统计（按起止日期与粒度）",
    "/experts/{}/usage-users": "专家使用用户明细",
    "/experts/{}/usage-chats": "专家关联会话明细",
    "/experts/{}/feedbacks": "专家反馈列表/提交反馈",
    "/experts/{}/connectors": "专家已绑定的连接器",
    "/experts/{}/api-services": "专家已授权的 API 服务",
    "/experts/{}/api-service-candidates": "可授权给专家的 API 服务候选",
    "/chats": "会话列表/创建会话；支持类型、应用类型与关键字筛选",
    "/chats/{}": "会话详情/删除",
    "/chats/{}/messages": "发送消息或获取会话消息（Agent 运行入口之一）",
    "/chats/{}/agentic/cancel": "取消 Agentic 任务",
    "/chats/{}/share": "创建/更新会话分享",
    "/chats/{}/permission": "会话权限查询/设置",
    "/chats/{}/collaborators": "会话协作者列表",
    "/chats/{}/versions": "应用/产物版本列表",
    "/chats/{}/versions/{}/diff": "版本代码/产物差异",
    "/chats/{}/lifecycle/offline": "将会话生成的应用下线",
    "/chats/{}/lifecycle/restore": "恢复已下线应用",
    "/chats/lite_app/tools": "轻应用可用工具列表",
    "/chats/lite_app/types": "轻应用类型字典",
    "/chats/lite_app/styles": "轻应用风格字典",
    "/messages": "消息/通知列表",
    "/messages/unread-summary": "未读消息按类型聚合",
    "/messages/{}/accept": "接受分享/协作类消息",
    "/messages/{}/reject": "拒绝分享/协作类消息",
    "/announcements/latest": "最新公告",
    "/announcements/read-all": "全部公告标记已读",
    "/connector/list": "连接器目录：全部、已连接、可申请及审批状态",
    "/connector/connect": "发起连接器连接/授权",
    "/connector/{}/detail": "连接器详情与配置字段",
    "/connector/{}/user-config": "保存当前用户的连接器配置",
    "/connector/custom-mcp": "自定义 MCP 列表/新增",
    "/connector/custom-mcp/test": "测试自定义 MCP 连通性与工具发现",
    "/connector/mcp/{}/interfaces": "读取指定 MCP 连接器的接口/工具清单",
    "/connector/moma-api/interfaces": "MOMA 接口连接器可用的底层接口清单",
    "/connector/hive-sql/enabled-tables": "Hive SQL 已启用表",
    "/gateway/ability/browse": "能力市场分页目录（273 个当前可见能力）",
    "/gateway/ability/detail/{}": "能力详情：输入输出 schema、提供方、鉴权与策略",
    "/gateway/ability/category/tree": "能力分类树",
    "/gateway/ability/{}/policies": "能力调用策略/限流规则",
    "/gateway/ability/{}/visibility": "能力可见范围",
    "/gateway/ability/security/token-usage": "能力 Token 用量与安全统计",
    "/platform-api/abilities": "开放 API 能力管理/列表",
    "/platform-api/test-direct": "直连测试 API 能力",
    "/platform-api/test-groovy-filter": "测试 Groovy 过滤器脚本",
    "/platform-api/generate-schema": "根据样例生成输出 schema",
    "/user/api-services": "当前用户的 API 服务/凭证列表",
    "/user/api-services/{}/rotate-key": "轮换 API 服务密钥",
    "/user/api-keys": "个人 API Key 列表/创建",
    "/skill-hub/api/v1/skill-square/list": "技能广场分页列表",
    "/skill-hub/api/v1/user-skill/installed/list": "当前用户已安装技能",
    "/skill-hub/api/v1/user-skill/install": "安装技能到个人/会话",
    "/skill-hub/api/v1/user-skill/uninstall": "卸载个人技能",
    "/skill-hub/api/v1/skill-space/list": "技能空间列表",
    "/skill-hub/api/v1/skill-config/detail": "技能配置详情",
    "/skill-hub/api/v1/skill-version/list": "技能版本列表",
    "/skill-hub/api/v1/invoke-record/list": "技能调用记录",
    "/storage/api/v1/spaces/personal/list": "个人文件空间列表",
    "/storage/api/v1/file/count": "统计空间/目录下文件与文件夹数量",
    "/storage/api/v1/file/upload": "上传文件到空间",
    "/storage/api/v1/file/download-url": "获取文件下载地址",
    "/storage/api/v1/file/preview-url": "获取文件预览地址",
    "/storage/api/v1/file/share": "创建/管理文件分享",
    "/kebase/api/v1/wiki/page": "读取 Wiki 页面内容",
    "/kebase/api/v1/wiki/pages": "Wiki 页面列表/批量操作",
    "/kebase/api/v1/wiki/navigation": "Wiki 导航树",
    "/kebase/api/v1/wiki/rules": "Wiki 整理规则",
    "/knowledge-base/documents/upload-and-parse": "上传并解析知识库文档",
    "/moma-data/odin-chart/preview": "Odin 图表数据预览/查询",
    "/moma-data/odin-chart/filter-params": "Odin 图表筛选项",
    "/moma-data/odin-chart/save-sources": "保存图表数据源配置",
    "/moma-data/cli/owner-table/rows": "按资产/表读取数据行（受列权限约束）",
    "/ai-analysis/sessions": "AI 数据分析会话列表/创建",
    "/ai-analysis/sessions/{}/messages": "分析会话消息",
    "/chats/lite_app/mention/user_resource": "轻应用 @ 提及的用户资源",
    "/moma_agent/html-to-image": "将 HTML 渲染为图片",
    "/moma_agent/html-to-pdf": "将 HTML/URL 渲染为 PDF",
    "/moma_agent/artifact/edit": "编辑 Agent 产物",
    "/moma_agent/message-ext-files/chat/{}": "查询会话产生的扩展文件/产物",
    "/moma_agent/message-ext-files/{}/download-link": "获取产物下载链接",
    "/moma_agent/message-ext-files/{}/share-token": "生成产物分享令牌",
    "/moma_agent/message-ext-files/{}/versions": "产物版本列表",
    "/design/templates": "设计模板列表/创建",
    "/design/templates/{}/use": "使用设计模板",
    "/studio/listings/lookup": "按房源编号/链接查询创作素材",
    "/studio/warm-paper/story-finalize": "暖房/温纸故事稿生成定稿",
    "/moma/studio/avatars": "数字人形象列表/创建",
    "/moma/studio/avatars/{}/voices": "数字人声音列表/配置",
    "/moma/studio/avatars/{}/photo-checks/stream": "数字人照片检测 SSE",
    "/wechat/qrcode": "生成微信小程序二维码",
    "/qywx/jssdk-config": "企业微信 JS-SDK 签名配置",
    "/aroute/users/page": "组织用户分页搜索",
    "/aroute/users/batch": "按 UCID 批量取用户信息",
    "/connector/feishu/auth": "飞书 OAuth 授权/授权状态",
    "/gateway/semi-managed/api/btg/web/project/list": "应用生成项目列表",
    "/gateway/semi-managed/api/btg/web/project/create": "创建应用生成项目",
    "/gateway/semi-managed/api/btg/web/agent/run": "启动 Agent 编码/应用生成任务",
    "/gateway/semi-managed/api/btg/web/agent/run-continue": "继续 Agent 任务",
    "/gateway/semi-managed/api/btg/web/serverless/deploy": "部署 Serverless 应用",
    "/gateway/semi-managed/api/btg/supabase/table/query": "查询 Supabase 数据表行",
    "/gateway/semi-managed/api/btg/db-admin/table/query": "查询数据库表数据",
    "/gateway/semi-managed/api/btg/upload/multipart/initiate": "初始化分片上传",
    "/moma/studio/avatars/{}": "数字人详情/更新/删除",
    "/moma/studio/avatars/{}/recording-scripts/candidates": "数字人录制脚本候选",
    "/aroute/orgs/search": "组织搜索",
    "/v1/switchable-models/user": "当前用户可切换模型列表",
    "/app-subscriptions": "应用订阅列表/分页",
    "/scheduled-tasks": "定时任务列表/创建",
    "/offline/queue-stat": "离线迁移队列统计",
    "/data-security/scan-overview": "数据安全扫描总览",
}


def auto_desc(path: str, domain: str, methods: list[str], client_methods: list[str]) -> str:
    if path in EXACT_DESC:
        return EXACT_DESC[path]
    segs = [s for s in path.split("/") if s and s != "{}"]
    drop = {"api", "v1", "v2", "v3", "admin", "skill-hub", "storage", "kebase",
            "moma-data", "gateway", "semi-managed", "btg", "moma", "studio"}
    segs = [s for s in segs if s not in drop]
    if not segs:
        return domain
    trans = []
    for s in segs[:4]:
        if s in NOUN:
            trans.append(NOUN[s])
        elif s in ACTION:
            trans.append(ACTION[s])
        elif re.fullmatch(r"[a-z][a-z0-9_\-]{1,30}", s):
            trans.append(s.replace("_", " "))
    if not trans:
        return domain
    # 末段是动作时调整为“对象 · 动作”
    return " / ".join(dict.fromkeys(trans))


MOMA_SAME_ORIGIN_ROOT_BASE = "https://moma.ke.com（同源根路径，不加 /api）"


def base_for(path: str) -> str:
    if (
        path.startswith("/skill-hub")
        or path.startswith("/storage")
        or path.startswith("/kebase")
        or path.startswith("/moma-plaza")
        or path.startswith("/gw")
        or path.startswith("/kespace")
    ):
        return MOMA_SAME_ORIGIN_ROOT_BASE
    if path.startswith("/falcon"):
        return "https://app-moma.ke.com"
    if path.startswith("/supabase"):
        return "https://prd-assistant-backend.ke.com/api"
    if path.startswith("/moma-data"):
        return "https://prd-assistant-backend.ke.com/api (直接访 moma-data.ke.com 需 OpenIAM 401)"
    if path.startswith("/v1/admin/phoenix") or path.startswith("/v1/admin/model"):
        return "模型/Phoenix 管理网关（运行时基址）"
    if path.startswith("/v1/deploy"):
        return "BTG/部署服务（运行时基址）"
    return "https://prd-assistant-backend.ke.com/api"


# ---------------------------------------------------------------- 实测状态
status_records = defaultdict(list)


def add_status(path: str, host: str, http, errno=None, note=None):
    p = path.split("?", 1)[0]
    route = "/api" if p.startswith("/api/") else "root"
    variants = {p}
    if p.startswith("/api/"):
        variants.add(p[4:])
    for v in variants:
        status_records[v].append({"host": host, "http": http, "errno": errno,
                                  "note": note, "route": route})


p1 = json.loads((MINING / "live-readonly-probe.json").read_text(encoding="utf-8"))
for t in p1["targets"]:
    add_status(t["path"], "prd-assistant-backend", t.get("http"), t.get("errno"), t.get("label"))
p2 = json.loads((MINING / "live-readonly-probe-extra.json").read_text(encoding="utf-8"))
for t in p2["targets"]:
    add_status(t["path"], "prd-assistant-backend", t.get("http"), t.get("errno"))
p3 = json.loads((MINING / "live-readonly-probe-hosts.json").read_text(encoding="utf-8"))
for t in p3["targets"]:
    add_status(t["path"], t.get("url_host", "moma.ke.com"), t.get("http"), t.get("errno"))


def status_text(path: str) -> str:
    recs = status_records.get(path)
    if not recs:
        return ""
    parts = []
    seen = set()
    for r in recs:
        host = "moma" if "moma.ke.com" in r["host"] else "backend"
        code = f"errno={r['errno']}" if r.get("errno") is not None else None
        label = f"{host}/{r.get('route', 'root')}:{r['http']}" + (f"/{code}" if code else "")
        if label in seen:
            continue
        seen.add(label)
        parts.append(label)
    return "; ".join(parts[:5])


# ---------------------------------------------------------------- 汇总行
rows = []
for e in endpoints:
    p = e["path"]
    if p.startswith("/{}") and not e["methods"]:
        continue
    if p.endswith(".html") or ".html/" in p:
        continue
    domain = domain_of(p)
    if domain == "其他 / 待解析运行时基址" and not e["methods"] and "base-tpl" not in e["kinds"]:
        continue
    methods = e["methods"]
    cm = e.get("client_methods", [])
    qp = e.get("query_params", [])
    rows.append({
        "domain": domain,
        "path": p,
        "base": base_for(p),
        "methods": ",".join(methods) if methods else "",
        "client_methods": ", ".join(cm),
        "params": ", ".join(qp),
        "desc": auto_desc(p, domain, methods, cm),
        "status": status_text(p),
        "evidence": "活体只读抽验" if status_text(p) else (
            "静态-显式调用" if methods else
            "静态-基址拼接" if "base-tpl" in e["kinds"] else "静态-字面量"),
        "sources": ", ".join(e.get("sources", [])[:3]),
        "hits": e.get("hits", 0),
    })

# 历史主站（2026-11-23）：保留当前 bundle 可能已移除的端点
for e in old_doc.get("moma_main", {}).get("endpoints", []):
    p = re.sub(r"\$\{[^}]+\}", "{}", e["path"]).split("?", 1)[0]
    if not p.startswith("/") or p.endswith(".html"):
        continue
    dom = domain_of(p)
    if dom == "其他 / 待解析运行时基址" and not e.get("methods"):
        continue
    rows.append({
        "domain": dom,
        "path": p,
        "base": base_for(p),
        "methods": ",".join(e.get("methods", [])),
        "client_methods": "",
        "params": "",
        "desc": auto_desc(p, dom, e.get("methods", []), []),
        "status": status_text(p),
        "evidence": "历史前端静态（2026-11-23）",
        "sources": "moma-main-index.js(2026-11-23)",
        "hits": e.get("count", 0),
    })

# 旧版豌豆 API
for e in old_doc.get("wandou", {}).get("endpoints", []):
    p = e["path"]
    if not p.startswith("/api/"):
        continue
    rows.append({
        "domain": "豌豆独立应用 / 房源笔记知识库",
        "path": p,
        "base": "https://wandou.ke.com",
        "methods": ",".join(e.get("methods", [])),
        "client_methods": "",
        "params": "",
        "desc": auto_desc(p, "豌豆", e.get("methods", []), []),
        "status": "",
        "evidence": "历史前端静态（2026-11-23）",
        "sources": "wandou-index.js",
        "hits": e.get("count", 0),
    })

# Falcon / 轻应用：静态 + 2026-11-20 实测
FALCON = [
    ("GET", "/falcon/city/list", "城市字典（388 城市）", "2026-11-20 实测 200；2026-12-10 复测 200"),
    ("GET", "/falcon/house/zu/house_info", "普租单套房源详情（house_id）", "2026-11-20 实测 200"),
    ("GET", "/falcon/new_house/project_sug", "新房楼盘联想（city_id/query/page_*）", "2026-11-20 签名后实测 200"),
    ("GET", "/falcon/new_house/house_info", "新房楼盘详情（pid）", "2026-11-20 实测 200"),
    ("POST", "/falcon/web_search/search", "政策/网页搜索", "2026-11-20 实测 200"),
    ("POST", "/falcon/ai_endpoints/v1/chat/completions", "文本生成/流式对话（OpenAI 兼容）", "2026-11-20 实测 200"),
    ("POST", "/falcon/ai_endpoints/v1/images/edits", "图片编辑/增强/风格化", "2026-11-20 实测 200"),
    ("GET", "/falcon/supabase-volc/<APP_ID>/auth/v1/user", "轻应用当前用户", "无令牌 401；CAS 登录后 200"),
    ("GET", "/falcon/supabase-volc/<APP_ID>/rest/v1/prompts", "轻应用提示词模板表", "2026-11-20 实测 200"),
    ("GET", "/falcon/supabase-volc/<APP_ID>/rest/v1/policy_news", "政策新闻缓存表", "2026-11-20 实测 200"),
    ("POST", "/falcon/supabase-crypto/decrypt", "Supabase 字段解密网关", "历史安全审计实测 code=0"),
    ("GET", "/falcon/aroute/users/page", "轻应用组织用户分页", "历史探测覆盖"),
    ("POST", "/falcon/cloud_vod/video_upload_batch", "腾讯云 VOD 批量上传签名/任务", "视频生成 App 静态发现"),
    ("POST", "/falcon/cloud_vod/video_list", "当前创作者视频任务列表", "视频生成 App 静态发现"),
    ("POST", "/falcon/cloud_vod/video_detail_by_task_id", "按任务查视频生成详情", "视频生成 App 静态发现"),
    ("POST", "/falcon/cloud_vod/video_delete", "删除视频任务/记录", "视频生成 App 静态发现"),
    ("POST", "/falcon/stt/tts", "语音合成（TTS）", "视频生成 App 静态发现"),
    ("GET/POST", "/falcon/expert_agent/chats", "视频 App 专家会话列表/创建", "视频生成 App 静态发现"),
    ("GET/DELETE", "/falcon/expert_agent/chats/{chat_id}", "专家会话详情/删除", "视频生成 App 静态发现"),
    ("POST", "/falcon/expert_agent/chats/{chat_id}/agentic/messages", "专家 Agent 消息流（SSE）", "视频生成 App 静态发现"),
    ("POST", "/falcon/expert_agent/chats/{chat_id}/agentic/cancel", "取消专家 Agent 任务", "视频生成 App 静态发现"),
    ("PUT", "/falcon/expert_agent/chats/{chat_id}/title", "修改专家会话标题", "视频生成 App 静态发现"),
    ("POST", "/falcon/expert_agent/upload", "专家会话文件上传", "视频生成 App 静态发现"),
]
for method, p, desc, ev in FALCON:
    rows.append({
        "domain": "Falcon 轻应用 BFF / 视频与文案",
        "path": p, "base": "https://app-moma.ke.com",
        "methods": method, "client_methods": "", "params": "",
        "desc": desc, "status": ev, "evidence": "历史实测/静态",
        "sources": "moma-copy-index.js, ship-index-sC9Sp2aO.js, moma-app-access-probe-2026-11-20.md",
        "hits": 1,
    })

# 去重：同 domain+path+methods 合并来源
merged = {}
for r in rows:
    key = (r["domain"], r["path"], r["methods"])
    if key not in merged:
        merged[key] = r
    else:
        old = merged[key]
        if r["status"] and not old["status"]:
            old["status"] = r["status"]
        if r["client_methods"] and not old["client_methods"]:
            old["client_methods"] = r["client_methods"]
        if r["params"] and not old["params"]:
            old["params"] = r["params"]
        old["hits"] += r["hits"]
rows = list(merged.values())
rows.sort(key=lambda r: (r["domain"], r["path"]))

# ---------------------------------------------------------------- 写 CSV/JSON
csv_path = DOCS / "endpoints.csv"
with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
    w = csv.DictWriter(f, fieldnames=["domain", "path", "methods", "base", "client_methods",
                                      "params", "desc", "status", "evidence", "sources", "hits"])
    w.writeheader()
    w.writerows(rows)

ability_csv = DOCS / "gateway-abilities.csv"
with ability_csv.open("w", encoding="utf-8-sig", newline="") as f:
    fields = ["providerCode", "group", "abilityName", "description", "method", "path",
              "apiUrl", "authType", "securityLevel", "rateLimitQps", "state",
              "input_fields", "output_fields"]
    w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for a in abilities:
        row = dict(a)
        row["input_fields"] = ", ".join(a.get("input_fields") or [])
        row["output_fields"] = ", ".join(a.get("output_fields") or [])
        w.writerow(row)

(DOCS / "catalog-data.json").write_text(json.dumps(
    {"generated_at": "2026-12-10", "endpoint_count": len(rows),
     "abilities_count": len(abilities), "endpoints": rows, "abilities": abilities},
    ensure_ascii=False, indent=2), encoding="utf-8")

# 复制脱敏证据
for name in ("live-readonly-probe.json", "live-readonly-probe-extra.json",
             "live-readonly-probe-hosts.json", "gateway-abilities-raw.json"):
    src = MINING / name
    if src.exists():
        (EVID / name).write_bytes(src.read_bytes())

# ---------------------------------------------------------------- 统计
domain_counts = Counter(r["domain"] for r in rows)
provider_counts = Counter(a.get("providerCode") or "?" for a in abilities)
method_counts = Counter()
for a in abilities:
    method_counts[a.get("method") or "?"] += 1
probe_2xx = sum(1 for recs in status_records.values() for r in recs if r["http"] and 200 <= r["http"] < 300)
probe_403 = sum(1 for recs in status_records.values() for r in recs if r["http"] == 403)
probe_404 = sum(1 for recs in status_records.values() for r in recs if r["http"] == 404)

print(f"rows={len(rows)} abilities={len(abilities)} providers={len(provider_counts)}")
print(f"status records 2xx={probe_2xx} 403={probe_403} 404={probe_404}")
for k, v in domain_counts.most_common():
    print(f"{k:38s} {v}")

# 供 markdown 生成器使用
summary = {
    "rows": len(rows), "abilities": len(abilities), "providers": len(provider_counts),
    "domain_counts": dict(domain_counts), "provider_counts": dict(provider_counts),
    "ability_methods": dict(method_counts),
    "probe": {"2xx": probe_2xx, "403": probe_403, "404": probe_404},
}
(DOCS / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
