# 企业生态旁路安全检测：修正后当前报告

更新：2026-11-30。当前状态见 [CURRENT_STATUS.json](CURRENT_STATUS.json)。原2026-11-29报告已归档到 [archive/README-v1-20261129.md](archive/README-v1-20261129.md)，原始五份证据保持原样。

**本批完成检测工具修正、离线回归、有限线上补测及报告纠偏；企业安全审核仍为部分完成。** 不再把KE-34～KE-42整体称为九个全新、均已坐实的独立漏洞，不再宣布六个none站点或HIP业务权限已收口。

## 1. 执行与验收

用户指定ZCode执行。首轮任务 b3aa2ea7-08b1-4604-af49-926a8b50dfb4 在1800000ms后超时，留下工具代码、26项离线回归和部分证据，没有返回最终交付摘要。主助手保留其修改，补齐验收发现的请求/脱敏边界，完成后续只读补测和文档。ZCode超时未被当作执行成功。

| 项目 | 当前结果 |
| --- | --- |
| 离线回归 | **42/42通过**；环回HTTP、模拟响应与临时目录，无企业目标、真实凭据或.env参与合成测试 |
| 本机与验证版本 | HTTP层、门禁和回归脚本按UTF-8写回并比对SHA-256，修正控制台编码问题后完成Windows本机回归 |
| 原185/173集合 | 差集12个历史主机已逐项继承历史证据，并在本批服务器出口补采；不是12个业务权限通过 |
| 本批线上记录 | ZCode 1条 + 后续43条 = **44条逻辑用例、51次HTTP尝试**，含重复对照、重定向、证书诊断和失败 |
| DNS | 沿用历史分类，本批没有新增DoH查询 |
| 原始证据 | 保留，新增run目录；不把旧归档的丢失跳转链离线补造 |
| 范围 | GET及已确认的自信息查询POST；未发消息、注册、上传、业务写入、批量RPC、压测或共享会话注销 |

数字表示观测记录，不表示独立系统、完整业务权限或已修复漏洞数量。

## 2. 工具修正

- 新增公共采集层 scripts/security/bypass_http_lib.py，W1/W2/W5/W2b均接入。关闭默认自动跳转，先审查每个Location；拦截登出、范围外目标、循环、超跳、HTTPS降级及跨Origin携带请求体。最终响应按实际来源归属。
- 实际请求保留query，仅在证据中去除值；查询参数不同不被误判为重定向循环。跨Origin移除Authorization、Cookie及相关敏感头，同Origin保留正常凭据。
- 正确解包URLError.reason中的证书异常。默认严格校验；仅显式选择的无凭据诊断允许一次不可信TLS重试，单独计数。携凭据或请求体时禁止这种重试。
- 不依赖Content-Type识别JSON；保留明确业务码、形状及必要布尔值；取消任意响应前缀。成功业务信封与错误响应分开；错误分支不等于业务权限通过。
- 统一门禁改为精确校验和字段/文件值范围豁免，邻近字段不能借此逃逸；修邮箱域边界、大小写hex检测和失败原文输出。检查旧门禁产物，只排除当前输出自身并执行自检查。兼容已知body_sha256、bundle_sha256、value_sha16等元数据的精确值范围，不恢复整行豁免。
- 新证据唯一run_id，拒绝同路径覆盖。新增修正汇总与185/173对账脚本，历史视图和后续观测分层。

通过规则扫描仅表示当前规则集没有命中，不保证不存在任何敏感信息或业务漏洞。

## 3. 新增线上事实

