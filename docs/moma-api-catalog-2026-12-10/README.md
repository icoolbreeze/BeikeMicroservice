# Moma 主站 / 各个应用 / 专家底层 API 说明文档与可用性验证全景

日期：2026-12-10。目标：`https://moma.ke.com/`、`https://prd-assistant-backend.ke.com/`、`https://app-moma.ke.com/` 及其代理上游服务。

## 文档导航（推荐阅读顺序）

| 文档 / 附件 | 用途 | 内容摘要 |
| --- | --- | --- |
| **[API-REFERENCE.md](API-REFERENCE.md)** | **主平台 API 说明文档（开发手册）** | 鉴权与四套域名路由规范、用户/广场/应用与61个Kit/专家/连接器/Skill-Hub/存储/KeBase/数据团队/设计/Agent/Falcon 等模块详细参数、返回字段与实测状态 |
| **[MOMA-API-ABILITIES.md](MOMA-API-ABILITIES.md)** | **613 个底层能力网关说明书** | `/api/gateway/ability/execute/{code}` 真实 POST 协议与拦截机制、56 个提供方 & 89 个业务分类索引、专家/应用绑定高频能力入参出参 Schema |
| **[API-VERIFICATION-REPORT.md](API-VERIFICATION-REPORT.md)** | **API 可用性实测报告（逐条台账与口径校准）** | 238 次实测调用（去重 222 项）全量台账 + 2026-12-11 审核修订、诚实口径分层、`lmfpd` 模型探测与预发 OpenAPI 差集对照 |
| **[moma-api-catalog.xlsx](moma-api-catalog.xlsx)** | 多维可筛选 Excel 台账（13 张表） | 含 `API可用性实测`、`底层能力613`（含质量分级）、`轻应用Kit61`、`广场应用661`、`专家能力绑定Top40`、`连接器19`、`技能广场142`、`全部端点`(2,051) 及 4 张分域表（含 Smart-MO） |
| **[gateway-abilities.csv](gateway-abilities.csv)** / **[endpoints.csv](endpoints.csv)** | 机器可读全量底表 | 613 个底层 MOMA-API 能力（含 `quality_tier` / `quality_flags`）与 2,051 条全站端点 CSV（含 `product_scope` / `record_kind` 分层） |
| **[summary.json](summary.json)** / **[catalog-data.json](catalog-data.json)** | 结构化统计与全量 JSON | 全域端点计数、口径分层、613 能力清洗统计及预发 OpenAPI 差集统计 |
| **[evidence/](evidence/)** | 脱敏实测证据集 | 含 [live-api-verification-2026-12-10.json](evidence/live-api-verification-2026-12-10.json)、[moma-chat-model-lmfpd-2026-12-10.json](evidence/moma-chat-model-lmfpd-2026-12-10.json)、[moma-api-interfaces-613.json](evidence/moma-api-interfaces-613.json)、[lite-app-kits-and-apps.json](evidence/lite-app-kits-and-apps.json)、[experts-and-bindings.json](evidence/experts-and-bindings.json)、[connectors-and-skills.json](evidence/connectors-and-skills.json) |

---

## 一句话总结：各模块 API 是否可用？

基于现有 CRM `TGC` 经官方 CAS 换取 `prd-assistant-token-prod` 后的多轮只读实测（累计去重验证 **222** 项，全部经过敏感信息脱敏校验 `CLEAN`）：

1. **直接可用（HTTP 200 且业务码成功）**：用户基础信息与开关、ARoute 品牌/城市/组织检索、资产广场（661 应用 / 617 专家 / 642 技能 / 265 空间）、Top 120 应用配置（`/chats/{id}/get_config`）与 61 个 Kit 工具体系、632 名可访问专家的详情/已发布配置/工作台、19 个连接器目录与 `amap-mcp`（15 工具 Schema）、Skill-Hub 全量 142 技能列表/详情/已安装记录、Personal-Space 统计与分页列表（`POST /items`）、Storage 个人空间与权限约束、Moma-Data（200 个数据团队/模板/Aegis 状态）及 Data-Agent 语义空间、Design 模板及 AGI-Agent v2 会话消息接口均 **实测 200 可直接调用**。
2. **需准确传参 / 路由前缀才可用**：
   - `/skill-hub/api/v1/*`、`/storage/api/v1/*`、`/kebase/api/v1/*`、`/moma-plaza/api/web/*`、`/gw/*`、`/kespace*` 必须挂在 **`https://moma.ke.com` 同源根路径下（不加 `/api`）**；
   - 主站默认对话发送入口为 `POST /chats/{chat_id}/agi_agent`（SSE）；快速模式 `/gateway/agi-agent/v2/agent-flash/web/{chat_type}/async` 必须先调 `/enable`；
   - `/skill-square/list` 必须用 `pageNum` + `pageSize`；详情用 `/skill-square/{id}`；`/skill-version/list` 必须同时传 `skillId` + `spaceId`；
   - `/gateway/ability/detail/{id}` 必须传数值 `id`，而 `/gateway/ability/{code}/my-permission` 必须传字符串 `abilityCode`；
   - `/gateway/agi-agent/v2/agent/chats/{id}/messages*` 必须按 `gzip` 解压响应体；
   - `/supabase/*` 与 `/supabase-logs/{}` 为主站后端 `/api` 管控面，与轻应用数据面 `/falcon/supabase-volc/<APP_ID>/*` 严格区分。
