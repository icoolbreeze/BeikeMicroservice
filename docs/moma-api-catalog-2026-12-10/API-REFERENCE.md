# Moma 平台 API 接口说明文档（开发使用手册）

本文档面向服务端/脚本集成与平台研究开发者，整理 Moma 线上 **各功能模块（门户、应用与轻应用 Kit、专家、连接器/MCP、技能广场、存储与知识库、数据资产、设计/Agent/BTG、独立轻应用 BFF）** 的可调用 API 契约与 **2026-12-10 实测可用状态**。

---

## 1. 接入规范与认证复用

### 1.1 服务域名与路由前缀（实测必须严格区分）

| 服务系统 | Base URL | 说明与注意点 |
| --- | --- | --- |
| **Moma 主业务后端** | `https://prd-assistant-backend.ke.com/api` | 核心业务 API（用户、会话、专家、连接器、能力网关、Moma-Data、Personal-Space、BTG、Friday、AGI-Agent，**以及 `/supabase/*`、`/supabase-logs/{}` 管控面 41 接口**） |
| **资产广场 BFF** | `https://moma.ke.com（同源根路径，不加 /api）` | `/moma-plaza/api/web/*` 广场应用/专家/技能/空间检索与详情（需主站会话 Cookie） |
| **技能广场 Skill-Hub** | `https://moma.ke.com（同源根路径，不加 /api）` | `/skill-hub/api/v1/*` **直接挂在 `moma.ke.com` 根路径下，不加 `/api`**；部分兼容路由亦映射到 `/api/skill-hub/...` |
| **统一文件与空间存储 Storage** | `https://moma.ke.com（同源根路径，不加 /api）` | `/storage/api/v1/*` **直接挂在 `moma.ke.com` 根路径下，不加 `/api`** |
| **知识库引擎 KeBase** | `https://moma.ke.com（同源根路径，不加 /api）` | `/kebase/api/v1/*` **直接挂在 `moma.ke.com` 根路径下，不加 `/api`**（走 `/api/kebase/...` 返回 404） |
| **主站同源预览网关 & KeSpace** | `https://moma.ke.com（同源根路径，不加 /api）` | `/gw/*`（如 `/gw/btg/api/static/{}_{}`、`/gw/ob-preview/ob/api/share/display/{}`）与 `/kespace*`（直接挂在主站根路径下，不加 `/api`） |
| **小 MO 伴随浮窗（Smart-MO）** | `https://smart-mo-api.ke.com` / `https://smart-mo.ke.com` | 伴随浮窗与桌宠微服务：`smart-mo-api.ke.com` 承载 `/api/xiaomo/*`、`/api/auth/{me,callback}`、`/api/browser-extensions/current`、`/api/public-assets/{}`；`smart-mo.ke.com` 为独立 Origin SPA 壳及 `/api/auth/callback` |
| **轻应用独立后端 Falcon** | `https://app-moma.ke.com`（`/falcon/...`） | 轻应用运行态 BFF；其中 **轻应用 Supabase 数据面** 为 `/falcon/supabase-volc/<APP_ID>/{auth,rest,storage,functions}/v1/*`（与主站 `/api/supabase/*` 管控面严格区分；CAS 回调亦涉及 `app-prd.ke.com/falcon/volc-cas-callback/<APP_ID>`） |
| **直连数据平台（受限）** | `https://moma-data.ke.com/moma-data` | 直连报 `401 openIAM 验签失败`；员工侧应统一请求 `https://prd-assistant-backend.ke.com/api/moma-data/*` 代理接口 |

### 1.2 凭证复用登录与请求头约定

1. **CAS 换票登录流程**（参考 [ke-app-credential-reuse.md](../ke-app-credential-reuse.md)）：
   - 从受控 `CredentialStore` 内存中读取有效的 `TGC` 刷新材料并种到 `.ke.com` / `login.ke.com`；
   - 按标准重定向访问 `https://login.ke.com/login?service=https%3A%2F%2Fprd-assistant-backend.ke.com%2Flogin`，完成 302 回调后服务端写入会话 Cookie `prd-assistant-token-prod`；
   - 对同源路径（`/moma-plaza`、`/skill-hub`、`/storage`、`/kebase`）可在同 CookieJar 下继续访问 `https://moma.ke.com/nchat` 完成域对齐。
2. **标准 HTTP 请求头**：
   - `Referer: https://moma.ke.com/nchat`
   - `Accept: application/json, text/plain, */*`
   - `Accept-Language: zh-CN`
   - `Accept-Encoding: gzip`（**注意**：`/gateway/agi-agent/v2/agent/*` 默认返回 gzip 压缩流，需显式支持解压）
   - `X-Moma-Source: Web`
   - `X-Chat-Id` / `X-App-Id`（可选：在特定会话或轻应用上下文内传递）
3. **四类标准响应信封**：
   - **主后端 FastAPI/Python**：`{"errno": 0, "errmsg": "操作成功", "data": ...}`
   - **能力网关 Java**：`{"code": 0, "success": true, "message": "success", "data": ...}`
   - **Skill-Hub / Storage**：`{"code": 0, "message": "...", "data": ...}`
   - **AGI-Agent v2 / Friday**：`{"status": 0, "msg": "ok!", "request_id": "...", "show_type": ..., "data": ...}`

---

## 2. 用户身份、功能开关与 ARoute 组织通信录

