# -*- coding: utf-8 -*-
"""生成 docs/moma-api-catalog-2026-12-10/README.md。"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs/moma-api-catalog-2026-12-10"
MINING = ROOT / "outputs/moma-api-mining-2026-12-10"
data = json.loads((DOCS / "catalog-data.json").read_text(encoding="utf-8"))
summary = json.loads((DOCS / "summary.json").read_text(encoding="utf-8"))
rows = data["endpoints"]
abilities = data["abilities"]

by_path = defaultdict(list)
for r in rows:
    by_path[r["path"]].append(r)


def esc(v) -> str:
    return str(v if v is not None else "").replace("|", "\\|").replace("\n", " ")


def row_for(path: str):
    rs = by_path.get(path)
    if not rs:
        return None
    methods = sorted({m for r in rs for m in (r["methods"] or "").split(",") if m})
    desc = next((r["desc"] for r in rs if r["desc"]), path)
    status = "; ".join(dict.fromkeys(r["status"] for r in rs if r["status"]))
    params = next((r["params"] for r in rs if r["params"]), "")
    return {"methods": "/".join(methods) or "—", "desc": desc, "status": status, "params": params}


def table(paths, include_params=False):
    head = "| 方法 | 路径 | 功能 |" + (" 主要参数 |" if include_params else " 实测 |")
    sep = "| --- | --- | --- |" + (" --- |" if include_params else " --- |")
    out = [head, sep]
    missing = []
    for p in paths:
        r = row_for(p)
        if not r:
            missing.append(p)
            continue
        extra = esc(r["params"]) if include_params else (esc(r["status"]) or "静态")
        out.append(f"| `{r['methods']}` | `{esc(p)}` | {esc(r['desc'])} | {extra} |")
    return "\n".join(out), missing


SECTIONS = {
    "专家全生命周期": [
        "/experts", "/experts/accessible", "/experts/recent", "/experts/tags",
        "/experts/instantiate", "/experts/{}", "/experts/{}/stage",
        "/experts/{}/publish", "/experts/{}/unpublish", "/experts/{}/access",
        "/experts/{}/collaborators", "/experts/{}/versions",
        "/experts/{}/versions/diff", "/experts/{}/usage-stats",
        "/experts/{}/usage-users", "/experts/{}/feedbacks",
        "/experts/{}/connectors", "/experts/{}/api-services",
        "/experts/{}/api-service-candidates",
    ],
    "会话 / Agent / 产物": [
        "/chats", "/chats/{}", "/chats/{}/messages", "/chats/{}/agentic/cancel",
        "/chats/{}/share", "/chats/{}/permission", "/chats/{}/collaborators",
        "/chats/{}/versions", "/chats/{}/versions/{}/diff",
        "/chats/{}/lifecycle/offline", "/chats/{}/lifecycle/restore",
        "/chats/lite_app/tools", "/chats/lite_app/types",
        "/chats/lite_app/mention/user_resource", "/messages",
        "/messages/unread-summary", "/messages/{}/accept", "/announcements/latest",
        "/moma_agent/html-to-image", "/moma_agent/html-to-pdf",
        "/moma_agent/artifact/edit", "/moma_agent/message-ext-files/chat/{}",
        "/moma_agent/message-ext-files/{}/download-link",
        "/moma_agent/message-ext-files/{}/share-token",
        "/moma_agent/message-ext-files/{}/versions",
    ],
    "连接器 / MCP": [
        "/connector/list", "/connector/connect", "/connector/{}/detail",
        "/connector/{}/user-config", "/connector/custom-mcp",
        "/connector/custom-mcp/test", "/connector/mcp/{}/interfaces",
        "/connector/moma-api/interfaces", "/connector/hive-sql/enabled-tables",
        "/connector/feishu/auth",
    ],
    "能力网关 / 开放平台": [
        "/gateway/ability/browse", "/gateway/ability/detail/{}",
        "/gateway/ability/category/tree", "/gateway/ability/{}/policies",
        "/gateway/ability/{}/visibility", "/gateway/ability/security/token-usage",
        "/platform-api/abilities", "/platform-api/test-direct",
        "/platform-api/test-groovy-filter", "/platform-api/generate-schema",
        "/user/api-services", "/user/api-services/{}/rotate-key", "/user/api-keys",
    ],
    "技能 / 知识 / 存储": [
        "/skill-hub/api/v1/skill-square/list",
        "/skill-hub/api/v1/user-skill/installed/list",
        "/skill-hub/api/v1/user-skill/install",
        "/skill-hub/api/v1/user-skill/uninstall",
        "/skill-hub/api/v1/skill-space/list",
        "/skill-hub/api/v1/skill-config/detail",
        "/skill-hub/api/v1/skill-version/list",
        "/skill-hub/api/v1/invoke-record/list",
        "/storage/api/v1/spaces/personal/list", "/storage/api/v1/file/count",
        "/storage/api/v1/file/upload", "/storage/api/v1/file/download-url",
        "/storage/api/v1/file/preview-url", "/storage/api/v1/file/share",
        "/kebase/api/v1/wiki/page", "/kebase/api/v1/wiki/pages",
        "/kebase/api/v1/wiki/navigation", "/kebase/api/v1/wiki/rules",
        "/knowledge-base/documents/upload-and-parse",
    ],
    "数据 / 应用生成": [
        "/moma-data/odin-chart/preview", "/moma-data/odin-chart/filter-params",
        "/moma-data/odin-chart/save-sources", "/moma-data/cli/owner-table/rows",
        "/ai-analysis/sessions", "/ai-analysis/sessions/{}/messages",
        "/gateway/semi-managed/api/btg/web/project/list",
        "/gateway/semi-managed/api/btg/web/project/create",
        "/gateway/semi-managed/api/btg/web/agent/run",
        "/gateway/semi-managed/api/btg/web/agent/run-continue",
        "/gateway/semi-managed/api/btg/web/serverless/deploy",
        "/gateway/semi-managed/api/btg/supabase/table/query",
        "/gateway/semi-managed/api/btg/db-admin/table/query",
        "/gateway/semi-managed/api/btg/upload/multipart/initiate",
    ],
    "设计 / 视频 / 数字人": [
        "/design/templates", "/design/templates/{}/use",
        "/studio/listings/lookup", "/studio/warm-paper/story-finalize",
        "/moma/studio/avatars", "/moma/studio/avatars/{}",
        "/moma/studio/avatars/{}/voices",
        "/moma/studio/avatars/{}/photo-checks/stream",
        "/moma/studio/avatars/{}/recording-scripts/candidates",
    ],
    "用户 / 门户 / 管理": [
        "/user/info", "/user/homepage/personal-bootstrap",
        "/public/homepage/bootstrap", "/public/homepage/config",
        "/tab-display/my-apps", "/tab-display/mine-entries", "/tab-display/access",
        "/tab-display/overview", "/aroute/users/page", "/aroute/users/batch",
        "/aroute/orgs/search", "/v1/switchable-models/user",
        "/app-subscriptions", "/scheduled-tasks", "/offline/queue-stat",
        "/data-security/scan-overview",
    ],
}

missing_all = {}
rendered = {}
for name, paths in SECTIONS.items():
    md, missing = table(paths, include_params=(name in {"专家全生命周期", "连接器 / MCP", "能力网关 / 开放平台"}))
    rendered[name] = md
    if missing:
        missing_all[name] = missing

# 连接器/专家实际清单
probe = json.loads((MINING / "live-readonly-probe.json").read_text(encoding="utf-8"))


def samples(label, list_path="data.connectors"):
    for t in probe["targets"]:
        if t["label"] != label:
            continue
        for lst in t.get("lists", []):
            if lst["path"] == list_path:
                return [s.get("name") for s in lst.get("samples", []) if s.get("name")]
    return []


connector_names = samples("connectors", "data.connectors")
expert_names = samples("experts_accessible", "data.experts")
tag_names = samples("experts_tags", "data")

# 提供方分布
providers = Counter(a.get("providerCode") or "?" for a in abilities)
provider_rows = "\n".join(
    f"| `{esc(k)}` | {v} |" for k, v in providers.most_common(20)
)

# 每个 provider 取一个能力做样例
seen_p = set()
ability_examples = []
for a in abilities:
    p = a.get("providerCode") or "?"
    if p in seen_p:
        continue
    seen_p.add(p)
    ability_examples.append(a)
ability_example_rows = "\n".join(
    f"| {esc(a.get('abilityName'))} | `{esc(a.get('providerCode'))}` | "
    f"`{esc(a.get('method'))}` | `{esc(a.get('apiUrl') or a.get('path'))}` |"
    for a in ability_examples[:22]
)

# 实测表
live_rows = []
for t in probe["targets"]:
    if t["label"] in {"user_info", "personal_bootstrap", "public_bootstrap", "my_apps",
                      "mine_entries", "experts", "experts_accessible", "experts_tags",
                      "connectors", "gateway_abilities", "platform_categories",
                      "design_templates", "messages_unread", "recent_artifacts",
                      "chats_history", "models", "ai_sessions", "admin_experts"}:
        live_rows.append(
            f"| `{t['path']}` | {t.get('http')} | {t.get('errno', '—')} | {t.get('body_len')} |"
        )

domain_rows = "\n".join(
    f"| {esc(k)} | {v} |" for k, v in sorted(summary["domain_counts"].items(), key=lambda kv: -kv[1])
)

report = f"""# Moma 主站 / 专家 / 应用底层 API 功能梳理