3. **受权限门禁拦截（403 / 无权限，符合预期）**：他人专家 `/connectors` `/versions` `/api-services`、他人应用 `/permission`、`/admin/*`、`/im-default-expert/experts`、`/studio/remix/creator*`（需创作者资格）、非成员 Space 的 `/kebase/api/v1/wiki/*`（403）、直连 `moma-data.ke.com`（401 OpenIAM）及 `/kespace/files/quota`（403 签名校验）。
4. **底层 613 个 MOMA-API 能力网关结论**：
   - **元数据查询全可用**（`/api/connector/moma-api/interfaces` 613 条、`detail/{id}` 613/613 200、`my-permission` 200）。
   - **外部直接执行被运行时门禁拦截**：静态定义中的 `/api/ability/execute/<code>` 实测 **404**；实际执行接口为 **`POST /api/gateway/ability/execute/<code>`**（不支持 `GET`），且在 Body 中强校验 **`chatId`** 与 **`operateUcId`** + 策略授权，只供 Moma 会话/应用服务端运行时代理调用。
5. **不可用或当前服务端存在缺陷的接口（需避坑）**：
   - **HTTP 500**：`GET /api/personal-space/types`；
   - **服务端内部异常（HTTP 200 `errno=1`）**：`GET /api/ai-analysis/indicator-assets`（缺失 `agentic_data_digital_assets.scope` 列）、`GET /api/settings/models`（内部错误，请改用 `/api/v1/switchable-models/user`）、`GET /api/chats/proxy/routes`（数据库错误）；
   - **HTTP 404**：`/api/user/row-permission-access`、`/api/connector/moma-api/groups`（改用 `/gateway/ability/category/tree`）、`/api/btg/gitlab/auth/status`、`/storage/api/v1/space/{id}/summary`、`/kebase/api/v1/spaces/experts`。

---

## 规模与结构快览（2026-12-11 修订校准）

- **全量端点表**：**2,051** 条去重记录（按 `product_scope`：`moma` **1,932** / `wandou` **110** / `smart_mo` **9**）
- **诚实口径分层（`record_kind`）**：`verified_api` **223** / `confirmed_api` **1,018** / `base_concat_api` **637** / `frontend_route_or_literal` **173**；其中 **Moma 有效后端 API 共 1,761 条**（另含 2026-12-10 只读实测去重 **222** 项）
- **底层能力网关**：**613** 个 MOMA-API 接口 × **89** 个分类组 × **56** 个提供方（HTTP 方法：POST 369 / GET 241 / PUT 2 / DELETE 1）；质量清洗后干净生产能力 **`prod_clean` 477 个**（前台 273 中干净 **183** 个、未上前台 340 中干净 **294** 个；其余为测试/预览 URL **91**、测试或内部命名 **40**、过时废弃 **5**）
- **轻应用生态**：**661** 个已发布应用、**61** 个 Kit（56 官方可见 + 5 隐藏历史）
- **专家生态**：**632** 名可访问专家（广场收录 617 名）
- **连接器与技能**：**19** 个连接器、**15** 个 `amap-mcp` 工具、技能广场 **142** 个（广场总技能 642、空间 265）

### 2026-12-11 审核修订记录

- 修复 `endpoints.csv` 全部 **31** 条 `path`/`methods` 错位行（含 7 条 `资产广场 / Moma Plaza`）并去重，实现 0 错位。
- 修复基址误标：全部 32 条 `/kebase/*`、7 条 `/moma-plaza/*`、`/gw/*`、`/kespace*`、`/skill-hub/*`、`/storage/*` 统一为 `https://moma.ke.com（同源根路径，不加 /api）`；41 条 `/supabase/*` 与 `/supabase-logs/{}` 管控面修正为主业务后端 `/api`。
- 补全对话与产物路由（`/chats/{}/agi_agent`、4 条 `/gateway/agi-agent/v2/agent/*`、Agent-Flash 3 条、产物代理/水印 3 条、`/gw/ob-preview/...` 1 条）、小 MO（Smart-MO）双子域 9 条、Falcon 轻应用缺口 12 条，并修正 `house_code` → `house_id`。
- 升级 613 能力池质量分级、同步重建 13 表 `moma-api-catalog.xlsx`，并补齐 `lmfpd` 模型探测摘要与预发 OpenAPI 差集对照。

相关前置文档：[贝壳周边应用凭证复用总览](../ke-app-credential-reuse.md) · [Moma 文案 App 实测](../../services/crm_connector/docs/moma-app-access-probe-2026-11-20.md)