| 接口（Base: `.../api`） | Method | 参数 | 关键返回字段 | 实测可用性 |
| --- | --- | --- | --- | --- |
| `/user/info` | `GET` | 无 | `user_info`, `is_authenticated`, `invite_code` | **可用(200) (374ms)** |
| `/user/check-auth` | `GET` | 无 | 认证态校验（`auth_check_success`） | **可用(200) (161ms)** |
| `/user/config` | `GET` | 无 | `preferences`（含 `default_chat_mode`） | **可用(200) (191ms)** |
| `/user/config` | `PATCH` | Body: `{default_chat_mode}` | 更新偏好 | 静态契约（未测写） |
| `/user/product-stats` | `GET` | 无 | 用户各类型产物计数 | **可用(200) (269ms)** |
| `/user/api-keys` | `GET` | 无 | 个人 LLM API Key 列表（只读脱敏前缀） | **可用(200) (219ms)** |
| `/user/platform-keys` | `GET` | 无 | 平台调用 Key 列表：`items`, `max_per_user`, `total` | **可用(200) (202ms)** |
| `/user/platform-keys` | `POST` | Body: `{name}` | 创建后返回一次性 `moma_key` | 静态契约（未测写） |
| `/user/city-report-access` | `GET` | 无 | 城市报告权限标记 | **可用(200) (220ms)** |
| `/user/ai-analysis-chat-access` | `GET` | 无 | 智能分析对话入口权限 | **可用(200) (187ms)** |
| `/user/odin-board-import-delegate-access` | `GET` | 无 | 奥丁看板导入权限 | **可用(200) (200ms)** |
| `/user/row-permission-access` | `GET` | 无 | — | **不可用(HTTP 404) (185ms)** |
| `/user-approval-requests/mine` | `GET` | 无 | 我发起的权限审批列表 | **可用(200) (218ms)** |
| `/user-risk-consent` | `GET` | Query: `consent_type`（如 `1`、`2`）, 可选 `target_id` | `{confirmed: bool}` | **可用(200) (194ms)** |
| `/feature/memory-management` | `GET` | 无 | 记忆管理功能开关 | **可用(200) (168ms)** |
| `/feature/model-selection` | `GET` | 无 | 模型选择功能开关 | **可用(200) (171ms)** |
| `/feature/voice-input` | `GET` | 无 | 语音输入功能开关 | **可用(200) (190ms)** |
| `/settings/modes` | `GET` | 无 | 对话模式配置列表 | **可用(200) (182ms)** |
| `/settings/models` | `GET` | 无 | — | **服务端异常(内部错误/SQL) (184ms)**（改用 `/v1/switchable-models/user`） |
| `/v1/switchable-models/user` | `GET` | 无 | 用户当前可切换模型列表 | **可用(200) (185ms)** |
| `/aroute/brand/list` | `GET` | Query: `q`（关键字） | 品牌列表 | **可用(200) (745ms)** |
| `/aroute/city/list` | `GET` | Query: `q`（关键字） | 城市列表 | **可用(200) (232ms)** |
| `/aroute/orgs/search` | `GET` | Query: `q`, `limit` | 组织架构搜索结果 | **可用(200) (244ms)** |
| `/aroute/orgs/search-tree` | `GET` | Query: `q`, `limit` | 组织树搜索结果 | **可用(200) (264ms)** |
| `/aroute/users/page` | `GET` | Query: `query`, `pageNo`, `pageSize` | 员工分页搜索 | 静态契约（含人员字段未测） |

---

## 3. 资产广场（Moma Plaza）接口

前缀：`https://moma.ke.com/moma-plaza/api/web`

| 接口 | Method | 参数说明 | 关键返回字段 | 实测可用性 |
| --- | --- | --- | --- | --- |
| `/plaza-tags` | `GET` | 无 | 10 个广场分类标签列表 | **可用(200)**（实测 10 类） |
| `/plaza-recommend/current` | `GET` | 无 | 当前生效 4 个专题推荐（含精选应用/专家/技能） | **可用(200)** |
| `/plaza-asset` | `GET` | `asset_type` (`app`/`expert`/`skill`/`space`), `page`, `page_size`, `keyword`, `sort` | `items`, `total`（2026-12-10 实测：`app` 661 / `expert` 617 / `skill` 642 / `space` 265） | **可用(200)** |
| `/asset-detail` | `GET` | Query: `asset_id`, `asset_type` | `plaza_name`, `asset_status`, `app_type`, `updated_at` 等 | **可用(200) (334ms)** |
| `/app-parent-chat` | `GET` | Query: `asset_id` | 父会话来源（Remix 溯源） | **可用(200) (497ms)** |
| `/api/studio/remix/creators` | `GET` | `tab` (`hot`), `page`, `page_size`, `sort` | 创作者榜单 | **权限受限(HTTP 403) (254ms)** |
| `/api/studio/remix/creator/me` | `GET` | 无 | 我的创作者资料 | **权限受限(HTTP 403) (210ms)** |

---

## 4. 各个应用（Apps）、轻应用 SDK（Kit）与 Agent 运行接口

### 4.1 应用清单、配置、版本、定时任务与消息运行

