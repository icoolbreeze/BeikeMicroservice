# 六个 sso_type=none 站点真实 API 覆盖（SEC-06/07/40 子项）

日期：2026-11-30。执行方：ZCode；主助手补充验收修正。结构化数据见 [six-none-api-coverage-2026-11-30.json](six-none-api-coverage-2026-11-30.json)。

**观测与政策预期分离**：本文只记录实测的 HTTP 状态、分类、业务码和白名单响应形状。六个站点均无系统负责人或授权策略证据，所有“权限预期”一律标 **未确认**，不据页面行为、Cookie 同名或网关响应自行推定。HTML 200 的页面壳、下载页、playground 一律记为页面观察，不计入真实业务 API 覆盖。

## 1. 范围与硬预算

| 项 | 值 |
| --- | --- |
| 对象 | aiglasses.ke.com、chat-excel.ke.com、speechhub.ke.com、mobile.lianjia.com、vprivacy.ke.com、trusteeship.link.lianjia.com |
| 本轮线上上限 | 12 条逻辑 case / 24 次实际 HTTP（含跳转与重试） |
| 本轮实际使用 | **6 条逻辑 case / 6 次 HTTP**，采集时为事后计数且实际未超限；验收版已增加发送前硬限制，超限时保留部分证据 |
| 新 DoH 查询 | 0 |
| 视点 | beike-server（trusteeship 为 rfc1918 CNAME，本机视点历史上 SSL EOF） |
| TLS | 严格校验；无不可信 TLS 重试；无携凭据降级 |
| 方法限制 | 仅无参数、只读语义明确、不启动任务的既有 GET；无 POST/写/批量 RPC/猜 ID |

三态定义：**匿名**（无 Cookie/Authorization）；**合成无效凭据**（固定无害值 `zcode-synthetic-invalid-20261130-0001`，不对应任何真实人员）；**有效员工**（当前授权 CRM 账号材料，仅在服务器内存读取，证据中无凭据值）。

## 2. 总览矩阵

| 主机 | 名称 | 真实 API 是否定位 | 已定位 API 数 | 匿名 | 合成无效 | 有效员工 | 权限预期 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| aiglasses.ke.com | 智眸AI眼镜 | 否 | 0 | 页面壳 200 HTML | 未测（无 API 路径） | 浏览器捕获 JSON=0 | 未确认 |
| chat-excel.ke.com | CHAT-EXCEL | 否 | 0 | 本机 SSL EOF；服务器页面 200 HTML | 未测（无 API 路径） | 浏览器捕获 JSON=0 | 未确认 |
| speechhub.ke.com | 贝壳语音 | 否 | 0 | 本机 SSL EOF；服务器 playground 200 HTML | 未测（无 API 路径） | 台账未做浏览器补测 | 未确认 |
| mobile.lianjia.com | LINK-APP | 否 | 0 | 移动壳 200 HTML（107640B） | 未测（无 API 路径） | 浏览器捕获 JSON=0 | 未确认 |
| vprivacy.ke.com | 数据合规 | 否 | 0 | 本机超时；服务器服务大厅壳 200 HTML | 未测（无 API 路径） | 员工浏览器超时，JSON=0 | 未确认 |
| trusteeship.link.lianjia.com | 托管业务系统 | **是** | 10（9 GET+1 POST，员工浏览器捕获） | 9 个 GET 均风控挑战 HTML | 本轮 2 个 GET 同挑战分支 | 3 个 GET 直连 HTTP 取得 JSON code=100000 | 未确认 |

计数含义：10 个 API 是员工浏览器捕获到的调用数，不是 10 个已完成权限验收的接口；五站“未定位”表示现有证据中没有真实后端 API，不表示系统没有 API。

## 3. 本轮新增三态对照（run-20261130T102341Z-9f7b28）

从托管 9 个历史匿名 GET 中选取两个尚缺有效员工 HTTP 正对照、无参数、纯只读的接口：`/api/header/getWorkstationMenu`（工位导航菜单）与 `/api/home/getNoticeConfig`（通知配置）。`getStatisticsData` 已有员工正对照，不重复。