| 对象 | 结果 | 可以支持的结论 |
| --- | --- | --- |
| 公网Moma本人接口 | 匿名HTTP200、errno401 | 该样本要求认证；不是HTTP200即成功 |
| smart-mo身份接口 | 匿名HTTP401 | 当前身份接口拒绝匿名 |
| 豌豆本人接口 | 员工态code0/success=true；UCID参照匹配；匿名进入登录页 | 当前账号自信息读取与负对照成立 |
| 托管统计 | 匿名为风控挑战；员工态code100000、结构化JSON | 当前会话该项读取成立；不证明跨店隔离，也不把风控挑战等同登录鉴权 |
| 小贝 /web/loginUser/info | 匿名POST302；仅注入刷新Cookie时仍302；正常CAS后POST200、code1/status1 | 已补合法只读POST的登录态正对照；该响应的UCID字段映射未独立闭环 |
| chat-excel、speechhub服务器入口 | 分别为风控挑战、HTML页面 | 补入口观察；真实业务API仍待确认 |
| mobile、vprivacy | 公开下载页/应用壳 | 不算内部业务数据读取 |
| 托管9个匿名GET | 风控挑战页 | 该输入分支未取得业务数据，不宣称9个接口全部验权通过 |
| 历史12项 | 7个有HTTP响应，5个DNS/传输/证书失败 | 已补本轮观测；不能据失败判永久下线，不能据页面判业务有权 |
| hestia根路径 | HTTP200、code20101、空列表 | 业务语义未确认，不报告匿名小区数据泄漏 |

服务器出口仅表示实际执行位置，不据此证明全部企业网络策略或资产所有权。

### 3.1 六个 sso_type=none 站点真实 API 覆盖增量（2026-11-30 追加）

专项报告：[six-none-api-coverage-2026-11-30.md](six-none-api-coverage-2026-11-30.md)（同名 .json 为结构化矩阵）。新 run `run-20261130T102341Z-9f7b28`，硬预算 12 case/24 HTTP，实际 **6 条逻辑用例、6 次 HTTP**，独立记账，不并入上文历史计数。

| 对象 | 结果 | 可以支持的结论 |
| --- | --- | --- |
| 五站（aiglasses、chat-excel、speechhub、mobile.lianjia、vprivacy） | 复用历史证据与在线台账：仅有页面壳/playground/传输失败，员工浏览器捕获 JSON=0（speechhub 未做浏览器补测） | 真实业务 API **未定位**；页面不算 API；不推断系统无 API 或接口安全 |
| trusteeship 托管系统 | 员工浏览器已捕获 10 个真实调用（9 GET+1 POST，均 code=100000）；本轮新增 getWorkstationMenu、getNoticeConfig 三态对照 | 匿名与合成无效凭据均为同一风控挑战 HTML 分支；员工态两接口 JSON code=100000；getNoticeConfig 信封内 data.error 业务语义未确认 |
| 权限预期 | 六站均无负责人/策略证据 | 一律标“未确认”，不自行推定；不把本轮记录混作全部系统通过 |

## 4. KE-34～KE-42当前口径

| 编号 | 当前可保留事实与边界 |
| --- | --- |
| KE-34 | 两个合成Origin反射与凭据头观察保留。Moma继承第六轮“同站兄弟域控制前提”的真实浏览器证据，与KE-18去重。新宿主未完成同等级浏览器影响验证；不写任意外站必能窃取数据 |
| KE-35 | 已知App400/随机App403/随机命名空间404等样本差分成立；不证明可有效遍历UUID、业务取数或违反authorize接口预期的签名绕过 |
| KE-36 | 扩展发布元数据匿名可读成立；是否应公开由资产/数据所有者确认 |
| KE-37 | 历史生产页面请求测试域的观察保留。本批严格TLS失败；显式无凭据诊断取得302，Location为http://test-login.ke.com/login，采集器阻止下一跳。诊断未认证对端身份，仍需配置/日志确认；未采证书SAN，不声称已证明*.ke.com证书或第三测试资产 |
| KE-38 | 历史DoH public69/rfc1918 101/NXDOMAIN3为采样分类；不推导完整拓扑或所有出口可达性 |
| KE-39 | 原22条E级响应拆为12登录页、10其他HTML，旧终态归属受采集器影响；当前是策略差异待核验，不预定中危或宣称HIP绕过 |
| KE-40 | 名称/响应头属性观察保留；同值、host-only、浏览器接受、删除/活跃会话及影响均需分别核实 |
| KE-41 | 旧68条响应头计数可复算，但终态归属不可靠，不推广为68个应用均缺头或存在已利用漏洞 |
| KE-42 | 三个公共NXDOMAIN记录保留；需查内部视图/下线政策；不据此认定子域可被抢注或接管 |

