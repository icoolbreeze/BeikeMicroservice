# Moma API 可用性实测验证报告（2026-12-10）

## 1. 验证方法与安全边界

- **认证方式**：通过仓库既有凭证边界读取 CRM `TGC` 刷新材料（仅在内存中使用），经官方 CAS（`login.ke.com`）换取 `prd-assistant-token-prod` Cookie，访问已授权域名（`prd-assistant-backend.ke.com`、`moma.ke.com`、`app-moma.ke.com`）。
- **严格只读原则**：全部探测限定为只读 `GET`（及纯列表读取 `POST /api/personal-space/items` 与只读字典能力网关路由格式检查），**未执行任何创建、修改、删除、消息发送、LLM 消费调用、越权访问或第三方对象冒用**。
- **实测覆盖统计**：累计执行 **238** 次端点检查，按 `(Method, URL)` 去重后共计 **222** 个独立实测项：

| 验证结论分类 | 数量 | 说明 |
| --- | ---: | --- |
| **可用(200)** | 129 | HTTP 200 且业务码 `errno=0` / `code=0` / `status=0` / `success=true`，可直接用于只读调用 |
| **不可用(HTTP 404)** | 32 | 前端代码出现或历史存在，但当前线上网关返回 404 Not Found |
| **权限受限(HTTP 403)** | 15 | 普通员工账号无权限访问，服务端返回 HTTP 403 |
| **网关执行校验拦截(可达)** | 14 | 网关路由存在且响应体遵循 `{code:-1, success:false}`，需在有效会话运行时携带 `chatId` 与 `operateUcId` |
| **权限受限(业务403/无权限)** | 9 | HTTP 200 返回业务码 403/-1/1，明确提示需管理员/专家管理员/提供方成员身份 |
| **参数校验可达(400/422)** | 7 | FastAPI/Spring 参数校验拦截（400/422），补齐必需 Query 参数后即可调用（如已验证 `consent_type=1`、`platform=ios`、`space_id`、`skillId+spaceId`） |
| **参数或前置条件校验(可达)** | 6 | 接口路由可达且鉴权通过，因本次未传业务对象/分页条件返回业务校验提示（如 `spaceId 不能为空`） |
| **可用/业务提示** | 4 | 服务端返回可控业务提示（如未触发白名单或非目标状态） |
| **服务端异常(内部错误/SQL)** | 3 | 服务端返回内部异常或数据库 SQL 报错（`errno=1` / `错误`），当前账号调用失败 |
| **服务端异常(HTTP 500)** | 1 | 接口直接返回 HTTP 500 HTML 错误页 |
| **不可用(SPA回退/非API)** | 1 | 请求返回了前端 HTML 单页应用壳（非 API 路由） |
| **可用/需特定业务上下文** | 1 | 当前测试空会话无看板数据（`获取数据看板失败`），需已生成应用看板的会话 |

---

## 2. 关键实测发现与避坑结论（对比纯静态源码的关键纠偏）

1. **MOMA-API 613 能力真实执行路径与静态元数据差异**：
   - 静态元数据 `path` 字段写的 `/api/ability/execute/<abilityCode>` 在主站 `moma.ke.com` 与后端 `prd-assistant-backend.ke.com` 直接访问 **均返回 HTTP 404**。
   - 实际 Spring Cloud 网关执行路径为 **`POST https://prd-assistant-backend.ke.com/api/gateway/ability/execute/<abilityCode>`**（注意：即使上游业务 API 是 `GET`，调 Moma 网关也**必须使用 `POST`**；用 `GET` 访问会明确报错 `Request method 'GET' not supported`）。
   - 该网关执行接口在请求体 JSON 中依次强校验 **`chatId`**（未传报 `chatId 不可为空`）与 **`operateUcId`**（传入所属会话 `chatId` 后报 `operateUcId 不可为空`），表明该入口定位为 Agent/应用服务端运行时代理，不可脱离会话与操作者身份匿名/裸调。
2. **能力元数据 ID 与 Code 混用陷阱**：
   - `GET /api/gateway/ability/detail/{id}` **必须传数字 `id`**（例如 `24`、`118`），传字符串 `abilityCode` 会返回 `-1` 类型转换错误。
   - `GET /api/gateway/ability/{abilityCode}/my-permission` 相反，**必须传 `abilityCode`**（例如 `GXnGRdnEQxqRnbopnUbrGiykabBhMWXr`），传数字 `24` 返回 `接口不存在：24`。
   - `GET /api/gateway/ability/{abilityCode}/policies` 与 `/visibility` 校验提供方成员资格，非提供方成员返回 `无权限：当前用户不是该提供方成员`。
3. **同源域前缀分流（加 `/api` vs 不加 `/api`）**：
   - 主业务接口：`https://prd-assistant-backend.ke.com/api/*`（`moma.ke.com/api/*` 大多数也反代至此）。
   - **Skill-Hub / Storage / KeBase / Moma-Plaza 必须走 `https://moma.ke.com` 同源前缀（不加 `/api`）**：`/moma-plaza/api/web/*`、`/skill-hub/api/v1/*`、`/storage/api/v1/*`、`/kebase/api/v1/*`；将 `/kebase/...` 放到 `/api/kebase/...` 会 404。
   - `/skill-hub/api/v1/skill-square/list` 分页参数是 `pageNum` 与 `pageSize`（传 `page` 会始终返回第 1 页前 10 条）；广场技能详情接口是 `/skill-hub/api/v1/skill-square/{skillId}`（`/skill-config/detail` 仅用于带自定义配置表单的技能，普通广场技能返回 `1001 技能配置不存在`）。
   - `/gateway/agi-agent/v2/agent/chats/{chat_id}/messages` 与 `/messages/window` 默认按 `gzip` 压缩返回（`status: 0, msg: 'ok!'`），客户端需自动解压响应流。
4. **实测已暴露的服务端故障 / 废弃 404 接口清单**：
   - **HTTP 500**：`GET /api/personal-space/types`（返回 500 错误页，可用 `GET /api/personal-space/stats` 与 `POST /api/personal-space/items` 替代）。
   - **服务端内部报错（HTTP 200 `errno=1`）**：
     - `GET /api/ai-analysis/indicator-assets`：`pymysql.err.OperationalError (1054, Unknown column 'agentic_data_digital_assets.scope')`；
     - `GET /api/settings/models`：`服务器内部错误`（可改用 `GET /api/v1/switchable-models/user` 获取可切换模型列表，实测 200）；
     - `GET /api/chats/proxy/routes?chat_id=...`：`status: '错误', message: '数据库操作失败，请稍后重试'`。
   - **HTTP 404 Not Found**：`/api/user/row-permission-access`、`/api/connector/moma-api/groups`、`/api/btg/gitlab/auth/status`、`/api/moma-plaza/api/web/creator/me`（正确路径为 `/api/studio/remix/creator/me`，但需创作者权限 403）、`/api/kebase/api/v1/*`、`/kebase/api/v1/spaces/experts`、`/storage/api/v1/space/{spaceId}/summary`、`/api/ability/execute/*`。
   - **签名门禁**：`GET https://moma.ke.com/kespace/files/quota` 返回 `403 SignatureDoesNotMatch`（直通对象存储签名门禁）。

---

## 3. 逐条实测明细台账