| 接口 | 匿名 | 合成无效凭据 | 有效员工 |
| --- | --- | --- | --- |
| GET /api/header/getWorkstationMenu | 200 text/html，risk_control_challenge，无业务码 | 200 text/html，同一 risk_control_challenge 分支；未取得业务 JSON；未独立验证后端如何处理无效凭据 | 200 application/json，code=100000；data 为列表，list_len=6，项形状 childrenMenus(list)/code(str)/icon(str)/id(int)/name(str)/url(str) |
| GET /api/home/getNoticeConfig | 200 text/html，risk_control_challenge，无业务码 | 200 text/html，同一 risk_control_challenge 分支；未取得业务 JSON；未独立验证后端如何处理无效凭据 | 200 application/json，code=100000；data 为对象且仅含 error(str) 键——信封 code=100000，但内部业务语义**未确认**，不宣称业务数据读取成功 |

证据：[evidence/run-20261130T102341Z-9f7b28/six_none_three_state.json](evidence/run-20261130T102341Z-9f7b28/six_none_three_state.json)；探针：`scripts/security/bypass_six_none_probe_2026_11_30.py`（复用 bypass_http_lib.py，硬预算 12/24，实际 6/6）。

可支持的结论边界：两个接口在当前服务器视点下，匿名与合成无效凭据走同一风控挑战分支、均未取得业务 JSON；当前员工会话取得 code=100000 信封。这不证明跨门店/跨租户隔离，不把风控挑战等同登录鉴权，也不把信封 code 等同内部业务成功（getNoticeConfig 的 data.error 形状即反例）。

## 4. 逐站详情与下一步

### 4.1 aiglasses.ke.com（智眸AI眼镜，B）

- 实测：匿名 GET / → 200 text/html 3238B 页面壳（E2）；员工浏览器到达入口但捕获 JSON 响应 0 个（X1/X2）；匿名检查两轮（X3）。
- 真实 API：**未定位**。缺口：后端调用路径、负责人/策略证据；需客户端运行时抓包或前端构建产物。
- 下一步：由负责人提供 API 清单，或在实际宿主运行时捕获业务调用后再建三态矩阵。

### 4.2 chat-excel.ke.com（CHAT-EXCEL，B）

- 实测：本机视点 SSLEOFError（E2，rfc1918 CNAME i.matrix-higw.ke.com）；服务器视点 GET / → 200 text/html 823B 落地页（E5）；员工浏览器捕获 JSON=0（X1/X2）。
- 真实 API：**未定位**。缺口：内外网路径差异原因、业务 API、负责人/策略。
- 下一步：内部视点前端抓包或负责人接口文档；落地页不计 API。

### 4.3 speechhub.ke.com（贝壳语音，B）

- 实测：本机 /playground、/docs 均 SSLEOFError（E2）；服务器 GET /playground → 200 text/html 37621B playground 页（E5）；台账中员工浏览器未补测（X1）。
- 真实 API：**未定位**。playground/docs 是页面。缺口：语音业务真实端点、员工态捕获、负责人/策略。
- 下一步：网关白名单/白盒证据定位真实端点，并安排员工视点捕获。

### 4.4 mobile.lianjia.com（LINK-APP，B）

- 实测：匿名 GET /（去 fragment）→ 200 text/html 107640B 移动壳（E2/E4）；员工浏览器捕获 JSON=0（X1/X2）。
- 真实 API：**未定位**。业务调用在原生 App/H5 运行时之后。缺口：移动 API 注册表、宿主运行时、负责人/策略。
- 下一步：受控设备抓包或移动 API 清单到位后补矩阵；页面壳不作为业务证据。

### 4.5 vprivacy.ke.com（数据合规，C）