历史失败105条的正确组成是101个rfc1918、1个public、3个NXDOMAIN。原248条为246 GET+2 OPTIONS逻辑探针，实际自动跳转总数无法从旧归档还原。W2b现已纳入修正汇总。

## 5. 条件与剩余缺口

现有CRM员工凭据能够用于获授权只读查询。本批已在内存中使用并完成豌豆、托管及小贝对照；没有输出或落盘凭据。ZCode早期证据中“共享会话不得复用”“服务器窗口不可用”的笼统阻塞说明已被本批实际结果取代，保留早期文件供追溯。

仍未完成：跨账号/跨门店/跨租户、多角色对象和字段权限；独立会话退出/刷新/撤权；新宿主浏览器CORS与CSRF；六站真实业务API仅托管1站定位到10个调用并新增2组三态对照，其余5站API未定位（见3.1）；IM/WebSocket及原生宿主；Home SaaS/贝好家私有后台；上传、密文、业务状态机、Agent沙箱、频控、后端审计及生产漏洞修复回归。独立可注销会话只作为吊销专项条件，不作为所有只读查询的前置条件。

总checklist保留并记录本批子项完成、父项部分完成和具体待补条件；未宣称40项安全检查均完成。

## 6. 主要证据

- evidence/run-20261130T100720Z-31a6e9/offline_regression.json：最终42项回归。
- evidence/run-20261130T094048Z-cb49d0/reconciliation_185_vs_173.json：集合对账。
- evidence/run-root-server-20261130/intranet.json：14条服务器匿名样本。
- evidence/run-root-acceptance-20261130/workstation.json：两个已知公网控制点。
- evidence/run-root-acceptance-20261130/server-acceptance.json：历史12项、两个none入口、诊断和员工配对，共19条。
- evidence/run-root-acceptance-20261130/owner-post.json及owner-post-cas.json：主体匹配与合法只读POST、正常CAS对照。
- evidence/run-root-acceptance-20261130/：最终扫描与后续修正汇总；CURRENT_STATUS.json提供当前索引。
- evidence/run-20261130T102341Z-9f7b28/six_none_three_state.json：六 none 站专项，托管两接口匿名/合成无效/员工三态（6 case/6 HTTP，硬预算12/24）。
- 原2026-11-29证据及09独立复核保持原样，不用本批结果反向改写历史。

## 7. 验证命令

使用现有Python环境：

    python -B scripts/security/bypass_offline_regression_2026-11-30.py
    python -B scripts/security/redaction_gate.py
    git diff --check -- scripts/security docs/ke-bypass-security-testing-2026-11-29

定向线上探针只在已确认目标/请求语义和对应授权范围执行；正常CAS与业务查询分别记账，不发送登出或业务修改请求。新角色、写样本或宿主到位后再推进相应剩余任务。

## 8. 六站专项的主助手验收

ZCode 本轮任务 7a188c7a-100c-4789-bc6b-cb95fb664d14 已正常完成。新增线上观测保持 6 条逻辑用例、6 次 HTTP，不重写原始证据。菜单接口有员工态结构化结果；通知配置虽 code=100000，但 data.error 语义未确认。合成无效凭据仅取得风控挑战，未独立证明后端认证拒绝。9 个 GET 中有 2 个完成本轮三态观测，另 6 个缺本轮直连员工态对照，getStatisticsData 缺合成无效凭据对照，故仍有 7 个 GET 未具备完整直连三态；另 1 个 POST 尚待语义核实。

采集版探针的预算为事后计数，本次实际 6/6 未超限。验收版现按每次 transport.open 前预留预算，超限时保留部分证据和实际尝试计数。Windows 本机 3 个离线边界回归通过，未增加线上请求；证据：[budget-regression.json](evidence/run-root-six-none-acceptance-20261130/budget-regression.json)。42 项共享工具回归沿用上轮结果，共享工具本轮未改动。逐 API 三态与证据选择器见专项 JSON 矩阵。最终脱敏检查结果见 evidence/run-root-six-none-acceptance-20261130/final-redaction.json。