日期：2026-12-10。目标：`https://moma.ke.com/`、`https://app-moma.ke.com/` 及其关联后端。
方式：当前线上前端静态挖掘 + 历史 bundle 交叉 + 现有凭证 CAS 复用后的只读 GET 抽验 + 网关能力目录分页拉取。
本文是接口功能地图，不是厂商正式 OpenAPI 契约；路径、参数与权限可能随发布变化。

## 1. 结论速览

- 当前抓取入口为 `main-CiYy2b4u.js`，共分析 **441 个业务 chunk**；合并历史主站、文案 App、视频 App、豌豆与本轮结果后，底表有 **{summary['rows']} 条路径记录**（含少量相对路径和待解析基址项）。
- 专家平台是一套完整的 CRUD/发布/版本/协作者/访问授权/用量反馈体系，核心前缀为 `/experts`、`/chats`、`/connector`、`/skill-hub`、`/storage`、`/kebase`。
- 对“专家/应用实际能调用哪些业务 API”，最直接的主数据是 **能力网关目录**：当前账号可见 **{summary['abilities']} 个能力、{summary['providers']} 个提供方代码**，统一执行路径为 `/api/ability/execute/u_<owner>_<hash>`，目录中保留真实上游 URL、方法、说明和输入输出 schema 字段。
- `GET /api/connector/list` 实测返回 **19 个连接器**，其中 **5 个已连接、14 个可申请**；包括 MOMA 接口、高德地图、TTS、贝壳 AI 开放平台、豌豆、Get笔记、IMA、AOE-HOME、新房千智、飞书、企业微信、腾讯会议、DataXAPI、ASR 等。
- 专家广场热门第一页返回 20 个专家，标签 **12 类**：房产经纪、家装业务、客户服务、营销推广、数据分析、文案写作、图像生成、设计与创意、应用生成、办公效率、法务合规、培训学习。
- 当前账号的 `/tab-display/my-apps` 与 `/tab-display/mine-entries` 为空数组；这是“我的应用/入口”状态，不能据此推断平台没有应用。应用订阅、首页卡片、轻应用工具和专家广场是另外的发现入口。
- 管理端接口（如 `/api/admin/experts`、`/api/admin/connectors`）当前账号实测 **403**；普通用户只读接口多数 `errno=0`。所有写操作、模型生成、跨对象越权均未执行。