| 接口（Base 除非注明均为 `.../api`） | Method | 参数与请求体说明 | 关键返回字段 | 实测可用性 |
| --- | --- | --- | --- | --- |
| `/my-apps` | `GET` | 可选 `app_type`, `keyword`, `app_lifecycle=draft` | 个人应用列表 | **可用(200) (199ms)** |
| `/app-subscriptions` | `GET` | 无 | 已订阅应用列表 | **可用(200) (241ms)** |
| `/app-subscriptions/groups` | `GET` | 无 | 订阅分组列表 | **可用(200) (190ms)** |
| `/agentic/apps/available` | `GET` | 无 | 当前可用 Agentic 自建应用 | **可用(200) (183ms)** |
| `/homepage-cards` | `GET` | 无 | 首页功能卡片配置 | **可用(200) (208ms)** |
| `/partner-showcase/cards` | `GET` | 无 | 6 个合作方展示入口卡片（千智/智大星/KE-AOE/大数据/贝壳找房/豌豆） | **可用(200)** |
| `/public/homepage/config` | `GET` | 无 | 侧栏配置 `sidebar_menu_items` 等 | **可用(200) (175ms)** |
| `/public/app-changelog` | `GET` | Query: **`platform`（必填 `ios` 或 `android`）**, `offset`, `limit` | `entries`, `has_more`, `platform` | **可用(200) (223ms)** |
| `/chats` | `GET` | Query: `page`, `page_size` | `chats`, `pagination` | **可用(200) (219ms)** |
| `/chats/{chat_id}` | `GET` | 路径 `chat_id` | 公开应用/自有会话详情 | **可用(200) (214ms)** |
| `/chats/{chat_id}/get_config` | `GET` | 路径 `chat_id`（任意公开应用均可读） | **`kit_config`**, **`mcp_config`**, **`app_type`**(`volcengine`/`default`/`classic`), `skill_config`, `data_link` 等 | **可用(200)**（Top 120 全通过） |
| `/chats/{chat_id}/versions` | `GET` | `page`, `page_size`, `keyword` | 应用/产物历史版本列表 | **可用(200) (265ms)** |
| `/chats/{chat_id}/feedback` | `GET` | 路径 `chat_id` | 反馈列表 | **可用(200) (201ms)** |
| `/chats/{chat_id}/permission` | `GET` | 路径 `chat_id` | `allow_collect`, `allow_share_edit`, `allow_view`, `config` | 自有会话 **可用(200) (206ms)**；他人应用 **403** |
| `/permission/chat/{chat_id}/can-copy` | `GET` | 路径 `chat_id` | 是否允许 Remix 复制 | **可用(200) (196ms)** |
| `/chats/{chat_id}/security-check/summary` | `GET` | 路径 `chat_id` | `allow_external_access`, `state`, `url_scope`, `open_tickets` | **可用(200) (223ms)** |
| `/chats/collaborative` | `GET` | 无 | 协作会话列表 | **可用(200) (203ms)** |
| `/chats/agentic/publish-flow-config` | `GET` | 无 | Agentic 发布流水线配置 | **可用(200) (194ms)** |
| `/cron/installed` | `GET` | Query: `chat_id`, 可选 `branch` | `installed` 定时任务配置 | **可用(200) (316ms)** |
| `/domain-mapping/chat/{chat_id}` | `GET` | Path + Query `chat_id` | 自定义域名映射 | **可用(200) (204ms)** |
| `/moma_agent/message-ext-files/chat/{chat_id}` | `GET` | 路径 `chat_id` | 会话关联产出文件列表 | **可用(200) (207ms)** |
| `/chats/lite_app/tools` | `GET` | 无 | 56 个官方可见应用底层 Kit 工具全集 | **可用(200)**（56 个） |
| `/chats/lite_app/tools/combos` | `GET` | 可选 `chat_id` | 推荐 Kit 组合场景（3 组） | **可用(200) (501ms)** |
| `/chats/lite_app/tools/recommend` | `GET` | 可选 `chat_id` | 推荐 Kit 列表 | **可用(200) (573ms)** |
| `/chats/lite_app/styles` | `GET` | 无 | 7 种轻应用视觉风格字典 | **可用(200) (188ms)** |
| `/gateway/agi-agent/v1/tool-box/chat-types` | `GET` | 无 | 8 类运行时 Agent 类型映射表 | **可用(200) (184ms)** |
| `/gateway/agi-agent/v2/agent/chats/{chat_id}/messages` | `GET` | `version_id`, `page_size`, `order` (`desc`), `offset` | `history_responses`, `has_more`, `offset`, `preview_url`（gzip） | **可用(200) (483ms)** |
| `/gateway/agi-agent/v2/agent/chats/{chat_id}/messages/window` | `GET` | `version_id`, `before`, `after` | `history_responses`, `has_newer`, `has_older`, 游标 | **可用(200) (400ms)** |
| `/gateway/friday/v1/friday-ai/me` | `GET` | 无 | `can_manage_admins`, `is_friday_ai_admin`, `ucid` | **可用(200) (207ms)** |
| `/gateway/semi-managed/api/btg/web/project/list` | `GET` | 无 | 用户 BTG 项目列表 | **可用(200)** |
| `/gateway/semi-managed/api/btg/web/serverless/list` | `GET` | **必填 `projectId`（Long）** | Serverless 部署列表 | **参数校验可达(`projectId` 必填)** |
| `/chats/{chat_id}/agi_agent` | `POST` | Body: `{chat_id, user_input: {text, ...}}` | 主站默认 Agent 对话主发送入口（SSE 流式，Athena 沙箱） | **2026-12-01/12-10 活体实测 200（SSE）** |
| `/chats/{chat_id}/messages` | `POST` | Body: `{content, mode, model}` | 会话消息历史/发送（静态契约） | 静态契约（未测写） |
| `/gateway/agi-agent/v2/agent-flash/web/{chat_type}/async` | `POST` | Path: `chat_type`；Body: `{chat_id, user_input, ...}` | 快速会话（Agent-Flash）异步派发；**未先调 `/enable` 时 `lmfpd` 实测返回空响应** | **实测空响应（需前置 `/enable`）** |
| `/gateway/agi-agent/v2/agent-flash/web/enable` | `POST` | Query: `chat_id, debug_version_id` | 启用快速会话（Agent-Flash）模式 | 静态契约（`datetime-format-GfTMbh-X.js`） |
| `/gateway/agi-agent/v2/agent-flash/web/access` | `GET` | Query: `chat_id, debug_version_id` | 查询当前会话快速模式可用性/权限 | 静态契约（`datetime-format-GfTMbh-X.js`） |
| `/gateway/agi-agent/v2/agent/resume` | `POST` | Body: `{chat_id}` | 恢复 Agentic 长任务流（SSE） | 静态契约（未测写） |
| `/gateway/agi-agent/v2/agent/cancel` | `POST` | Body: `{chat_id, round_id}` | 取消运行中回合 | 静态契约（未测写） |
| `/moma_agent/message-ext-files/{file_id}/proxy` | `GET` | Path: `file_id` | 会话产物文件代理下载 | 历史实测/静态（`moma_chat_ab_raw.json`） |
| `/moma_agent/message-ext-files/shared/proxy` | `GET` | Query: `token` | 分享产物代理下载 | 静态契约（`WechatOpenBrowserGuide`/`artifactSaveAsImage`） |
| `/moma_agent/message-ext-files/watermarked/download` | `GET` | Query: `token` | 水印产物下载 | 静态契约（`artifactSaveAsImage`） |
| `https://moma.ke.com/gw/ob-preview/ob/api/share/display/{share_id}` | `GET` | Path: `share_id`（同源根路径，不加 `/api`） | 分享产物在线预览展示 | 历史实测/静态（`moma_phase_b_probe.json`） |

#### 4.1.1 模型路由实测真相（基于 [evidence/moma-chat-model-lmfpd-2026-12-10.json](evidence/moma-chat-model-lmfpd-2026-12-10.json)）

- **检测背景**：2026-12-10 使用 `lmfpd v0.2.2`（参考模型库 83 个模型）对主站默认对话流开展模型指纹探测；服务端运行时响应扩展字段仅返回脱敏占位 `{"model_name": "a", "temperature": 0.0}`，声明接口 `/v1/switchable-models/user` 在 `source=web` 下仅暴露 `auto`（`active=true`, `show_model_list=false`）与 `openapi-ait.ke.com:MiniMax-M3`（`active=false`；无 source 过滤时另见 `MiniMax-M3 / channel=claude / active=true`）。
- **5 组探测实测摘要**：
  1. **`default_agi_agent`（默认无额外参数，第 1 轮）**：`decision=scored`，主预测 **`deepseek-v3.2`**（DeepSeek 族总概率 `0.5909`、Qwen `0.199`、openPangu `0.1459`；Top1 `deepseek-v3.2` 概率 `0.3177`）。
  2. **`default_agi_agent_r2`（默认第 2 轮重复）**：`decision=scored`，主预测切换为 **`deepseek-v4.1-flash-1017`**（DeepSeek 族 `0.5502`、Qwen `0.4124`；Top1 概率 `0.5452`），证实默认 `agi_agent` 存在多模型动态路由。
  3. **`explicit_auto_pro`（传 `extra.model_id="auto-pro"`）**：3 样本中 1 样本触发 95s 超时（`wall_clock_timeout_95s`），`decision=partial`，最高分候选 `deepseek-v4.1-flash-1017`（score `2.3269`）。
  4. **`flash_mode_agi_agent`（`flash_mode=true`）**：`decision=unscorable`——直接调用 `POST /gateway/agi-agent/v2/agent-flash/web/agi_agent/async` 而不先调 `/enable` 时，服务端返回空响应。
  5. **`explicit_openapi_minimax_m3`（传 `extra.model_id="openapi-ait.ke.com:MiniMax-M3"`）**：`decision=scored`，实际指纹仍落回 **`deepseek-v4.1-flash-1017`**（DeepSeek 族 `0.4162`、Claude 族 `0.2863`、Qwen `0.2217`，而 `MiniMax` 族概率为 `0.0`），表明入参声明的 `MiniMax-M3` 在服务端网关侧被重映射到其他实际底层模型。