| # | 模块 | 用例标识 | Method | URL（去敏模板） | HTTP | 耗时(ms) | 结论分类 | 实测详情 |
| ---: | --- | --- | --- | --- | ---: | ---: | --- | --- |
| 1 | `user_settings` | `check_auth` | `GET` | `https://prd-assistant-backend.ke.com/api/user/check-auth` | 200 | 161 | 可用(200) | HTTP 200 业务成功(auth_check_success) |
| 2 | `user_settings` | `api_keys_list` | `GET` | `https://prd-assistant-backend.ke.com/api/user/api-keys` | 200 | 219 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 3 | `user_settings` | `platform_keys_list` | `GET` | `https://prd-assistant-backend.ke.com/api/user/platform-keys` | 200 | 202 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 4 | `user_settings` | `product_stats` | `GET` | `https://prd-assistant-backend.ke.com/api/user/product-stats` | 200 | 269 | 可用(200) | HTTP 200 业务成功(获取用户产物统计成功) |
| 5 | `user_settings` | `city_report_access` | `GET` | `https://prd-assistant-backend.ke.com/api/user/city-report-access` | 200 | 220 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 6 | `user_settings` | `row_perm_access` | `GET` | `https://prd-assistant-backend.ke.com/api/user/row-permission-access` | 404 | 185 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 7 | `user_settings` | `ai_analysis_chat_access` | `GET` | `https://prd-assistant-backend.ke.com/api/user/ai-analysis-chat-access` | 200 | 187 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 8 | `user_settings` | `odin_board_access` | `GET` | `https://prd-assistant-backend.ke.com/api/user/odin-board-import-delegate-access` | 200 | 200 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 9 | `user_settings` | `approval_requests_mine` | `GET` | `https://prd-assistant-backend.ke.com/api/user-approval-requests/mine` | 200 | 218 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 10 | `user_settings` | `user_risk_consent` | `GET` | `https://prd-assistant-backend.ke.com/api/user-risk-consent` | 422 | 178 | 参数校验可达(400/422) | HTTP 422 ([{'type': 'missing', 'loc': ['query', 'consent_type'], 'msg': 'Field required', ) |
| 11 | `user_settings` | `feature_memory` | `GET` | `https://prd-assistant-backend.ke.com/api/feature/memory-management` | 200 | 168 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 12 | `user_settings` | `feature_model_sel` | `GET` | `https://prd-assistant-backend.ke.com/api/feature/model-selection` | 200 | 171 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 13 | `user_settings` | `feature_voice` | `GET` | `https://prd-assistant-backend.ke.com/api/feature/voice-input` | 200 | 190 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 14 | `user_settings` | `settings_models` | `GET` | `https://prd-assistant-backend.ke.com/api/settings/models` | 200 | 184 | 服务端异常(内部错误/SQL) | HTTP 200 errno=1 (服务器内部错误) |
| 15 | `user_settings` | `settings_modes` | `GET` | `https://prd-assistant-backend.ke.com/api/settings/modes` | 200 | 182 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 16 | `user_settings` | `aroute_brands` | `GET` | `https://prd-assistant-backend.ke.com/api/aroute/brand/list?q=%E8%B4%9D%E5%A3%B3` | 200 | 745 | 可用(200) | HTTP 200 业务成功(aroute_query_success) |
| 17 | `user_settings` | `aroute_cities` | `GET` | `https://prd-assistant-backend.ke.com/api/aroute/city/list?q=%E6%88%90%E9%83%BD` | 200 | 232 | 可用(200) | HTTP 200 业务成功(aroute_query_success) |
| 18 | `user_settings` | `aroute_orgs_search` | `GET` | `https://prd-assistant-backend.ke.com/api/aroute/orgs/search?q=%E6%88%90%E9%83%BD&limit=3` | 200 | 244 | 可用(200) | HTTP 200 业务成功(aroute_query_success) |
| 19 | `user_settings` | `aroute_orgs_tree` | `GET` | `https://prd-assistant-backend.ke.com/api/aroute/orgs/search-tree?q=%E6%88%90%E9%83%BD&limit=3` | 200 | 264 | 可用(200) | HTTP 200 业务成功(aroute_query_success) |
| 20 | `apps_plaza` | `plaza_asset_detail` | `GET` | `https://moma.ke.com/moma-plaza/api/web/asset-detail?asset_id={app_chat_id}&asset_type=app` | 200 | 334 | 可用(200) | HTTP 200 业务成功(success) |
| 21 | `apps_plaza` | `plaza_app_parent_chat` | `GET` | `https://moma.ke.com/moma-plaza/api/web/app-parent-chat?asset_id={app_chat_id}` | 200 | 497 | 可用(200) | HTTP 200 业务成功(success) |
| 22 | `apps_plaza` | `plaza_creator_me` | `GET` | `https://moma.ke.com/moma-plaza/api/web/creator/me` | 404 | 180 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 23 | `apps_plaza` | `my_apps` | `GET` | `https://prd-assistant-backend.ke.com/api/my-apps` | 200 | 199 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 24 | `apps_plaza` | `app_subscriptions` | `GET` | `https://prd-assistant-backend.ke.com/api/app-subscriptions` | 200 | 241 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 25 | `apps_plaza` | `app_subscriptions_groups` | `GET` | `https://prd-assistant-backend.ke.com/api/app-subscriptions/groups` | 200 | 190 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 26 | `apps_plaza` | `agentic_apps_available` | `GET` | `https://prd-assistant-backend.ke.com/api/agentic/apps/available` | 200 | 183 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 27 | `apps_plaza` | `homepage_cards` | `GET` | `https://prd-assistant-backend.ke.com/api/homepage-cards` | 200 | 208 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 28 | `apps_plaza` | `public_app_changelog` | `GET` | `https://prd-assistant-backend.ke.com/api/public/app-changelog?platform=mac&offset=0&limit=5` | 422 | 196 | 参数校验可达(400/422) | HTTP 422 ([{'type': 'literal_error', 'loc': ['query', 'platform'], 'msg': "Input should be) |
| 29 | `apps_plaza` | `lite_app_styles` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/lite_app/styles` | 200 | 188 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 30 | `apps_plaza` | `lite_app_tools_combos` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/lite_app/tools/combos` | 200 | 501 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 31 | `apps_plaza` | `lite_app_tools_recommend` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/lite_app/tools/recommend` | 200 | 573 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 32 | `apps_plaza` | `chats_publish_flow_cfg` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/agentic/publish-flow-config` | 200 | 194 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 33 | `apps_plaza` | `chats_collaborative` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/collaborative` | 200 | 203 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 34 | `apps_plaza` | `chat_detail_public_app` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/{app_chat_id}` | 200 | 214 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 35 | `apps_plaza` | `chat_versions_public_app` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/{app_chat_id}/versions?page=1&page_size=5` | 200 | 265 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 36 | `apps_plaza` | `chat_feedback_public_app` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/{app_chat_id}/feedback` | 200 | 201 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 37 | `apps_plaza` | `chat_permission_public_app` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/{app_chat_id}/permission` | 403 | 221 | 权限受限(HTTP 403) | HTTP 403 ({'code': 'workbench_access_denied', 'chat_id': '2c865a33-eb5c-478a-a8c3-20a642d4) |
| 38 | `apps_plaza` | `chat_can_copy` | `GET` | `https://prd-assistant-backend.ke.com/api/permission/chat/{app_chat_id}/can-copy` | 200 | 196 | 可用(200) | HTTP 200 业务成功(success) |
| 39 | `apps_plaza` | `announcements` | `GET` | `https://prd-assistant-backend.ke.com/api/announcements` | 200 | 236 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 40 | `apps_plaza` | `announcements_mascot` | `GET` | `https://prd-assistant-backend.ke.com/api/announcements/latest-mascot` | 200 | 191 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 41 | `apps_plaza` | `announcements_strong` | `GET` | `https://prd-assistant-backend.ke.com/api/announcements/latest-strong` | 200 | 170 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 42 | `apps_plaza` | `messages_list` | `GET` | `https://prd-assistant-backend.ke.com/api/messages` | 200 | 192 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 43 | `apps_plaza` | `personal_todos` | `GET` | `https://prd-assistant-backend.ke.com/api/plan/personal-todos/list` | 200 | 219 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 44 | `apps_plaza` | `design_entry_visible` | `GET` | `https://prd-assistant-backend.ke.com/api/design/entry-visible` | 200 | 197 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 45 | `apps_plaza` | `templates` | `GET` | `https://prd-assistant-backend.ke.com/api/templates` | 200 | 180 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 46 | `apps_plaza` | `prototype_styles` | `GET` | `https://prd-assistant-backend.ke.com/api/prototype/styles` | 200 | 170 | 可用(200) | HTTP 200 业务成功(获取原型风格模板列表成功) |
| 47 | `apps_plaza` | `phone_devices` | `GET` | `https://prd-assistant-backend.ke.com/api/phone-devices/recommend` | 200 | 228 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 48 | `apps_plaza` | `studio_remix_access` | `GET` | `https://prd-assistant-backend.ke.com/api/studio/remix-template-settings/access` | 200 | 254 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 49 | `apps_plaza` | `home_hint_access` | `GET` | `https://prd-assistant-backend.ke.com/api/home-hint/access` | 200 | 376 | 可用(200) | HTTP 200 业务成功(Success) |
| 50 | `apps_plaza` | `falcon_city_list_public` | `GET` | `https://app-moma.ke.com/falcon/city/list` | 200 | 251 | 可用(200) | HTTP 200 JSON |
| 51 | `experts` | `experts_platform_skill_opts` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/platform-skill-options` | 200 | 179 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 52 | `experts` | `experts_usage_dash_access` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/usage-dashboard/access` | 200 | 217 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 53 | `experts` | `im_default_expert` | `GET` | `https://prd-assistant-backend.ke.com/api/im-default-expert` | 200 | 228 | 可用(200) | HTTP 200 业务成功(Success) |
| 54 | `experts` | `im_default_expert_list` | `GET` | `https://prd-assistant-backend.ke.com/api/im-default-expert/experts` | 200 | 191 | 权限受限(业务403/无权限) | HTTP 200 code=403 (你没有团队配置权限,请联系管理员开通) |
| 55 | `experts` | `expert_xiaomo_published` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/{expert_id}/published` | 200 | 333 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 56 | `experts` | `expert_xiaomo_workbench` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/{expert_id}/workbench` | 200 | 261 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 57 | `experts` | `expert_xiaomo_connectors` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/{expert_id}/connectors` | 200 | 231 | 权限受限(业务403/无权限) | HTTP 200 code=1 (无权执行此专家操作) |
| 58 | `experts` | `expert_xiaomo_api_services` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/{expert_id}/api-services` | 403 | 261 | 权限受限(HTTP 403) | HTTP 403 (仅专家管理员可以维护服务授权) |
| 59 | `experts` | `expert_xiaomo_api_svc_cands` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/{expert_id}/api-service-candidates` | 422 | 178 | 参数校验可达(400/422) | HTTP 422 (请求参数不合法（query.keyword）) |
| 60 | `experts` | `expert_xiaomo_versions` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/{expert_id}/versions` | 200 | 229 | 权限受限(业务403/无权限) | HTTP 200 code=1 (无权执行此专家操作) |
| 61 | `experts` | `expert_cd_connectors` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/{expert_id}/connectors` | 200 | 233 | 权限受限(业务403/无权限) | HTTP 200 code=1 (无权执行此专家操作) |
| 62 | `experts` | `expert_cd_api_services` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/{expert_id}/api-services` | 403 | 222 | 权限受限(HTTP 403) | HTTP 403 (仅专家管理员可以维护服务授权) |
| 63 | `gateway` | `connector_moma_api_groups` | `GET` | `https://prd-assistant-backend.ke.com/api/connector/moma-api/groups` | 404 | 174 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 64 | `gateway` | `connector_feishu_scopes` | `GET` | `https://prd-assistant-backend.ke.com/api/connector/feishu/scope-categories` | 200 | 182 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 65 | `gateway` | `ability_category_tree` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/category/tree` | 200 | 262 | 可用(200) | HTTP 200 业务成功(ok) |
| 66 | `gateway` | `ability_provider_host_map` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/provider/moma/host-mapping` | 200 | 273 | 可用(200) | HTTP 200 业务成功(success) |
| 67 | `gateway` | `ability_provider_list` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/provider-list?providerCode=moma&page=1&pageSize=10` | 200 | 274 | 可用(200) | HTTP 200 业务成功(success) |
| 68 | `gateway` | `platform_api_abilities` | `GET` | `https://prd-assistant-backend.ke.com/api/platform-api/abilities?page=1&pageSize=10` | 200 | 213 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 69 | `gateway` | `ability_24_perm_keys` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr/my-permission` | 200 | 254 | 可用(200) | HTTP 200 业务成功(success) |
| 70 | `gateway` | `ability_24_id_my_perm` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/24/my-permission` | 200 | 240 | 参数或前置条件校验(可达) | HTTP 200 code=-1 (接口不存在：24) |
| 71 | `gateway` | `ability_118_perm_keys` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/u_20129746_a6f731aa/my-permission` | 200 | 261 | 可用(200) | HTTP 200 业务成功(success) |
| 72 | `gateway` | `ability_118_id_my_perm` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/118/my-permission` | 200 | 211 | 参数或前置条件校验(可达) | HTTP 200 code=-1 (接口不存在：118) |
| 73 | `gateway` | `ability_27_my_perm` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/u_28795083_5862438b/my-permission` | 200 | 220 | 可用(200) | HTTP 200 业务成功(success) |
| 74 | `gateway` | `ability_24_policies` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr/policies` | 200 | 205 | 权限受限(业务403/无权限) | HTTP 200 code=-1 (系统异常，请稍后重试:无权限：当前用户不是该提供方成员) |
| 75 | `gateway` | `ability_118_policies` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/u_20129746_a6f731aa/policies` | 200 | 206 | 权限受限(业务403/无权限) | HTTP 200 code=-1 (系统异常，请稍后重试:无权限：当前用户不是该提供方成员) |
| 76 | `gateway` | `ability_24_visibility` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr/visibility` | 200 | 242 | 权限受限(业务403/无权限) | HTTP 200 code=-1 (系统异常，请稍后重试:无权限：当前用户不是该提供方成员) |
| 77 | `skill_hub` | `skill_public_detail` | `GET` | `https://moma.ke.com/skill-hub/api/v1/skill-config/public-detail?skillId=10588` | 200 | 216 | 参数或前置条件校验(可达) | HTTP 200 code=1001 (技能配置不存在) |
| 78 | `skill_hub` | `skill_detail` | `GET` | `https://moma.ke.com/skill-hub/api/v1/skill-config/detail?skillId=10588` | 200 | 198 | 参数或前置条件校验(可达) | HTTP 200 code=1001 (技能配置不存在) |
| 79 | `skill_hub` | `skill_version_list` | `GET` | `https://moma.ke.com/skill-hub/api/v1/skill-version/list?skillId=10588` | 400 | 174 | 参数校验可达(400/422) | HTTP 400 (Bad Request) |
| 80 | `skill_hub` | `skill_square_version` | `GET` | `https://moma.ke.com/skill-hub/api/v1/skill-version/square-version/10588?skillSource=square` | 200 | 181 | 可用(200) | HTTP 200 业务成功(ok) |
| 81 | `skill_hub` | `skill_space_list` | `GET` | `https://moma.ke.com/skill-hub/api/v1/skill-space/list?pageNum=1&pageSize=10` | 200 | 839 | 可用(200) | HTTP 200 业务成功(ok) |
| 82 | `skill_hub` | `user_skill_installed` | `GET` | `https://moma.ke.com/skill-hub/api/v1/user-skill/installed/list` | 200 | 182 | 可用(200) | HTTP 200 业务成功(ok) |
| 83 | `skill_hub` | `user_skill_available` | `GET` | `https://moma.ke.com/skill-hub/api/v1/user-skill/available/list` | 200 | 270 | 可用(200) | HTTP 200 业务成功(ok) |
| 84 | `skill_hub` | `user_skill_all_installed` | `GET` | `https://moma.ke.com/skill-hub/api/v1/user-skill/all-installed` | 200 | 270 | 可用(200) | HTTP 200 业务成功(ok) |
| 85 | `skill_hub` | `user_skill_list` | `GET` | `https://moma.ke.com/skill-hub/api/v1/user-skill/list` | 200 | 215 | 可用(200) | HTTP 200 业务成功(ok) |
| 86 | `skill_hub` | `org_skill_installed` | `GET` | `https://moma.ke.com/skill-hub/api/v1/org-skill/installed/list` | 200 | 261 | 可用(200) | HTTP 200 业务成功(ok) |
| 87 | `skill_hub` | `skill_invoke_record` | `GET` | `https://moma.ke.com/skill-hub/api/v1/invoke-record/list` | 200 | 3872 | 可用(200) | HTTP 200 业务成功(ok) |
| 88 | `skill_hub` | `skill_session_list` | `GET` | `https://moma.ke.com/skill-hub/api/v1/session/list?pageNum=1&pageSize=5` | 200 | 205 | 可用(200) | HTTP 200 业务成功(ok) |
| 89 | `skill_hub` | `skill_optimize_check` | `GET` | `https://moma.ke.com/skill-hub/api/v1/skill-optimize/check` | 200 | 192 | 可用(200) | HTTP 200 业务成功(ok) |
| 90 | `storage_wiki` | `storage_constraint_list` | `GET` | `https://moma.ke.com/storage/api/v1/access/constraint/list` | 200 | 182 | 参数或前置条件校验(可达) | HTTP 200 code=-1 (spaceId 不能为空) |
| 91 | `storage_wiki` | `storage_ks_list` | `GET` | `https://moma.ke.com/storage/api/v1/file/ks-list` | 200 | 187 | 参数或前置条件校验(可达) | HTTP 200 code=-1 (spaceId 不能为空) |
| 92 | `storage_wiki` | `kebase_rule_templates_moma` | `GET` | `https://moma.ke.com/kebase/api/v1/wiki/rule-templates` | 422 | 234 | 参数校验可达(400/422) | HTTP 422 () |
| 93 | `storage_wiki` | `kebase_rule_templates_backend` | `GET` | `https://prd-assistant-backend.ke.com/api/kebase/api/v1/wiki/rule-templates` | 404 | 200 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 94 | `storage_wiki` | `kebase_spaces_experts_moma` | `GET` | `https://moma.ke.com/kebase/api/v1/spaces/experts` | 404 | 205 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 95 | `storage_wiki` | `personal_space_stats` | `GET` | `https://prd-assistant-backend.ke.com/api/personal-space/stats` | 200 | 344 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 96 | `storage_wiki` | `personal_space_types` | `GET` | `https://prd-assistant-backend.ke.com/api/personal-space/types` | 500 | 177 | 服务端异常(HTTP 500) | HTTP 500 Server Error |
| 97 | `storage_wiki` | `personal_space_kw_stats` | `GET` | `https://prd-assistant-backend.ke.com/api/personal-space/knowledge/stats` | 200 | 234 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 98 | `storage_wiki` | `personal_space_kw_recent` | `GET` | `https://prd-assistant-backend.ke.com/api/personal-space/knowledge/recent?limit=10` | 200 | 284 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 99 | `data_bi` | `moma_data_col_templates` | `GET` | `https://prd-assistant-backend.ke.com/api/moma-data/column-permission-templates` | 200 | 251 | 可用(200) | HTTP 200 业务成功(ok) |
| 100 | `data_bi` | `moma_data_aegis_status` | `GET` | `https://prd-assistant-backend.ke.com/api/moma-data/aegis/authorization/status` | 200 | 339 | 可用(200) | HTTP 200 业务成功(ok) |
| 101 | `data_bi` | `moma_data_crontab_dist` | `GET` | `https://prd-assistant-backend.ke.com/api/moma-data/odin-chart/crontab-distribution` | 200 | 451 | 可用(200) | HTTP 200 业务成功(success) |
| 102 | `data_bi` | `data_board_capability` | `GET` | `https://prd-assistant-backend.ke.com/api/data-board-listing/capability` | 200 | 473 | 可用(200) | HTTP 200 业务成功(ok) |
| 103 | `data_bi` | `ai_analysis_indicators` | `GET` | `https://prd-assistant-backend.ke.com/api/ai-analysis/indicator-assets` | 200 | 195 | 服务端异常(内部错误/SQL) | HTTP 200 errno=1 ((pymysql.err.OperationalError) (1054, "Unknown column 'agentic_data_digital_asse) |
| 104 | `friday_btg` | `agi_agent_chat_types` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/agi-agent/v1/tool-box/chat-types` | 200 | 184 | 可用(200) | HTTP 200 业务成功(ok!) |
| 105 | `friday_btg` | `friday_ai_me` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/friday/v1/friday-ai/me` | 200 | 207 | 可用(200) | HTTP 200 业务成功(ok!) |
| 106 | `friday_btg` | `btg_serverless_list` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/semi-managed/api/btg/web/serverless/list` | 200 | 190 | 可用/业务提示 | HTTP 200 (系统内部错误: Required request parameter 'projectId' for method parameter type Long is not prese |
| 107 | `friday_btg` | `btg_task_list` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/semi-managed/api/btg/web/task/list` | 200 | 190 | 可用/业务提示 | HTTP 200 (系统内部错误: Required request parameter 'projectId' for method parameter type Long is not prese |
| 108 | `friday_btg` | `btg_supabase_workspaces` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/semi-managed/api/btg/supabase/workspace/list` | 200 | 205 | 可用/业务提示 | HTTP 200 (系统内部错误: Required request parameter 'projectId' for method parameter type Long is not prese |
| 109 | `friday_btg` | `btg_gitlab_auth_status` | `GET` | `https://prd-assistant-backend.ke.com/api/btg/gitlab/auth/status` | 404 | 179 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 110 | `ability_execute` | `exec_24_uc_cities` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr` | 404 | 179 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 111 | `ability_execute` | `exec_27_bhjia_cities` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_28795083_5862438b` | 404 | 196 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 112 | `ability_execute` | `exec_61_bhjia_constants` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_31421099_ee4bcc04` | 404 | 191 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 113 | `ability_execute` | `exec_240_lft_banks` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_30716629_f6f4d3b2` | 404 | 222 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 114 | `ability_execute` | `exec_255_sinan_projects` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_29379019_f89a9795` | 404 | 207 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 115 | `ability_execute` | `exec_348_sinan_city_code` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_31201081_51b83391` | 404 | 223 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 116 | `ability_execute` | `exec_657_fssc_nodes` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_31717296_30735bf7` | 404 | 185 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 117 | `ability_execute` | `exec_665_amap_district_cd` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_30759234_4110ddfe?keywords=%E6%88%90%E9%83%BD&subdistrict=1` | 404 | 188 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 118 | `ability_execute` | `exec_686_iot_org_tree` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_31535748_75f96f41` | 404 | 180 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 119 | `ability_execute` | `exec_772_design_ai_teach` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_26603335_99f0e20e` | 404 | 200 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 120 | `ability_execute` | `exec_786_xinxuan_cities` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_31009478_a6ce45d0` | 404 | 213 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 121 | `ability_execute` | `exec_804_design_filter_opts` | `GET` | `https://prd-assistant-backend.ke.com/api/ability/execute/u_31441249_a361ab29` | 404 | 196 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 122 | `user_settings` | `user_risk_consent_1` | `GET` | `https://prd-assistant-backend.ke.com/api/user-risk-consent?consent_type=1` | 200 | 194 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 123 | `apps_plaza` | `public_app_changelog_ios` | `GET` | `https://prd-assistant-backend.ke.com/api/public/app-changelog?platform=ios&offset=0&limit=5` | 200 | 223 | 可用(200) | HTTP 200 业务成功(Success) |
| 124 | `apps_plaza` | `studio_remix_creator_me` | `GET` | `https://prd-assistant-backend.ke.com/api/studio/remix/creator/me` | 403 | 210 | 权限受限(HTTP 403) | HTTP 403 (请先完成视频创作申请) |
| 125 | `apps_plaza` | `studio_remix_creators_hot` | `GET` | `https://prd-assistant-backend.ke.com/api/studio/remix/creators?tab=hot&page=1&page_size=5` | 403 | 254 | 权限受限(HTTP 403) | HTTP 403 (请先完成视频创作申请) |
| 126 | `apps_plaza` | `studio_remix_creators_home` | `GET` | `https://prd-assistant-backend.ke.com/api/studio/remix/creators/home` | 403 | 218 | 权限受限(HTTP 403) | HTTP 403 (请先完成视频创作申请) |
| 127 | `data_bi` | `moma_data_my_teams` | `GET` | `https://prd-assistant-backend.ke.com/api/moma-data/teams/my-teams` | 200 | 426 | 可用(200) | HTTP 200 业务成功(ok) |
| 128 | `skill_hub` | `skill_square_detail_10588` | `GET` | `https://moma.ke.com/skill-hub/api/v1/skill-square/10588` | 200 | 250 | 可用(200) | HTTP 200 业务成功(ok) |
| 129 | `skill_hub` | `skill_version_list_space` | `GET` | `https://moma.ke.com/skill-hub/api/v1/skill-version/list?skillId=10588&spaceId={space_id}&pageNum=1&pageSize=10` | 200 | 278 | 可用(200) | HTTP 200 业务成功(ok) |
| 130 | `storage_wiki` | `storage_space_summary` | `GET` | `https://moma.ke.com/storage/api/v1/space/{space_id}/summary` | 404 | 189 | 不可用(HTTP 404) | HTTP 404 (接口不存在: GET /storage/api/v1/space/space-adb091f14fea/summary) |
| 131 | `storage_wiki` | `storage_constraint_list_sp` | `GET` | `https://moma.ke.com/storage/api/v1/access/constraint/list?spaceId={space_id}` | 200 | 254 | 可用(200) | HTTP 200 业务成功(ok) |
| 132 | `storage_wiki` | `storage_ks_list_sp` | `GET` | `https://moma.ke.com/storage/api/v1/file/ks-list?spaceId={space_id}` | 200 | 340 | 可用(200) | HTTP 200 业务成功(ok) |
| 133 | `storage_wiki` | `kebase_rule_templates_sp` | `GET` | `https://moma.ke.com/kebase/api/v1/wiki/rule-templates?space_id={space_id}` | 403 | 270 | 权限受限(HTTP 403) | HTTP 403 () |
| 134 | `storage_wiki` | `kebase_wiki_navigation_sp` | `GET` | `https://moma.ke.com/kebase/api/v1/wiki/navigation?space_id={space_id}` | 403 | 195 | 权限受限(HTTP 403) | HTTP 403 () |
| 135 | `storage_wiki` | `kebase_wiki_folders_sp` | `GET` | `https://moma.ke.com/kebase/api/v1/wiki/folders?space_id={space_id}` | 403 | 231 | 权限受限(HTTP 403) | HTTP 403 () |
| 136 | `storage_wiki` | `kebase_wiki_index_sp` | `GET` | `https://moma.ke.com/kebase/api/v1/wiki/index?space_id={space_id}` | 403 | 206 | 权限受限(HTTP 403) | HTTP 403 () |
| 137 | `storage_wiki` | `kebase_wiki_pub_status_sp` | `GET` | `https://moma.ke.com/kebase/api/v1/wiki/builds/public-status?space_id={space_id}` | 403 | 224 | 权限受限(HTTP 403) | HTTP 403 () |
| 138 | `storage_wiki` | `kebase_search_space_stats` | `GET` | `https://moma.ke.com/kebase/api/v1/search/space-stats?spaceId={space_id}` | 422 | 191 | 参数校验可达(400/422) | HTTP 422 () |
| 139 | `storage_wiki` | `kespace_files_quota_moma` | `GET` | `https://moma.ke.com/kespace/files/quota` | 403 | 217 | 权限受限(HTTP 403) | HTTP 403 () |
| 140 | `storage_wiki` | `kespace_files_quota_api` | `GET` | `https://prd-assistant-backend.ke.com/api/kespace/files/quota` | 404 | 202 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 141 | `ability_execute` | `exec_24_moma_api` | `GET` | `https://moma.ke.com/api/ability/execute/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr` | 404 | 223 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 142 | `ability_execute` | `exec_24_backend_root` | `GET` | `https://prd-assistant-backend.ke.com/ability/execute/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr` | 404 | 177 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 143 | `ability_execute` | `exec_24_backend_gw_api` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr` | 200 | 200 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (系统异常，请稍后重试:Request method 'GET' not supported) |
| 144 | `ability_execute` | `exec_24_moma_gw` | `GET` | `https://moma.ke.com/gateway/ability/execute/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr` | 200 | 211 | 不可用(SPA回退/非API) | HTTP 200 HTML前端回退(非后端API) |
| 145 | `ability_execute` | `exec_27_moma_api` | `GET` | `https://moma.ke.com/api/ability/execute/u_28795083_5862438b` | 404 | 204 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 146 | `ability_execute` | `exec_27_backend_gw_api` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_28795083_5862438b` | 200 | 180 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (系统异常，请稍后重试:Request method 'GET' not supported) |
| 147 | `gateway` | `ability_amap_perm_keys` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/u_30759234_4110ddfe/my-permission` | 200 | 204 | 可用(200) | HTTP 200 业务成功(success) |
| 148 | `storage_wiki` | `storage_spaces_personal_moma` | `GET` | `https://moma.ke.com/storage/api/v1/spaces/personal/list` | 200 | 244 | 可用(200) | HTTP 200 业务成功(ok) |
| 149 | `storage_wiki` | `personal_space_items_post` | `POST` | `https://prd-assistant-backend.ke.com/api/personal-space/items` | 200 | 233 | 可用(200) | HTTP 200 业务成功(操作成功) |
| 150 | `ability_execute` | `post_exec_24_root` | `POST` | `https://prd-assistant-backend.ke.com/api/ability/execute/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr` | 404 | 224 | 不可用(HTTP 404) | HTTP 404 (Not Found) |
| 151 | `ability_execute` | `exec_24_header_XChatId` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/GXnGRdnEQxqRnbopnUbrGiykabBhMWXr` | 200 | 217 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 152 | `ability_execute` | `exec_27_query_chatId` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_28795083_5862438b` | 200 | 220 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 153 | `ability_execute` | `post_exec_61_gw_bhjia_consts` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_31421099_ee4bcc04` | 200 | 225 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 154 | `ability_execute` | `post_exec_240_gw_lft_banks` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_30716629_f6f4d3b2` | 200 | 222 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 155 | `ability_execute` | `post_exec_255_gw_sinan_proj` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_29379019_f89a9795` | 200 | 208 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 156 | `ability_execute` | `post_exec_348_gw_sinan_city` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_31201081_51b83391` | 200 | 243 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 157 | `ability_execute` | `post_exec_657_gw_fssc_nodes` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_31717296_30735bf7` | 200 | 220 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 158 | `ability_execute` | `exec_665_amap_query_chatId` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_30759234_4110ddfe` | 200 | 238 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 159 | `ability_execute` | `post_exec_686_gw_iot_org` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_31535748_75f96f41` | 200 | 238 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 160 | `ability_execute` | `post_exec_772_gw_design_teach` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_26603335_99f0e20e` | 200 | 201 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 161 | `ability_execute` | `post_exec_786_gw_xinxuan_city` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_31009478_a6ce45d0` | 200 | 239 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 162 | `ability_execute` | `post_exec_804_gw_design_filt` | `POST` | `https://prd-assistant-backend.ke.com/api/gateway/ability/execute/u_31441249_a361ab29` | 200 | 182 | 网关执行校验拦截(可达) | HTTP 200 code=-1 (chatId 不可为空) |
| 163 | `chat_agent` | `agentic_mentions_latest` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/{chat_id}/agentic/mentions/latest?type=skill` | 200 | 201 | 权限受限(业务403/无权限) | HTTP 200 code=None (会话不存在或无权限) |
| 164 | `chat_agent` | `chat_dashboard_own` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/{chat_id}/dashboard` | 200 | 269 | 可用/需特定业务上下文 | HTTP 200 errno=None (获取数据看板失败，请稍后重试) |
| 165 | `chat_agent` | `chat_permission_own` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/{chat_id}/permission` | 200 | 206 | 可用(200) | HTTP 200 JSON |
| 166 | `chat_agent` | `chat_ext_files` | `GET` | `https://prd-assistant-backend.ke.com/api/moma_agent/message-ext-files/chat/{chat_id}` | 200 | 207 | 可用(200) | HTTP 200 JSON |
| 167 | `chat_agent` | `cron_installed` | `GET` | `https://prd-assistant-backend.ke.com/api/cron/installed?chat_id={chat_id}` | 200 | 316 | 可用(200) | HTTP 200 JSON |
| 168 | `chat_agent` | `chats_proxy_routes` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/proxy/routes?chat_id={chat_id}` | 200 | 188 | 服务端异常(内部错误/SQL) | HTTP 200 errno=None (数据库操作失败，请稍后重试) |
| 169 | `chat_agent` | `domain_mapping_chat` | `GET` | `https://prd-assistant-backend.ke.com/api/domain-mapping/chat/{chat_id}?chat_id={chat_id}` | 200 | 204 | 可用(200) | HTTP 200 JSON |
| 170 | `chat_agent` | `chats_security_summary` | `GET` | `https://prd-assistant-backend.ke.com/api/chats/{chat_id}/security-check/summary` | 200 | 223 | 可用(200) | HTTP 200 JSON |
| 171 | `chat_agent` | `agi_agent_msgs` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/agi-agent/v2/agent/chats/{chat_id}/messages?page_size=5&order=desc` | 200 | 483 | 可用(200) | HTTP 200 JSON |
| 172 | `chat_agent` | `agi_agent_msgs_win` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/agi-agent/v2/agent/chats/{chat_id}/messages/window` | 200 | 400 | 可用(200) | HTTP 200 JSON |
| 173 | `data_bi` | `data_agent_spaces` | `GET` | `https://prd-assistant-backend.ke.com/api/data-agent/cms/spaces` | 200 | - | 可用(200) | HTTP 200 业务成功(操作成功，返回语义分析域) |
| 174 | `baseline_probe` | `user_info` | `GET` | `https://prd-assistant-backend.ke.com/api/user/info` | 200 | 374 | 可用(200) | HTTP 200 code/errno=0 |
| 175 | `baseline_probe` | `personal_bootstrap` | `GET` | `https://prd-assistant-backend.ke.com/api/user/homepage/personal-bootstrap` | 200 | 214 | 可用(200) | HTTP 200 code/errno=0 |
| 176 | `baseline_probe` | `public_bootstrap` | `GET` | `https://prd-assistant-backend.ke.com/api/public/homepage/bootstrap` | 200 | 196 | 可用(200) | HTTP 200 code/errno=0 |
| 177 | `baseline_probe` | `public_config` | `GET` | `https://prd-assistant-backend.ke.com/api/public/homepage/config` | 200 | 175 | 可用(200) | HTTP 200 code/errno=0 |
| 178 | `baseline_probe` | `my_apps` | `GET` | `https://prd-assistant-backend.ke.com/api/tab-display/my-apps` | 200 | 194 | 可用(200) | HTTP 200 code/errno=0 |
| 179 | `baseline_probe` | `mine_entries` | `GET` | `https://prd-assistant-backend.ke.com/api/tab-display/mine-entries` | 200 | 546 | 可用(200) | HTTP 200 code/errno=0 |
| 180 | `baseline_probe` | `tab_access` | `GET` | `https://prd-assistant-backend.ke.com/api/tab-display/access` | 200 | 258 | 可用(200) | HTTP 200 code/errno=0 |
| 181 | `baseline_probe` | `tab_options` | `GET` | `https://prd-assistant-backend.ke.com/api/tab-display/tab-options` | 200 | 206 | 可用(200) | HTTP 200 code/errno=0 |
| 182 | `baseline_probe` | `tab_types` | `GET` | `https://prd-assistant-backend.ke.com/api/tab-display/tab-types` | 200 | 213 | 可用(200) | HTTP 200 code/errno=0 |
| 183 | `baseline_probe` | `experts` | `GET` | `https://prd-assistant-backend.ke.com/api/experts` | 200 | 436 | 可用(200) | HTTP 200 code/errno=0 |
| 184 | `baseline_probe` | `experts_accessible` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/accessible` | 200 | 1064 | 可用(200) | HTTP 200 code/errno=0 |
| 185 | `baseline_probe` | `experts_tags` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/tags` | 200 | 196 | 可用(200) | HTTP 200 code/errno=0 |
| 186 | `baseline_probe` | `experts_recent` | `GET` | `https://prd-assistant-backend.ke.com/api/experts/recent` | 200 | 204 | 可用(200) | HTTP 200 code/errno=0 |
| 187 | `baseline_probe` | `connectors` | `GET` | `https://prd-assistant-backend.ke.com/api/connector/list` | 200 | 297 | 可用(200) | HTTP 200 code/errno=0 |
| 188 | `baseline_probe` | `announcement_latest` | `GET` | `https://prd-assistant-backend.ke.com/api/announcements/latest` | 200 | 179 | 可用(200) | HTTP 200 code/errno=0 |
| 189 | `baseline_probe` | `design_domains` | `GET` | `https://prd-assistant-backend.ke.com/api/design/domains` | 200 | 179 | 可用(200) | HTTP 200 code/errno=0 |
| 190 | `baseline_probe` | `design_templates` | `GET` | `https://prd-assistant-backend.ke.com/api/design/templates` | 200 | 230 | 可用(200) | HTTP 200 code/errno=0 |
| 191 | `baseline_probe` | `user_api_services` | `GET` | `https://prd-assistant-backend.ke.com/api/user/api-services` | 200 | 196 | 可用(200) | HTTP 200 code/errno=0 |
| 192 | `baseline_probe` | `gateway_abilities` | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/browse` | 200 | 278 | 可用(200) | HTTP 200 code/errno=0 |
| 193 | `baseline_probe` | `platform_categories` | `GET` | `https://prd-assistant-backend.ke.com/api/platform-api/categories` | 200 | 228 | 可用(200) | HTTP 200 code/errno=0 |
| 194 | `baseline_probe` | `/skill-hub/api/v1/user-skill/installed/list` | `GET` | `https://prd-assistant-backend.ke.com/api/skill-hub/api/v1/user-skill/installed/list` | 200 | 211 | 可用(200) | HTTP 200 code/errno=0 |
| 195 | `baseline_probe` | `/skill-hub/api/v1/skill-square/list` | `GET` | `https://prd-assistant-backend.ke.com/api/skill-hub/api/v1/skill-square/list` | 200 | 453 | 可用(200) | HTTP 200 code/errno=0 |
| 196 | `baseline_probe` | `/storage/api/v1/spaces/personal/list` | `GET` | `https://prd-assistant-backend.ke.com/api/storage/api/v1/spaces/personal/list` | 404 | 201 | 不可用(HTTP 404) | HTTP 404 |
| 197 | `baseline_probe` | `cron_jobs` | `GET` | `https://prd-assistant-backend.ke.com/api/cron/jobs` | 422 | 189 | 参数校验可达(400/422) | HTTP 422 () |
| 198 | `baseline_probe` | `messages_unread` | `GET` | `https://prd-assistant-backend.ke.com/api/messages/unread-summary` | 200 | 204 | 可用(200) | HTTP 200 code/errno=0 |
| 199 | `baseline_probe` | `recent_artifacts` | `GET` | `https://prd-assistant-backend.ke.com/api/recent-artifacts` | 200 | 215 | 可用(200) | HTTP 200 code/errno=0 |
| 200 | `baseline_probe` | `/api/ai-analysis/sessions` | `GET` | `https://prd-assistant-backend.ke.com/api/ai-analysis/sessions` | 403 | 178 | 权限受限(HTTP 403) | HTTP 403 |
| 201 | `baseline_probe` | `chats_history` | `GET` | `https://prd-assistant-backend.ke.com/api/chats` | 200 | 219 | 可用(200) | HTTP 200 code/errno=0 |
| 202 | `baseline_probe` | `user_config` | `GET` | `https://prd-assistant-backend.ke.com/api/user/config` | 200 | 191 | 可用(200) | HTTP 200 code/errno=0 |
| 203 | `baseline_probe` | `points` | `GET` | `https://prd-assistant-backend.ke.com/api/user/points/balance` | 200 | 203 | 权限受限(业务403/无权限) | HTTP 200 code=401 () |
| 204 | `baseline_probe` | `models` | `GET` | `https://prd-assistant-backend.ke.com/api/v1/switchable-models/user` | 200 | 185 | 可用(200) | HTTP 200 JSON |
| 205 | `baseline_probe` | `watermark` | `GET` | `https://prd-assistant-backend.ke.com/api/moma_agent/message-ext-files/watermark-default-text` | 200 | 201 | 可用(200) | HTTP 200 code/errno=0 |
| 206 | `baseline_probe` | `disclaimer` | `GET` | `https://prd-assistant-backend.ke.com/api/space-expert-disclaimer` | 200 | 216 | 可用(200) | HTTP 200 code/errno=0 |
| 207 | `baseline_probe` | `access_assistant` | `GET` | `https://prd-assistant-backend.ke.com/api/user/assistant-access` | 200 | 181 | 可用(200) | HTTP 200 code/errno=0 |
| 208 | `baseline_probe` | `access_ai_analysis` | `GET` | `https://prd-assistant-backend.ke.com/api/user/ai-analysis-access` | 200 | 158 | 可用(200) | HTTP 200 code/errno=0 |
| 209 | `baseline_probe` | `access_collab` | `GET` | `https://prd-assistant-backend.ke.com/api/user/collab-access` | 200 | 166 | 可用(200) | HTTP 200 code/errno=0 |
| 210 | `baseline_probe` | `/storage/api/v1/file/count` | `GET` | `https://prd-assistant-backend.ke.com/api/storage/api/v1/file/count` | 404 | 176 | 不可用(HTTP 404) | HTTP 404 |
| 211 | `baseline_probe` | `/web/project/list` | `GET` | `https://prd-assistant-backend.ke.com/api/web/project/list` | 404 | 230 | 不可用(HTTP 404) | HTTP 404 |
| 212 | `baseline_probe` | `/home-hint/list` | `GET` | `https://prd-assistant-backend.ke.com/api/home-hint/list` | 404 | 192 | 不可用(HTTP 404) | HTTP 404 |
| 213 | `baseline_probe` | `/api/scheduled-tasks` | `GET` | `https://prd-assistant-backend.ke.com/api/scheduled-tasks` | 200 | 189 | 可用(200) | HTTP 200 code/errno=0 |
| 214 | `baseline_probe` | `/api/scheduled-tasks/list` | `GET` | `https://prd-assistant-backend.ke.com/api/scheduled-tasks/list` | 200 | 201 | 可用(200) | HTTP 200 code/errno=0 |
| 215 | `baseline_probe` | `/api/creator/works` | `GET` | `https://prd-assistant-backend.ke.com/api/creator/works` | 404 | 196 | 不可用(HTTP 404) | HTTP 404 |
| 216 | `baseline_probe` | `/api/creator/invitations` | `GET` | `https://prd-assistant-backend.ke.com/api/creator/invitations` | 404 | 163 | 不可用(HTTP 404) | HTTP 404 |
| 217 | `baseline_probe` | `/api/voices` | `GET` | `https://prd-assistant-backend.ke.com/api/voices` | 404 | 177 | 不可用(HTTP 404) | HTTP 404 |
| 218 | `baseline_probe` | `/api/wps/file/list` | `GET` | `https://prd-assistant-backend.ke.com/api/wps/file/list` | 404 | 190 | 不可用(HTTP 404) | HTTP 404 |
| 219 | `baseline_probe` | `/api/admin/experts` | `GET` | `https://prd-assistant-backend.ke.com/api/admin/experts` | 403 | 209 | 权限受限(HTTP 403) | HTTP 403 |
| 220 | `baseline_probe` | `/api/admin/connectors` | `GET` | `https://prd-assistant-backend.ke.com/api/admin/connectors` | 403 | 208 | 权限受限(HTTP 403) | HTTP 403 |
| 221 | `baseline_probe` | `/api/offline/queue-stat` | `GET` | `https://prd-assistant-backend.ke.com/api/offline/queue-stat` | 200 | 184 | 可用(200) | HTTP 200 code/errno=0 |
| 222 | `baseline_probe` | `/api/data-security/scan-overview` | `GET` | `https://prd-assistant-backend.ke.com/api/data-security/scan-overview` | 200 | 5294 | 可用/业务提示 | HTTP 200 () |

---

## 4. 2026-12-11 审核修订与口径校准

为消除静态字面量与已验证后端 API 混算导致的覆盖率虚高，并修正首轮成表中的字段错位、基址错标与路由遗漏，2026-12-11 通过离线可复现脚本 [revise_catalog_20261211.py](../../scripts/moma_api_mining/revise_catalog_20261211.py) 对全量目录与 [summary.json](summary.json) 完成以下修订与口径对齐：

### 4.1 覆盖率诚实口径分层

| 口径维度 | 数量 | 说明 |
| --- | ---: | --- |
| **2026-12-10 只读活体实测（独立项）** | **222** | 累计 238 次只读请求去重后所得（对应本报告第 3 节台账与 `evidence/live-api-verification-2026-12-10.json`） |
| **修订后全量端点表（`endpoints.csv`）** | **2,051** | `moma` **1,932** + `wandou` **110** + `smart_mo` **9**（经 31 条错位行修复及同键去重、补录 28 条后） |
| **Moma 有效后端 API（剔除前端路由/字面量）** | **1,761** | `product_scope=moma` 且 `record_kind != frontend_route_or_literal`（`verified_api` 214 + `confirmed_api` 913 + `base_concat_api` 634） |
| **豌豆独立应用历史静态端点** | **110** | `product_scope=wandou`（`confirmed_api` 105 + `base_concat_api` 3 + `frontend_route_or_literal` 2） |
| **小 MO 伴随浮窗（Smart-MO）** | **9** | `product_scope=smart_mo`（均为 `verified_api`，分布于 `smart-mo-api.ke.com` 与 `smart-mo.ke.com`） |
| **前端静态字面量 / SPA 路由前缀** | **173** | 全量 `record_kind=frontend_route_or_literal`（Moma 171 + 豌豆 2），无 HTTP 方法且非拼接 API，不计入有效后端 API |

按 `record_kind` 精确分层（全量 **2,051** 条）：
- **`verified_api`**（含活体或历史实测 HTTP 状态）：**223**（Moma 214 / 小 MO 9）
- **`confirmed_api`**（明确 HTTP 方法或已确认业务/SDK 接口）：**1,018**（Moma 913 / 豌豆 105）
- **`base_concat_api`**（无方法、静态-基址拼接）：**637**（Moma 634 / 豌豆 3）
- **`frontend_route_or_literal`**（无方法、静态-字面量或明显前端 SPA 路由/路径常量前缀）：**173**（Moma 171 / 豌豆 2）

### 4.2 本次修复的错误清单

1. **列错位恢复（31 行）**：修正 7 条 `资产广场 / Moma Plaza` 行及另外 24 条共 **31** 行 `path` 与 `methods` 互换错位的数据，并对同 `(domain, path, methods, base)` 重复记录（含 `/moma-data/teams/list` OpenIAM 基址一致性归并）完成合并去重；修订后全表 **0 条** `path` 不以 `/` 开头、**0 条** `methods` 以 `/` 开头。
2. **错误基址修正**：
   - 将全部 **32 条 `/kebase/*`**、**7 条 `/moma-plaza/*`**、`/gw/*`、`/kespace*` 以及原有 `/skill-hub/*`、`/storage/*` 统一为 `https://moma.ke.com（同源根路径，不加 /api）`。
   - 将全部 **41 条 `/supabase/*` 与 `/supabase-logs/{}`** 从轻应用 `https://app-moma.ke.com/falcon/supabase-volc/<APP_ID>` 修正为 `https://prd-assistant-backend.ke.com/api`，并在 `desc` 明确标注「主站后端 Supabase 管控面（非轻应用 PostgREST 数据面）」（依据 `report-component-navigation-BGuLycEh.js` 中 `class Na extends Be` 与 `datetime-format-GfTMbh-X.js`）。
3. **主站会话流与参数纠偏**：
   - 补齐 `/chats/{}/agi_agent`：`methods=POST`、`params=chat_id, user_input.text`、`desc=主站默认 Agent 对话主发送入口（SSE 流式，Athena 沙箱）`、`status=2026-12-01/12-10 活体实测 200（SSE）`。
   - 补全 4 条 `/v2/agent/*` 缺前缀路由为 `/gateway/agi-agent/v2/agent/{cancel, resume, chats/{}/messages, chats/{}/messages/window}`，补齐方法（POST/GET）并关联 `messages` 与 `messages/window` 的 `[GET] 可用(200) | HTTP 200 JSON（需 gzip 解压）` 实测状态。
   - 修正 `/falcon/house/zu/house_info` 参数 `house_code` → **`house_id`**（支持编号或二手/普租/省心租/商办详情页 URL，实测 12/12 全命中；`floor_total` 上游存在异常）。

### 4.3 新增补录接口清单（28 条）

- **Agent-Flash（3 条）**：`POST /gateway/agi-agent/v2/agent-flash/web/{chat_type}/async`、`POST .../enable`、`GET .../access`。
- **Agent 产物代理与水印下载（3 条）**：`GET /moma_agent/message-ext-files/{}/proxy`、`GET /moma_agent/message-ext-files/shared/proxy`、`GET /moma_agent/message-ext-files/watermarked/download`。
- **同源预览网关（1 条）**：`GET /gw/ob-preview/ob/api/share/display/{}`（`https://moma.ke.com（同源根路径，不加 /api）`）。
- **小 MO 伴随浮窗 / Smart-MO（9 条）**：`smart-mo-api.ke.com`（8 条：`/api/xiaomo/auth/login` 302、`/api/auth/callback` 200、`/api/auth/me` 401、`/api/browser-extensions/current` 200、`/api/xiaomo/bootstrap` 401、`/api/xiaomo/page-visits` 401、`/api/xiaomo/pet/bootstrap` 200、`/api/public-assets/{}` 200）与 `smart-mo.ke.com`（1 条：`/api/auth/callback` 200）。
- **Falcon 轻应用缺口（12 条）**：`POST /falcon/ai_endpoints/v1/images/generations`、`/falcon/aroute/{users/detail, users/batch, ehr/user/superior, orgs/batch}`（均实测匿名+签名 401）、`POST /falcon/expert_agent/chats/{chat_id}/expert_agent`、CAS OAuth `/falcon/supabase-volc/<APP_ID>/auth/v1/authorize` 与 `/falcon/volc-cas-callback/<APP_ID>`、数据面 `/falcon/supabase-volc/<APP_ID>/{storage/v1/{}, functions/v1/{}}`、以及 `ship-moma-sdk` 白名单前缀 `/falcon/magic_tool` 与 `/falcon/training`。

### 4.4 `lmfpd` 模型探测摘要（`evidence/moma-chat-model-lmfpd-2026-12-10.json`）

- 默认 `POST /chats/{id}/agi_agent` 两轮探测分别命中 **`deepseek-v3.2`**（DeepSeek 族 0.5909）与 **`deepseek-v4.1-flash-1017`**（DeepSeek 族 0.5502），运行时 `hist_metas` 仅暴露脱敏占位 `{"model_name": "a", "temperature": 0.0}`；
- `extra={"model_id": "auto-pro"}` 出现 1/3 样本 95s 超时（`decision=partial`）；
- `flash_mode=true` 直接调用 `/v2/agent-flash/web/agi_agent/async`（未前置调用 `/enable`）返回空响应（`decision=unscorable`）；
- 显式传入 `extra={"model_id": "openapi-ait.ke.com:MiniMax-M3"}` 时，指纹仍预测 **`deepseek-v4.1-flash-1017`**（DeepSeek 0.4162 / Claude 0.2863 / Qwen 0.2217，`MiniMax` 概率为 `0.0`），提示网关层存在模型重映射。

### 4.5 与预发 OpenAPI 参考基线对照（严格标注为预发参考，非生产实测）

> **声明**：以下对照基线取自内网预发环境（`*.ttb.test.ke.com`）历史归档 [docs/kecom-security-audit-2026-11-20/evidence/staging-map.json](../kecom-security-audit-2026-11-20/evidence/staging-map.json)，**仅作路由对照参考，严禁视为生产可用端点或生产实测覆盖率**。

- **预发 OpenAPI 总量**：`staging_openapi` 共计 **1,484** 个路径（**1,768** 个方法端点）；`staging-map.json` 本地保留的抽样集合共计 **537** 条唯一原始路径/分组前缀（511 个 `groups` 前缀 + 22 条非重叠 `sample_post_paths` + 4 条非重叠 `smart_mo_staging`；去重归一化 `/api` 与 `{}` 后为 **535** 条）。
- **差集与交集统计（对照修订后 `product_scope=moma` 目录：全量归一化 **1,923** 路径 / 有效后端归一化 **1,753** 路径）**：
  - **前缀或精确匹配口径**：537 条预发抽样路径中命中 **363** 条，仅预发抽样独有（未直接命中 Moma 目录）**174** 条（如 `/api/admin/city-report-access-whitelist`、`/api/ai-video/ark`、`/api/auth/verify_token`、`/api/callback/kafka` 等）。
  - **严格归一化精确交集口径**：与 Moma 全量路径交集 **281** 条（与 Moma 有效后端 API 交集 **250** 条），预发精确独有 **254** 条，Moma 目录独有 **1,642** 条。