## 2. 服务与前缀

| 入口/服务 | 典型前缀 | 说明 |
| --- | --- | --- |
| `moma.ke.com` | `/api/...` | 主站同源网关；核心业务后端为 `prd-assistant-backend.ke.com` |
| `prd-assistant-backend.ke.com` | `/api/user`、`/api/experts`、`/api/chats`、`/api/connector` 等 | 主后端；CAS 回调 `/login` 后种下 `prd-assistant-token-prod` |
| `moma.ke.com/skill-hub` | `/skill-hub/api/v1/...` | 技能服务，**不再额外加 `/api`**；实测 200 |
| `moma.ke.com/storage` | `/storage/api/v1/...` | 文件/空间服务，**不再额外加 `/api`**；实测路由可达 |
| `app-moma.ke.com` | `/falcon/...` | 轻应用 BFF：城市、房源、新房、搜索、AI 生成、VOD、TTS、专家 Agent |
| `app-moma.ke.com/falcon/supabase-volc/<APP_ID>` | `/auth/v1`、`/rest/v1`、`/storage/v1` | 每个轻应用的 Supabase 认证/数据表/存储 |
| `smart-mo.ke.com` | `/xiaomo-user`、`/xiaomo-pet` | 小墨用户/桌宠相关服务 |
| `wandou.ke.com` | `/api/v1`、`/api/v2`、`/api/v3` | 豌豆独立应用：房源、客源、笔记、知识库、AsChat |
| 能力上游 | `i.data.api.lianjia.com`、`invoke.flow-forge.ke.com`、`preview-design-anything.ke.com` 等 | 由能力网关目录中的 `apiUrl` 给出，不直接暴露给前端统一域名 |