### 4.2 轻应用底层 SDK（61 个 Kit 完整目录：56 可见 + 5 隐藏历史）

| Kit 标识 (`kit_name`) | 中文名 | 分类 (`tool_sub_type`) | 平台累计调用 (`use_count`) | 来源 |
| --- | --- | --- | ---: | --- |
| `ke_sso` | 贝壳单点登录 | 贝壳生态 | 61881 | 官方`/chats/lite_app/tools` |
| `excel` | Excel数据同步 | 数据处理 | 27519 | 官方`/chats/lite_app/tools` |
| `ai_chat` | 通用大模型 | AI+ | 20421 | 官方`/chats/lite_app/tools` |
| `odin_chart_sync` | 奥丁数据同步v2 | 数据处理 | 19290 | 官方`/chats/lite_app/tools` |
| `cron_task` | 定时任务 | 通用能力 | 17917 | 官方`/chats/lite_app/tools` |
| `wx_bot_msg` | 企微机器人通知 | 消息通知 | 17384 | 官方`/chats/lite_app/tools` |
| `odin_data_query` | 奥丁实时查询 | 数据处理 | 16018 | 官方`/chats/lite_app/tools` |
| `hive_sql` | 数据查询 | 数据处理 | 15508 | 官方`/chats/lite_app/tools` |
| `ai_image` | 图片生成 | AI+ | 12199 | 官方`/chats/lite_app/tools` |
| `access-control-rbac` | 角色权限 | 权限 | 10952 | 官方`/chats/lite_app/tools` |
| `bk_rent_house` | 贝壳房源 | 贝壳生态 | 9149 | 官方`/chats/lite_app/tools` |
| `bk_uc_user` | 用户中心（UC） | 贝壳生态 | 5728 | 官方`/chats/lite_app/tools` |
| `baidu_map` | 百度地图 | 通用能力 | 5728 | 官方`/chats/lite_app/tools` |
| `ke_storage` | S3存储 | 通用能力 | 5528 | 官方`/chats/lite_app/tools` |
| `data_asset_ref` | 数据资产引用 | 数据处理 | 5307 | 官方`/chats/lite_app/tools` |
| `wx_app_msg` | 企微应用通知 | 消息通知 | 5193 | 官方`/chats/lite_app/tools` |
| `new_house` | 新房 | 贝壳生态 | 5071 | 官方`/chats/lite_app/tools` |
| `bella-sdk` | Bella智能体 | 贝壳生态 | 4602 | 官方`/chats/lite_app/tools` |
| `ocr` | 图像识别(OCR) | 通用能力 | 4586 | 官方`/chats/lite_app/tools` |
| `platform_ability` | 平台接口 | 贝壳生态 | 4229 | 官方`/chats/lite_app/tools` |
| `web_search` | 联网搜索 | 通用能力 | 4166 | 官方`/chats/lite_app/tools` |
| `speech_to_text` | 语音转文字 | 语音能力 | 4033 | 官方`/chats/lite_app/tools` |
| `expert_agent` | MOMA专家智能体 | MOMA能力 | 3579 | 官方`/chats/lite_app/tools` |
| `city` | 城市列表 | 贝壳生态 | 3268 | 官方`/chats/lite_app/tools` |
| `cloud_vod` | 音视频文件管理 | 通用能力 | 3215 | 官方`/chats/lite_app/tools` |
| `sms` | 短信验证码 | 贝壳生态 | 3031 | 官方`/chats/lite_app/tools` |
| `miniprogram` | 小程序+ | 通用能力 | 2993 | 官方`/chats/lite_app/tools` |
| `metrics_data_v2` | 指标魔方v2 | 数据处理 | 2907 | 官方`/chats/lite_app/tools` |
| `bk_perms` | 贝壳权限 | 权限 | 2521 | 官方`/chats/lite_app/tools` |
| `data_model` | 数据模型 | 数据处理 | 1796 | 官方`/chats/lite_app/tools` |
| `backend_link` | 后端Proxy[非研发禁用] | 通用能力 | 1758 | 官方`/chats/lite_app/tools` |
| `space_tool` | Space空间 | MOMA能力 | 1699 | 官方`/chats/lite_app/tools` |
| `ke_aoe` | KE-AOE | 贝壳生态 | 1533 | 官方`/chats/lite_app/tools` |
| `hive_sql_high_confidential` | 高密数据查询 | 数据处理 | 1469 | 官方`/chats/lite_app/tools` |
| `feishu_table` | 飞书多维表格 | 数据处理 | 1307 | 官方`/chats/lite_app/tools` |
| `wx_schedule` | 企微日程 | 通用能力 | 1299 | 官方`/chats/lite_app/tools` |
| `floorplan` | 户型分析 | 贝壳生态 | 1247 | 官方`/chats/lite_app/tools` |
| `kafka_event` | kafka事件 | 贝壳生态 | 1068 | 官方`/chats/lite_app/tools` |
| `tencent_meeting` | 腾讯会议 | 通用能力 | 949 | 官方`/chats/lite_app/tools` |
| `moma_app_data` | Moma 应用数据 | MOMA能力 | 805 | 官方`/chats/lite_app/tools` |
| `ke_gateway` | 贝壳网关 | 贝壳生态 | 733 | 官方`/chats/lite_app/tools` |
| `hive_api` | Hive API | 数据处理 | 701 | 官方`/chats/lite_app/tools` |
| `tts` | 语音合成 | 语音能力 | 670 | 官方`/chats/lite_app/tools` |
| `bk_training` | 贝壳培训 | 贝壳生态 | 475 | 官方`/chats/lite_app/tools` |
| `im_message` | IM消息 | 消息通知 | 457 | 官方`/chats/lite_app/tools` |
| `amap` | 高德地图 | 通用能力 | 379 | 官方`/chats/lite_app/tools` |
| `wxapp` | 微信登录 | 通用能力 | 294 | 官方`/chats/lite_app/tools` |
| `wandou_cli` | 豌豆 | 贝壳生态 | 276 | 官方`/chats/lite_app/tools` |
| `business_analysis` | 经营分析 | 业务场景 | 263 | 官方`/chats/lite_app/tools` |
| `product_tour` | 功能向导 | 通用能力 | 202 | 官方`/chats/lite_app/tools` |
| `store_advisor` | 门店参谋 | 业务场景 | 155 | 官方`/chats/lite_app/tools` |
| `asset_chart` | 资产图表 | 数据处理 | 122 | 官方`/chats/lite_app/tools` |
| `aoe_home` | AOE-HOME | 贝壳生态 | 68 | 官方`/chats/lite_app/tools` |
| `wxapp_phone` | 微信手机号授权登录 | 通用能力 | 47 | 官方`/chats/lite_app/tools` |
| `sms_cli_message` | 短信消息v2 | 消息通知 | 11 | 官方`/chats/lite_app/tools` |
| `ai_caller` | 智能外呼 | 贝壳生态 | 9 | 官方`/chats/lite_app/tools` |
| `data_sync` | 奥丁数据同步（旧版） | 隐藏/历史Kit | （Top120实测命中） | Top120 `/get_config` 发现 |
| `knowledge_base` | 知识库（旧版） | 隐藏/历史Kit | （Top120实测命中） | Top120 `/get_config` 发现 |
| `linkspace_digital_employee` | Linkspace 数字员工 | 隐藏/历史Kit | （Top120实测命中） | Top120 `/get_config` 发现 |
| `reach_platform` | 触达平台 | 隐藏/历史Kit | （Top120实测命中） | Top120 `/get_config` 发现 |
| `red_book` | 小红书发布器 | 隐藏/历史Kit | （Top120实测命中） | Top120 `/get_config` 发现 |