- 实测：本机 SSLEOFError/超时（E2）；服务器 GET / → 200 text/html 19506B 服务大厅壳（E4）；员工浏览器 TimeoutError、JSON=0（X1/X2）。rfc1918 CNAME i.sec-gateway.ke.com。
- 真实 API：**未定位**。缺口：稳定内部路径、合规业务 API、负责人/策略。
- 下一步：稳定内部链路下重试员工捕获，并向负责人索取合规系统 API 清单。

### 4.6 trusteeship.link.lianjia.com（托管业务系统，A）

- 已定位真实 API（员工浏览器捕获，均 code=100000，X2）：GET getNoticeConfig、getRoleSwitchOptions、getWorkstationMenu、checkPermBatchByRole、getOrg（data 空）、getTodoData、hasDataCenterPermission、queryAppealPermissionPoint、getStatisticsData；POST /api/header/headerData（POST 不在本轮只读范围）。
- 历史匿名：9 个无参数 GET 在服务器匿名视点全部 200 text/html 风控挑战（~3.4KB，marker=risk_marker，authz_signal=none）（E3/E4）；getStatisticsData 已有匿名挑战 vs 员工 JSON 100000 对照（E5），focused_pairs 留痕（X4）。
- 本轮新增：getWorkstationMenu、getNoticeConfig 完整三态（见第 3 节，E6）。
- 缺口：另 6 个 GET 缺本轮直连员工态对照；getStatisticsData 仍缺合成无效凭据对照；共 7 个 GET 未具备完整直连三态，另有 1 个 POST 本轮未复核；跨账号/跨门店/跨租户（B01，单账号阻塞）；getNoticeConfig 信封内 data.error 的业务语义；模块/字段级负责人策略。
- 下一步：后续预算窗口对剩余只读 GET 分批补三态；向托管负责人索取角色-门店授权矩阵；POST 须先核实语义：确认只读即可复用当前会话，写操作需合适样本与清理能力；独立可注销会话仅是退出/吊销专项的条件。

## 5. 证据索引

| 编号 | 路径 |
| --- | --- |
| E1 | evidence/w1_exposure_sweep_2026-11-29.json |
| E2 | evidence/w2_w3_w4_backend_anon_2026-11-29.json |
| E3 | evidence/w5_w6_intranet_anon_2026-11-29.json |
| E4 | evidence/run-root-server-20261130/intranet.json（匿名，未访问凭据存储） |
| E5 | evidence/run-root-acceptance-20261130/server-acceptance.json |
| E6 | evidence/run-20261130T102341Z-9f7b28/six_none_three_state.json（本轮，不可覆盖） |
| X1–X4 | 仓库外本机外部台账 ke-arch-20261127/online-coverage-2026-11-29/（overlay、authenticated_browser_v2、anonymous_checks、focused_pairs；证据中不记录用户目录绝对路径） |

每条引用在落盘前已核验存在。历史证据未改写、未覆盖。

## 6. 禁止事项执行情况

未登出/吊销共享 CRM 归档会话；未发消息、上传、注册、创建、业务写入、批量 RPC 或密码操作；未枚举或猜测对象 ID；未压测；未使用桌面浏览器或其他执行器；严格 TLS，无携凭据降级；证据仅含白名单形状/业务码/数量/布尔值，无凭据、业务正文、工号、PII 或环境文件。网络失败按既有分类保存，未无限重试。

## 7. 主助手验收补充

本轮是 2 个员工态 JSON 观察，其中菜单读取有结构化结果，通知配置的 data.error 仍待解释；不能合计为 2 个正常业务读取成功。合成无效凭据只观测到风控挑战，未到达后端认证判定的证据不足。JSON 矩阵已逐 API 列出三态及证据选择器。

采集版探针在请求返回后统计预算，本次实际 6/6 未超限。验收版改为每次 transport.open 前预留预算，阻止跨上限请求；凭据分支的预算异常不再吞掉，并在中止时保存部分证据及实际尝试计数。三个离线边界回归通过，未新增线上请求；证据见 evidence/run-root-six-none-acceptance-20261130/budget-regression.json。原始线上证据不改写。