## 3. 功能域分布

| 功能域 | 路径记录数 |
| --- | ---: |
{domain_rows}

完整逐条记录见 [endpoints.csv](endpoints.csv) 与 [moma-api-catalog.xlsx](moma-api-catalog.xlsx)；其中“静态-字面量/相对路径”需要结合运行时 baseURL 再确认，不能直接当成可调用端点。表中的“主要参数”来自调用点附近的静态提取，可能混入相邻方法参数，实际请求以能力 schema 或服务端校验为准。

## 4. 专家全生命周期

{rendered['专家全生命周期']}

补充：

- 专家广场列表参数包括 `page`、`page_size`、`keyword`、`sort_by`、`visibility`、`tag_id`、`source`；“我的专家”和“最近使用”同样支持分页/关键字。
- 热门专家样例（第一页）：{('、'.join(expert_names))}。
- 专家版本 diff、协作者、访问授权、反馈回复、用量用户/会话等接口都带有明显的对象级 ID，复用时应只传当前账号有权访问的专家 ID。
- 本轮对前 3 个热门专家请求 `/experts/{{id}}/connectors` 均返回 `data=null`，`/api-services` 返回 403；因此“逐个专家的完整工具绑定”只确认了接口位置，未展开全量绑定关系。

## 5. 会话、Agent 运行与产物

{rendered['会话 / Agent / 产物']}

会话创建还观察到 `Idempotency-Key` 请求头；Agent 流式响应主要采用 SSE。`/chats/{{}}/messages`、`/chats/{{}}/agentic/cancel` 等属于会改变会话状态或触发模型运行的接口，本次只整理协议，未发送新对话。

## 6. 连接器、MCP 与开放平台

{rendered['连接器 / MCP']}

### 当前连接器清单

{', '.join(connector_names)}。

## 7. 能力网关：专家/应用真正可调用的底层业务 API

`GET /api/gateway/ability/browse` 的返回项包含：

- 身份与展示：`abilityCode`、`abilityName`、`description`、`group`、`providerCode/providerName`；
- 调用信息：`method`、`path`、`apiUrl`、`authType`、`rateLimitQps`；
- 契约：`input`、`output`（JSON Schema 字段）、示例（本目录未保留示例值）；
- 治理：`state`、`submitStatus`、`userStatus`、`securityLevel`、可见性与审批信息。

`GET /api/platform-api/categories` 另返回 **134 个 API 分类**（`categoryCode/categoryName`），可作为能力目录的二级分类索引。

当前账号可见能力的提供方 Top 20：

| providerCode | 能力数 |
| --- | ---: |
{provider_rows}

每个提供方抽取一个代表能力：

| 能力 | provider | 方法 | 上游 URL（已去 query） |
| --- | --- | --- | --- |
{ability_example_rows}