---

## 5. 专家（Experts）全生命周期与能力绑定接口

### 5.1 发现、配置读取与治理接口

| 接口（Base: `.../api`） | Method | 参数 / Body 说明 | 关键返回字段 | 实测可用性 |
| --- | --- | --- | --- | --- |
| `/experts/accessible` | `GET` | `page`, `page_size`, `keyword`, `sort_by` (`hot`), `visibility`, `tag_id`, `source` | 分页返回可访问专家（全量 **632** 名） | **可用(200)** |
| `/experts` | `GET` | `page`, `page_size` | 我创建/管理的专家 | **可用(200) (436ms)** |
| `/experts/tags` | `GET` | 无 | 12 个一级分类标签 | **可用(200) (196ms)** |
| `/experts/recent` | `GET` | 无 | 最近使用的专家 | **可用(200) (204ms)** |
| `/experts/platform-skill-options` | `GET` | 可选 `expert_id` | 平台内置技能可选项（2 个） | **可用(200) (179ms)** |
| `/experts/usage-dashboard/access` | `GET` | 无 | `{allowed: bool}` | **可用(200) (217ms)** |
| `/experts/{expert_id}` | `GET` | 路径 `expert_id` | 完整配置：Prompt、7 类绑定（`connectors`、`connector_interfaces_map`、`skills`、`apps`、`spaces`、`data_assets`、`websites`） | **可用(200)**（Top 40 全通过） |
| `/experts/{expert_id}/published` | `GET` | 路径 `expert_id` | 已发布版完整绑定（同上 7 层配置） | **可用(200) (333ms)** |
| `/experts/{expert_id}/workbench` | `GET` | 路径 `expert_id` | `effective_layout`, `model_policy`, `resource_exposures`, `published_version_id` | **可用(200) (261ms)** |
| `/experts/{expert_id}/connectors` | `GET` | 路径 `expert_id` | 仅创建者/协作者可读连接器绑定配置 | **权限受限(业务403/无权限) (231ms)**（他人专家不可读） |
| `/experts/{expert_id}/api-services` | `GET` | Query: `keyword` | 已授权 API 服务（仅专家管理员） | **权限受限(HTTP 403) (261ms)**（HTTP 403） |
| `/experts/{expert_id}/versions` | `GET` | 路径 `expert_id` | 专家历史版本列表 | **权限受限(业务403/无权限) (229ms)**（他人专家不可读） |
| `/im-default-expert` | `GET` | 无 | 当前 IM 默认专家配置 | **可用(200) (228ms)** |
| `/im-default-expert/experts` | `GET` | 无 | 团队 IM 默认专家列表 | **权限受限(业务403/无权限) (191ms)**（需团队配置权限） |
| `/experts/{id}/stage` / `/publish` / `/unpublish` | `POST` | 暂存发布与下线 | 管理接口 | 静态契约（未测写） |
| `/experts/{id}/connectors/{key}` | `PUT` | Body: `{user_config, selected_interfaces, base_revision}` | 绑定/更新连接器及 MOMA-API 接口白名单 | 静态契约（未测写） |

---

## 6. 连接器（Connectors）、MCP 与 API Key 管理

### 6.1 接口清单

| 接口（Base: `.../api`） | Method | 参数说明 | 关键返回字段 | 实测可用性 |
| --- | --- | --- | --- | --- |
| `/connector/list` | `GET` | 无 | 用户可见 19 个连接器全清单及配置 Schema | **可用(200)**（19 个） |
| `/connector/mcp/{unique_key}/interfaces` | `GET` | 路径 `unique_key`（如 `amap-mcp`） | MCP 工具名、描述与 JSON Input Schema（`amap-mcp` 实测 15 个工具；未连接 MCP 返回空数组） | **可用(200)** |
| `/connector/feishu/scope-categories` | `GET` | 无 | 飞书权限范围分类（实测 14 类） | **可用(200) (182ms)** |
| `/connector/feishu/auth` | `GET` | Query: `expert_id` | 飞书 OAuth 授权状态 | 静态契约 |
| `/connector/moma-api/interfaces` | `GET` | 无 | **613 个 MOMA-API 接口完整定义（11.27 MB）** | **可用(200)** |
| `/connector/moma-api/groups` | `GET` | 无 | — | **不可用(HTTP 404) (174ms)**（改用 `/gateway/ability/category/tree`） |

### 6.2 19 个用户连接器与专家独有连接器目录