全部 273 条见 [gateway-abilities.csv](gateway-abilities.csv) 和 Excel 的“底层能力273”页。调用入口不是直接请求 `apiUrl`，而是经能力网关的 `/api/ability/execute/u_*`；请求体/查询参数按对应能力的 `input` schema 组装，并应先选 1 个只读能力做受控验证。

## 8. 技能、知识库与文件存储

{rendered['技能 / 知识 / 存储']}

技能服务还包含技能包、空间成员/角色、版本回滚、安装统计、调用记录、审批、扫描与优化等接口；存储服务包含空间配额、分享、WPS 预览、文件锁、版本与权限约束。知识库则分 `/kebase/api/v1/wiki/*`（空间 Wiki、构建、规则、导航、版本）与 `/knowledge-base/*`（传统知识库文档上传、解析、回调）两套。

## 9. 数据 Agent、ChatBI 与应用生成

{rendered['数据 / 应用生成']}

应用生成域的实际基址为 `/gateway/semi-managed/api/btg`，下面包括：

- `web/project/*`：项目创建、删除、列表、成员、GitLab 仓库与分支；
- `web/agent/*`：Agent 运行、继续、取消、环境准备阶段、长轮询；
- `web/serverless/*`：应用创建、部署、回滚、版本、域名与路由；
- `supabase/*`、`db-admin/*`：数据表/行查询与变更、连接测试；
- `upload/multipart/*`：大文件分片上传。

## 10. 设计、视频与数字人

{rendered['设计 / 视频 / 数字人']}

此外还有社区 remix、魔方方案/户型查询、视频创作申请与白名单、VOD 任务、TTS/ASR、数字人照片预检、声音克隆/调参、录制脚本与 HeyGen/Seedance 提供方配置等接口。

## 11. 用户、组织、门户与管理

{rendered['用户 / 门户 / 管理']}

管理后台静态面非常大（{summary['domain_counts'].get('管理后台 / 权限与治理', 0)} 条），主要包括：管理员/sudo、RBAC、用户与组织、连接器灰度、专家标签/模板、技能审批、白名单（助手、Broker、AI 分析、数据权限、视频创作等）、成本与用量、模型渠道/路由、Phoenix 资源池、Redis、Supabase 网络/池、离线迁移、数据安全扫描、公告与首页卡片。当前账号对 `/api/admin/experts`、`/api/admin/connectors` 实测 403，因此这些条目应视为“前端可见的管理功能地图”，不代表当前身份可调用。

## 12. Falcon 轻应用、文案与视频 App

| 方法 | 路径 | 功能 | 证据 |
| --- | --- | --- | --- |
""" + "\n".join(
        f"| `{esc(r['methods'])}` | `{esc(r['path'])}` | {esc(r['desc'])} | {esc(r['status'])} |"
        for r in rows if r["domain"] in {"Falcon 轻应用 BFF / 视频与文案", "Falcon 轻应用 BFF"}
        and r["path"].startswith("/falcon/") and r["methods"]
    ) + f"""

轻应用通常还会发送 `X-App-Id`、`X-User-Id`、`X-Nonce`、`X-Timestamp`、`X-Signature` 等应用级头，并加载风控 SDK；Supabase 业务表还可能要求用户 access token。历史记录显示，部分接口在无个人会话时仍可通过发布版客户端的应用级签名调用，但这不等于任意无签名请求都应成功。

## 13. 豌豆独立应用

豌豆使用 `Authorization: Bearer <puzu_lease_token>` 与 `X-Wandou-Client-Id: wandou-pc`，与 Moma 主站会话不同。本轮静态整理到 110 条 `/api/v1|v2|v3` 路径，重点族：

- `/api/v1/users/me`、`/api/v1/uc/*`：当前用户与组织；
- `/api/v2/house/resource/*`：房源搜索、批量房源、谈判记录；
- `/api/v2/notes/*`、`/api/v3/notes/*`：笔记、客户/房源关联、报告、录音与导出；
- `/api/v2/knowledge-bases/*`、`/api/v2/knowledge-plaza/*`：知识库、权限、资源上传/预览/复制/移动；
- `/api/v3/aschat/*`：会话、配置、灵感、SSE run/resume/cancel；
- `/api/v2/file/*`、`/api/v2/note-files/*`：普通/分片上传与 Office 转换。

历史实测与字段边界见 [豌豆业务接口记录](../../services/crm_connector/docs/wandou-api-probe-2026-11-20.md)；完整路径已并入 endpoints.csv（域名为“豌豆独立应用 / 房源笔记知识库”）。

## 14. 本轮只读抽验状态（主后端）

| 路径 | HTTP | errno | 响应字节 |
| --- | ---: | ---: | ---: |
{chr(10).join(live_rows)}

补充：`/skill-hub/api/v1/user-skill/installed/list` 与 `/skill-hub/api/v1/skill-square/list` 在主后端 `/api/skill-hub` 下为 404，改为同源 `/skill-hub` 后 200；`/storage/api/v1/spaces/personal/list` 在同源 `/storage` 下 200。`/api/ai-analysis/sessions` 为 403，说明该功能另有访问白名单。

## 15. 复用建议

1. **身份与会话**：沿用项目现有 `CredentialStore` → TGC → 官方 CAS → `prd-assistant-token-prod` 的内存交换；不要把 ticket、cookie、token 写入报告或命令行。
2. **先做只读目录同步**：优先接入 `/api/experts/accessible`、`/api/connector/list`、`/api/gateway/ability/browse`、`/skill-hub/.../skill-square/list`，可建立“专家—连接器—能力—上游 API”的资产台账。
3. **再做单能力验证**：从 273 个能力中挑选明确只读、低副作用的能力，按 input schema 调 `/api/ability/execute/u_*`，核对返回字段、错误信封、限流与审计。
4. **归档/房源类需求**：Falcon 单套房源、豌豆房源搜索/回查是已证明的补充通道，但不能据此推断全量列表、租赁/托管全覆盖或跟进字段完整。
5. **写操作单独评审**：专家发布、授权、连接器配置、MCP 测试、应用部署、数据表变更等接口未做写测试；产品化时应加幂等、确认、审计与回滚。

## 16. 边界与未决项

- 静态路径来自压缩 bundle 的字符串、方法调用和基址常量还原；动态拼接、运行时配置、未加载 chunk 与服务端隐藏路由仍可能遗漏。
- 273 是**当前账号在能力市场可见**的数量，不是企业全部 API，也不代表均已授权可执行。
- 实测状态是 2026-12-10 当次小样本；HTTP 200 仍可能携带 `errno!=0`，部分新服务使用 `code/success` 或 FastAPI `detail`。
- 未测试 POST/PUT/DELETE、SSE 完整对话、文件上传、跨账号对象访问、限流与长期令牌续期。
- 部分服务（Phoenix、部分 `/v1`、数字人/创作相对路径）的运行时 baseURL 尚未完全解析，已在底表标为“运行时基址待确认”。

## 17. 附件与复现

- [endpoints.csv](endpoints.csv)：{summary['rows']} 条路径全量底表（UTF-8 BOM，可直接用 Excel 打开）。
- [gateway-abilities.csv](gateway-abilities.csv)：273 条底层能力及上游 URL/schema 字段。
- [catalog-data.json](catalog-data.json)：合并后的机器可读数据。
- [evidence/](evidence/)：脱敏后的只读探测与能力目录原始结构（不含 cookie/token/示例业务值）。
- 挖掘脚本：`scripts/moma_api_mining/`（抓取、聚合、基址还原、探测与汇编）。

历史入口与认证结论：[凭证复用总览](../ke-app-credential-reuse.md)、[Moma 文案 App 实测](../../services/crm_connector/docs/moma-app-access-probe-2026-11-20.md)。
"""

(DOCS / "README.md").write_text(report, encoding="utf-8")
print(f"wrote {DOCS / 'README.md'} bytes={len(report.encode('utf-8'))}")
for name, miss in missing_all.items():
    if miss:
        print(f"MISSING {name}: {miss}")