| `unique_key` | 名称 | 类型 | 状态 | 需要配置 / 实测工具 |
| --- | --- | --- | --- | --- |
| `moma_api` | MOMA 接口 | `cli` | 已连接 | 613 个 MOMA-API 接口 |
| `amap-mcp` | 高德地图 | `mcp` | 已连接 | 实测 **15** 个 MCP 工具（详见下方清单） |
| `TTS_api` | TTS语音合成 | `mcp` | 已连接 |  |
| `ke_ai_platform` | 贝壳 AI 开放平台 | `cli` | 已连接 |  |
| `wandou` | 豌豆 | `cli` | 已连接 |  |
| `get_note` | Get笔记 | `cli` | 可申请 | GETNOTE_API_KEY, GETNOTE_CLIENT_ID |
| `ima` | IMA知识库 | `skill` | 可申请 | IMA_OPENAPI_APIKEY, IMA_OPENAPI_CLIENTID |
| `home_cli` | AOE-HOME | `cli` | 可申请 | HOME_CLI_TOKEN |
| `front-agent-mcp` | 新房千智 | `mcp` | 可申请 |  |
| `feishu_cli` | 飞书 | `cli` | 可申请 |  |
| `aidee_pro` | Aidee(自有key) | `skill` | 可申请 | AIDEE_API_KEY |
| `ke_aoe` | KE-AOE | `cli` | 可申请 |  |
| `wecom_meeting` | 腾讯会议 | `cli` | 可申请 |  |
| `wecom` | 企业微信 | `cli` | 可申请 | BOT_ID, SECRET |
| `fox-cli` | Fox | `cli` | 可申请 |  |
| `lft` | 理房通-AOE | `cli` | 可申请 |  |
| `zhidaxing-data` | 智慧运营助手-智大星 | `mcp` | 可申请 |  |
| `data_x_api` | DataXAPI | `mcp` | 可申请 |  |
| `asr` | ASR 语音转文字 | `mcp` | 可申请 |  |

**`amap-mcp` 实测 15 个工具名清单（来自 [evidence/connectors-and-skills.json](evidence/connectors-and-skills.json)）**：

`maps_around_search`、`maps_direction_bicycling`、`maps_direction_driving`、`maps_direction_transit_integrated`、`maps_direction_walking`、`maps_distance`、`maps_geo`、`maps_ip_location`、`maps_regeocode`、`maps_schema_navi`、`maps_schema_personal_map`、`maps_schema_take_taxi`、`maps_search_detail`、`maps_text_search`、`maps_weather`。

---

## 7. 技能广场与 Skill 管理（Skill-Hub）

前缀：`https://moma.ke.com/skill-hub/api/v1`（**不加 `/api`**）

| 接口 | Method | 参数说明 | 关键返回字段 | 实测可用性 |
| --- | --- | --- | --- | --- |
| `/skill-square/list` | `GET` | **必填分页 `pageNum`, `pageSize`**；可选 `name`, `tags`, `orderField`, `orderBy`, `sourceSpaceId` | `page`, `skills`（全量 **142** 个） | **可用(200)** |
| `/skill-square/{skillId}` | `GET` | 路径 `skillId`（如 `10588`） | `name`, `category`, `description`, `installedCount`, `downloadUrl`, `allowScripts` | **可用(200) (250ms)** |
| `/skill-version/square-version/{skillId}` | `GET` | Query: `skillSource` (`square`) | `currentSquareVersionId`, `currentApprovalVersionId` | **可用(200) (181ms)** |
| `/skill-version/list` | `GET` | Query: **`skillId` + `spaceId`**（缺 `spaceId` 返回 400）, `pageNum`, `pageSize` | `page`, `skillVersions` | **可用(200) (278ms)** |
| `/skill-config/detail` | `GET` | Query: `skillId` 或 `userSkillId` | `formSchema`（仅带交互表单的技能存在；普通广场技能返回 `1001 技能配置不存在`） | **参数或前置条件校验(可达) (198ms)** |
| `/skill-space/list` | `GET` | `pageNum`, `pageSize`, `spaceId`, `name` | 空间技能分页列表 | **可用(200) (839ms)** |
| `/user-skill/installed/list` | `GET` | 无 | 已安装个人技能列表 | **可用(200) (182ms)** |
| `/user-skill/available/list` | `GET` | 可选 `keyword`, `pageNum`, `pageSize` | 当前可用个人技能 | **可用(200) (270ms)** |
| `/user-skill/all-installed` | `GET` | 无 | 所有来源已安装技能清单（个人/组织/空间） | **可用(200) (270ms)** |
| `/user-skill/list` | `GET` | 无 | 我创建的个人技能列表 | **可用(200) (215ms)** |
| `/org-skill/installed/list` | `GET` | 无 | 组织下发已安装技能 | **可用(200) (261ms)** |
| `/invoke-record/list` | `GET` | 无 | 最近技能调用记录（耗时约 3.8s） | **可用(200) (3872ms)** |
| `/session/list` | `GET` | `pageNum`, `pageSize`, `skillName` | 会话关联技能列表 | **可用(200) (205ms)** |
| `/skill-optimize/check` | `GET` | 无 | `data`（技能优化模式标识） | **可用(200) (192ms)** |
| `/chat-skill/install` | `POST` | Body: `{chatType, chatId, source, sourceSkillId, spaceId?}` | 向会话/专家安装技能 | 静态契约（未测写） |

---

## 8. 个人空间（Personal-Space）、存储（Storage）与知识库（KeBase）

| 接口 | Method | 参数说明 | 关键返回字段 | 实测可用性 |
| --- | --- | --- | --- | --- |
| `.../api/personal-space/stats` | `GET` | 无 | `total_items`, `favorite_items`, `files_items`, `lite_app_items`, `prd_items`, `prototype_items`, `picture_items` | **可用(200) (344ms)** |
| `.../api/personal-space/items` | `POST` | Body: `{page, page_size, ...}` | `items`, `total`, `total_pages` | **可用(200) (233ms)** |
| `.../api/personal-space/knowledge/stats` | `GET` | 可选 `title`, `status` | `file_count`, `text_count`, `total_count` | **可用(200) (234ms)** |
| `.../api/personal-space/knowledge/recent` | `GET` | Query: `limit` | 最近文本/文件知识列表 | **可用(200) (284ms)** |
| `.../api/personal-space/types` | `GET` | 无 | — | **服务端异常(HTTP 500) (177ms)**（异常不可用） |
| `moma.ke.com/storage/api/v1/spaces/personal/list` | `GET` | 无 | 个人文件空间列表 | **可用(200) (244ms)** |
| `moma.ke.com/storage/api/v1/file/ks-list` | `GET` | Query: **`spaceId` 必填** | `fileCount`, `folderCount`, `list`, `commonPrefixes` | **可用(200) (340ms)** |
| `moma.ke.com/storage/api/v1/access/constraint/list` | `GET` | Query: **`spaceId` 必填** | `groups`, `leaveAllowed`, `spaceId`, `total` | **可用(200) (254ms)** |
| `moma.ke.com/storage/api/v1/file/upload/multipart` | `POST` + `PUT` | 分片上传（`spaceId`, `filename`, `fileSize`） | `uploadId` -> `etag` -> `complete` | 静态契约（未测写） |
| `moma.ke.com/kebase/api/v1/wiki/rule-templates` | `GET` | Query: **`space_id` 必填** | 需 Space 成员权限；非成员 Space 返回 HTTP 403 | **权限受限(HTTP 403) (270ms)** |
| `moma.ke.com/kebase/api/v1/wiki/navigation` / `folders` / `index` | `GET` | Query: **`space_id` 必填** | 同上（非成员 Space 返回 403，路由可达） | **权限受限(HTTP 403) (195ms)** |
| `moma.ke.com/kespace/files/quota` | `GET` | 无 | S3/TOS 签名验证门禁 | **权限受限(HTTP 403) (217ms)** |

---

## 9. 数据分析（Moma-Data / Data-Agent）、设计、门店工具与 Falcon

| 接口（Base 除非注明均为 `.../api`） | Method | 参数说明 | 关键返回字段 | 实测可用性 |
| --- | --- | --- | --- | --- |
| `/moma-data/teams/list` | `GET` | 无 | 数据团队列表（实测 **200 个团队**） | **可用(200)** |
| `/moma-data/teams/my-teams` | `GET` | 无 | 我所属数据团队 `teams`, `total` | **可用(200) (426ms)** |
| `/moma-data/data-assets` | `GET` | 无 | 数据资产目录 | **可用(200)**（实测 5 条） |
| `/moma-data/column-permission-templates` | `GET` | 无 | 列权限模板列表 | **可用(200) (251ms)** |
| `/moma-data/aegis/authorization/status` | `GET` | 无 | Aegis 权限状态 | **可用(200) (339ms)** |
| `/moma-data/odin-chart/crontab-distribution` | `GET` | 无 | 定时同步任务时段分布 | **可用(200) (451ms)** |
| `/moma-data/cli/owner-table/rows` | `GET` | `asset_id`, `table`, `limit`, `offset`, `select` | 按列权限查询数据资产明细行 | 静态契约（需资产授权） |
| `/data-agent/cms/spaces` | `GET` | 无 | 语义分析域列表 | **可用(200)** |
| `/data-board-listing/capability` | `GET` | 无 | `can_publish` | **可用(200) (473ms)** |
| `/ai-analysis/indicator-assets` | `GET` | 无 | — | **服务端异常(内部错误/SQL) (195ms)**（服务端异常） |
| `/data-agent/ai-analysis/sessions` | `GET` | 无 | — | **权限受限(HTTP 403)** |
| `/design/entry-visible` | `GET` | 无 | 设计入口可见开关 | **可用(200) (197ms)** |
| `/design/domains` | `GET` | 无 | 设计领域列表 | **可用(200) (179ms)** |
| `/design/templates` | `GET` | `page`, `page_size` | 20 套 UI 规范模板 | **可用(200) (230ms)** |
| `/templates` / `/prototype/styles` / `/phone-devices/recommend` | `GET` | 无 | 模板/原型风格/推荐机型字典 | **可用(200) (180ms)** |
| `/studio/remix-template-settings/access` | `GET` | 无 | Remix 模板配置权限开关 | **可用(200) (254ms)** |
| `/announcements*` / `/messages` / `/plan/personal-todos/list` | `GET` | 无 | 公告、站内消息、个人待办 | **可用(200) (236ms)** |
| `https://app-moma.ke.com/falcon/city/list` | `GET` | 无 | `cities`（388 个城市字典，公开） | **可用(200) (251ms)** |
| `https://app-moma.ke.com/falcon/house/zu/house_info` | `GET` | **`house_id`**（编号或二手/普租/省心租/商办详情页 URL） | 全业务房源详情（实测 **12/12 全命中**；`floor_total` 上游存在异常；仅需应用 HMAC 签名） | **2026-11-20 签名后 200** |

### 9.1 Falcon 轻应用完整可用性与鉴权分层矩阵

> 稳定性与限流提醒：后台存在 `/api/admin/falcon-gateway-acl`（Redis `falcon:acl:*` 含 `audit`/`enforce` 双态与灰度白名单语义，静态面不可判断生产当前为只记录还是强制拦截）；历史突发测试（5 路并发 `chat/completions`）均 200 未见 429，且 `moma-sdk` 本地限流可被非浏览器客户端绕过，调用 Falcon 接口时务必自行做好客户端速率控制与重试保护。

| 鉴权层级 | 方法 | 路径（Base: `https://app-moma.ke.com`） | 参数 / 说明 | 实测状态与注意点 |
| --- | --- | --- | --- | --- |
| **公开匿名可达** | `GET` | `/falcon/city/list` | 无（不校验 `X-App-Id` 合法性） | **200**（388 城市字典） |
| **公开匿名可达** | `GET` | `/falcon/supabase-volc/<APP_ID>/auth/v1/settings` | 轻应用 GoTrue 设置 | **200**（`disable_signup=false`） |
| **公开匿名可达** | `GET/POST` | `/falcon/supabase-volc/<APP_ID>/storage/v1/{}` | 轻应用 Supabase 对象存储数据面（含 `object/public/*`、`bucket`） | `GET /bucket` **200**（匿名可见桶为 0） |
| **公开匿名可达（视 RLS）** | `GET` | `/falcon/supabase-volc/<APP_ID>/rest/v1/{table}` | 轻应用 PostgREST 数据表（如 `prompts`、`policy_news`） | 仅需公开 `anon` JWT（200；宽 RLS 风险面） |
| **仅应用 HMAC 签名** | `GET` | `/falcon/house/zu/house_info` | **`house_id`**（编号或二手/普租/省心租/商办详情页 URL） | **200**（12/12 命中；`floor_total` 上游异常；不校验 query 签名） |
| **仅应用 HMAC 签名** | `GET` | `/falcon/new_house/project_sug` | `city_id`, `query`, `page_size`, `page_num` | **200**（需路径规范化 HMAC 签名） |
| **仅应用 HMAC 签名** | `GET` | `/falcon/new_house/house_info` | `pid` | **200**（返回楼盘与 17 张图片条目） |
| **仅应用 HMAC 签名** | `POST` | `/falcon/web_search/search` | 政策/网页联网检索 | **200**（业务码 0） |
| **仅应用 HMAC 签名** | `POST` | `/falcon/ai_endpoints/v1/chat/completions` | OpenAI 兼容对话/视觉（前端传 `gpt-4-turbo` 等标识；实际视觉后端路由至 **`doubao-seed-1.6-251015`**） | **200**（支持流式；5 路并发均 200） |
| **仅应用 HMAC 签名** | `POST` | `/falcon/ai_endpoints/v1/images/edits` | 图片编辑/增强/风格化 | **200**（JPEG 2048×2048 等） |
| **仅应用 HMAC 签名** | `POST` | `/falcon/ai_endpoints/v1/images/generations` | 文生图（OpenAI 兼容：`model, prompt, size, stream`） | 静态契约（`ship-moma-Ba78WQDh.js`） |
| **仅应用 HMAC 签名** | `POST` | `/falcon/supabase-crypto/decrypt` | Supabase 字段解密代理（`X-Envelope-Key` 缺失时仍 `code=0`） | **200 `code=0`**（带错密钥时 400 `code=1`） |
| **强校验个人 Bearer JWT** | `GET` | `/falcon/aroute/users/page` | `query`, `pageNo`, `pageSize` | **匿名+签名 401**（需个人 Supabase JWT） |
| **强校验个人 Bearer JWT** | `GET` | `/falcon/aroute/users/detail` | `ucid` | **匿名+签名 401**（需个人 Supabase JWT） |
| **强校验个人 Bearer JWT** | `POST` | `/falcon/aroute/users/batch` | `ucids` | **匿名+签名 401**（需个人 Supabase JWT） |
| **强校验个人 Bearer JWT** | `GET` | `/falcon/aroute/ehr/user/superior` | `ucid` | **匿名+签名 401**（需个人 Supabase JWT） |
| **强校验个人 Bearer JWT** | `POST` | `/falcon/aroute/orgs/batch` | `orgCodes` | **匿名+签名 401**（需个人 Supabase JWT） |
| **强校验个人 Bearer JWT** | `GET` | `/falcon/supabase-volc/<APP_ID>/auth/v1/user` | 当前轻应用个人身份 | **无令牌 401；CAS 登录后 200** |
| **强校验个人 Bearer JWT** | `POST` | `/falcon/supabase-volc/<APP_ID>/functions/v1/{}` | 轻应用 Edge Functions 数据面 | **匿名 GET 401**（网关拦截） |
| **CAS 入口 / 静态待测** | `GET` | `/falcon/supabase-volc/<APP_ID>/auth/v1/authorize` | `provider=cas` 授权跳转 | **302**（跳转 `login.ke.com`） |
| **CAS 入口 / 静态待测** | `GET` | `/falcon/volc-cas-callback/<APP_ID>` | 火山 CAS 回调（实际回调域名亦含 `app-prd.ke.com`） | **302**（换取 Supabase session） |
| **静态待测** | `POST` | `/falcon/expert_agent/chats/{chat_id}/expert_agent` | 轻应用专家流式对话 SSE（配套 `/chats`、`/title`、`/cancel`、`/upload`） | 静态发现（`ship-index-sC9Sp2aO.js`） |
| **静态待测** | `POST` | `/falcon/cloud_vod/video_*`（4 接口）、`/falcon/stt/tts` | 视频批量上传/列表/详情/删除、语音合成 | 静态发现（`ship-index-sC9Sp2aO.js`） |
| **SDK 白名单前缀** | — | `/falcon/magic_tool`、`/falcon/training` | `ship-moma-sdk-prod.min.9020871f.js` 签名/代理白名单前缀（method 空） | 静态 SDK 白名单前缀 |

### 9.2 小 MO 伴随浮窗（Smart-MO）微服务接口表

> Origin 隔离说明：`smart-mo-api.ke.com`、`smart-mo.ke.com`、`moma.ke.com`、`app-moma.ke.com` 为相互独立的 Origin；本簇共 **9** 条接口记录（历史实测数据来自主站跨 Origin 观测与安全测试台账）。

| 接口 | Method | Base URL | 功能说明 | 历史实测状态 |
| --- | --- | --- | --- | --- |
| `/api/xiaomo/auth/login` | `GET` | `https://smart-mo-api.ke.com` | 小 MO 登录授权跳转入口（CAS 重定向） | **302** |
| `/api/auth/callback` | `GET` | `https://smart-mo-api.ke.com` | 小 MO API 后端子域认证回调 | **200** |
| `/api/auth/callback` | `GET` | `https://smart-mo.ke.com` | 小 MO 主站前端子域认证回调（SPA 壳） | **200**（HTML 1,209B） |
| `/api/auth/me` | `GET` | `https://smart-mo-api.ke.com` | 当前认证态/扩展身份查询 | **401**（未登录：`需要管理员登录`） |
| `/api/browser-extensions/current` | `GET` | `https://smart-mo-api.ke.com` | 浏览器扩展当前发布元数据（版本/文件名/SHA256/`extension_id`） | **200** |
| `/api/xiaomo/bootstrap` | `POST` | `https://smart-mo-api.ke.com` | 小 MO 伴随浮窗主初始化 | **401**（未登录） |
| `/api/xiaomo/page-visits` | `POST` | `https://smart-mo-api.ke.com` | 小 MO 页面访问埋点上报 | **401**（未登录） |
| `/api/xiaomo/pet/bootstrap` | `POST` | `https://smart-mo-api.ke.com` | 小 MO 桌宠伴随浮窗初始化（匿名 GET 返回 405） | **200** |
| `/api/public-assets/{}` | `GET` | `https://smart-mo-api.ke.com` | 公共动画资源读取 | **200** |

> 完整 **2,051** 条全站端点清单（Moma 主体 **1,932** / 豌豆 **110** / 小 MO **9**；含管理后台 `/admin/*`、离线治理、豌豆独立端 `/api/v1..v3/*` 及未直接测试的 BTG/Supabase 管控面写操作）见 [endpoints.csv](endpoints.csv) 与 [moma-api-catalog.xlsx](moma-api-catalog.xlsx)。底层 613 个 MOMA-API 能力网关接口（含质量清洗分级）详见 [MOMA-API-ABILITIES.md](MOMA-API-ABILITIES.md)。
