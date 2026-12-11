# 目标企业应用入口与浏览器依赖图谱（员工账号视角，2026-11-27 / 2026-11-28 修订版）

> **当前口径提示（2026-11-30）**：以下架构表保留原始历史快照。原76个直连未测队列及18个HIP未测项已在后续完成尝试；本批还补采历史12项。当前业务权限和阻塞以旁路报告及CURRENT_STATUS为准。

> **范围声明**：本目录归档的是**员工账号视角下的目标企业应用入口观测、浏览器依赖图谱与独立复核修正**，**并非 `BeikeMicroservice` 项目本身的服务架构**，当前成果亦尚不能称为全企业完整生态或全企业资产总量（未覆盖业务域边界见 [04-independent-review-2026-11-28.md](./04-independent-review-2026-11-28.md) 第 3 节）。
>
> **只读与脱敏门禁边界（R12）**：全部档案经内存级 PII 清洗与离线脱敏门禁校验（见 [final_redaction_check.json](./final_redaction_check.json)：`passed: true, findings: []`）。`scripts/redaction_check.py` 已补齐 `#/auth` 等认证路由片段参数检测规则，并改为**仅对合法文件 SHA-256 校验和的精确匹配范围（span）豁免**（同一行中其他 64 位十六进制串仍会精确拦截），但门禁 `passed` **仅代表通过既有规则集**；同时，全局 `route.abort()` 拦截登出路径**不能证明严格只读**（本轮即记录到 `moma`/`app-moma` 页面加载触发 `POST prd-assistant-backend.ke.com/api/user/clear-cookies` 返回 200）。

---

## 1. 核心实证与复核校准结论速览

| 维度 | 复核校准口径（数据源：[final_ecosystem_dataset.json](./final_ecosystem_dataset.json) & [ecosystem-review-evidence-2026-11-28.json](./ecosystem-review-evidence-2026-11-28.json)） |
| --- | --- |
| **本轮门户抽样候选闭环** | **173** 个内部 Web 候选（**156** 个浏览器深扫主机 + **17** 个 P1/P2 HTTP 快筛淘汰主机），另登记 12 个未重测历史 `not_counted`、5 个显式别名（保留路径能力差异）、**30 条目**后端/支撑台账（含通配模式 `*.ttb.test.ke.com` 与外部 `restapi.amap.com`，不应统视为内部隐性后端主机；另单列 **4 个重定向拓扑设施宿主** `app-prd.ke.com`、`hip.ke.com`、`hip.lianjia.com`、`secondx.data.lianjia.com`）与 **35 个第 5 类外部导航/关联记录**（未分层证明 SSO 集成或资产归属） |
| **156 站七级分类分布（A–G）** | **A 级 38**（主体线索匹配，不代替对象权限核验）+ **B 级 53**（入页，其中 3 站未捕获后端 API、14 站仅捕获 `login.ke.com`，含 `ketest-pro` 滞留 `#/auth` 与 `resume-agc` 仅见身份/灰度接口）+ **C 级 15**（混合无权/401/超时/二次 SSO/裸根空壳；`app-moma` 仅限裸根 404）+ **D 级 19**（业务 RBAC 403）+ **E 级 23**（HIP 拦截：双网均拒 4 + 公网失败/内网 HIP 1 + 仅内网测 18）+ **F 级 3**（独立登录/回落）+ **G 级 5**（不可达/404） |
| **原判 A+B 入口与候选入口组** | 原规则列为 A/B 的入口共 **91 个（占比 58.3%）**，按两组重定向合并后为 **89 个候选业务入口组**（尚未按系统所有者或产品标识核验独立系统实体，不自动等同完整业务读写权限） |
| **双网观测边界（R01）** | **公网直连观测 A/B 入口 11 站**（另有 `app-moma.ke.com` 裸根路径 C 级 404，不代表既有轻应用不可用或历史问题已修复）+ **内网观测 A/B 入口 80 站**（**其中 76 站公网未测**，仅 `chat-excel`、`jixiao`、`ketest-pro`、`speechhub` **4 站**记录了本次测试环境下公网失败、内网进入 B 类页面的可达性差异） |
| **原 28 清单对本轮样本覆盖率（R08）** | 原 28 表纠偏 4 项（2 站业务无权降 D 级、1 站认证空壳降 C 级、1 站重定向合流归并）后余 **24 个候选业务入口组**（25 个入口主机），**对本轮七大员工门户抽样入口组的覆盖率为 `27.0%`（24 / 89）**；本轮样本净新增 **65 个候选业务入口组**（尚未覆盖整装/家装 SaaS、贝好家、消费者网站/App/小程序、如视 VR 等企业业务域，详见复核报告第 3 节） |
| **认证、会话与快筛校准（R02/R04–R09）** | `cas_redirect` 检测器分类 **118/156**（A/B 中 **84/91**，含基于 Cookie 名称的启发式推断分支）；6 个 `sso_type=none` 不代表免登录或无需认证；16 组 Cookie 属**名称共现簇/平台关联线索**（未录 Domain/Path/指纹，仅保留 `KE-04` 独立实证的特定令牌互认）；`moma` 的 `Expires=2083` 为浏览器持久化属性（CAS 注销后主站重放仍有效，Supabase JWT 联动与 Moma 自有 logout 吊销仍阻塞待测）；三组 HIP/内网对照登记为**相关业务候选入口的策略差异**；P1/P2 复核队列 **`31/72（43.1%）`** 终态为 D–G，其中快筛判可访问 47 站中 D–G 硬拒绝为 **`19/47（40.4%）`**、含 C 类非 A/B 为 **`26/47（55.3%）`**（25 个 SPA 待确认项不计入已判通过）；捕获 2 处生产入口运行时请求测试域信号 |

---

## 2. 后续 Agent 推荐阅读顺序

1. **[04-independent-review-2026-11-28.md](./04-independent-review-2026-11-28.md)**（**独立复核报告与口径边界准绳**）：明确 R01–R12 证据边界、未覆盖业务域（第 3 节）及稳健摘要（第 5 节）。
2. **[05-correction-verification-2026-11-28.md](./05-correction-verification-2026-11-28.md)**（**修正后二次复核报告**）：验证主报告修正状态并登记 4 项剩余技术/入口问题（本版已完成闭环修补）。
3. **[03-enterprise-system-architecture.md](./03-enterprise-system-architecture.md)**（**入口与依赖图谱主报告**）：已按 R01–R12 及二次复核纠偏后的 4 张 Mermaid 图（含 `app-moma` 同源 Falcon 网关节点独立表达，区分实测请求/跳转、历史独立实证、关联线索/推断三类证据边）与 6 条架构观察。
4. **[01-omissions-and-inventory.md](./01-omissions-and-inventory.md)**（**28 入口纠偏与分层资产台账**）：原 28 入口纠偏明细、173 站闭环对账、公网/内网观测台账、30 条目后端台账与单列 4 个重定向设施宿主、D–G 及外链边界。
5. **[02-bypass-capability-catalog.md](./02-bypass-capability-catalog.md)**（**7 大业务域浏览器观测能力目录**）：91 个原判 A/B 入口与 15 个 C 级站点逐站记录（明确无 API / 仅登录网关 / `#/auth` / 仅身份灰度接口等能力边界）。
6. **[final_ecosystem_dataset.json](./final_ecosystem_dataset.json)** 与 **[ecosystem-review-evidence-2026-11-28.json](./ecosystem-review-evidence-2026-11-28.json)**（**机器可读事实源与独立复算证据**）：`final_ecosystem_dataset.json` 已升级为 `schema_version: phase3_v1.1_calibrated`；**二次统计、筛选或建模请优先读取顶层 `calibrated_review_view` 与逐站新增校准字段**（`direct_tested`、`intranet_tested`、`network_observation_status`、`screen_accessible_hard_rejected`、`screen_accessible_non_ab`、`screen_needs_browser_queue_non_ab`），旧汇总与 `network_exposure`、`is_screen_hard_false_pass` 等字段仅保留作 legacy 历史兼容追溯（详见 `calibration_meta` 与 `calibrated_review_view.legacy_field_notices`）。

---

## 3. 目录文件索引

| 类别 | 文件 | 说明 |
| --- | --- | --- |
| **独立复核与证据** | [04-independent-review-2026-11-28.md](./04-independent-review-2026-11-28.md) | 2026-11-28 独立复核报告（R01–R12 修订准绳与第 3/5 节边界定义；保留原件不动） |
| | [05-correction-verification-2026-11-28.md](./05-correction-verification-2026-11-28.md) | 2026-11-28 修正后二次复核报告（保留原件不动） |
| | [ecosystem-review-evidence-2026-11-28.json](./ecosystem-review-evidence-2026-11-28.json) | 独立复核机器可读复算证据快照（保留原件不动） |
| **主报告（已校准）** | [03-enterprise-system-architecture.md](./03-enterprise-system-architecture.md) | 员工账号视角应用入口与浏览器依赖图谱报告（含纠偏后 4 张 Mermaid 图及 Falcon 网关分离节点） |
| | [01-omissions-and-inventory.md](./01-omissions-and-inventory.md) | 28 入口纠偏项、覆盖率限定口径与分层资产台账 |
| | [02-bypass-capability-catalog.md](./02-bypass-capability-catalog.md) | 7 大业务域 91 原判 A/B + 15 C 级站能力边界目录 |
| **核心脱敏数据** | [final_ecosystem_dataset.json](./final_ecosystem_dataset.json) | 聚合去重与复核校准后的全量数据集（`phase3_v1.1_calibrated`：优先读取 `calibrated_review_view` 与逐站校准字段；旧字段保留 legacy；0 处未脱敏 `#/auth` 参数） |
| | `site_profiles_2a.jsonl` | 公网直连 22 站浏览器观测逐站档案 |
| | `site_profiles_2b.jsonl` | 内网隧道 72 站（2B-1 33 站 + P0 39 站）逐站档案（已完成 `#/auth` 片段参数脱敏） |
| | `site_profiles_2b_p1p2.jsonl` | 内网隧道 72 站（P1 41 站 + P2 31 站）逐站档案 |
| | `phase1_discovery.json` / `phase2b_p1p2_screen.json` | 7 大枢纽链接提取 / P1&P2 89 站轻量 HTTP 快筛明细 |
| | `phase2*_targets.json` / `phase2a_handoff_to_2b.json` | 各批次输入目标清单与公网转内网交接清单 |
| | [final_redaction_check.json](./final_redaction_check.json) | 全目录离线脱敏门禁证明（`passed: true, findings: []`） |
| **阶段报告与契约** | [phase1_diff.md](./phase1_diff.md)、[phase2a_summary.md](./phase2a_summary.md)、[phase2b_p1p2_screen.md](./phase2b_p1p2_screen.md)、[phase2b1_p0_summary.md](./phase2b1_p0_summary.md)、[phase2b_p1p2_summary.md](./phase2b_p1p2_summary.md) | 各阶段历史过程汇报（完整保留供审计追溯） |
| | `TASK_SPEC.md`、`PHASE2_SPEC.md`、`PHASE2B_SPEC.md`、`PHASE2B_NEXT_SPEC.md`、`PHASE2B_P1P2_SPEC.md`、`PHASE3_SPEC.md` | 各阶段执行契约与红线规范 |
| **可复用工具脚本** | `scripts/phase1_hub_discovery.py`、`scripts/phase2_site_profiler.py`、`scripts/phase2b_http_screener.py` | 枢纽发现、支持 `--use-tunnel --resume` 的浏览器测绘器（已补 `#/auth` 片段参数清洗）、HTTP 快筛器 |
| | `scripts/build_phase3_dataset.py`、`scripts/review_phase2b_p1p2_pii.py`、`scripts/redaction_check.py` | 离线数据合并（输出 `calibrated_review_view` 与逐站校准字段；支持工作区/归档双路径自动解析）、内存级 PII 清洗、离线脱敏门禁扫描（已补 `#/auth` 检测并改为 span 级精确豁免文件 SHA-256 校验和） |

---

## 4. 后续 Agent 增量分析与复跑规范

### 4.1 强制安全与脱敏红线
1. **只读控制边界（R12）**：所有浏览器脚本须保留全局 `route.abort()` 拦截 `/(logout|signout|logoff)`，严禁吊销 `beike-server` 线上 `crm-connector` 归档会话；同时须知仅拦截登出路径不证明严格只读（如 `POST /api/user/clear-cookies`），后续需按接口语义（区分 GraphQL query/mutation 及初始化/埋点与业务写入）界定只读允许范围。
2. **凭证仅驻内存**：通过 SSH 别名 `beike-server`（见 [服务器连接说明](../deployment-servers.md)）仅在内存中读取会话材料，绝不落盘、绝不输出到日志。
3. **落盘前双门禁**：任何新增实测 `.jsonl` / `.json` / `.md` 落盘后，必须依次执行：
   - 内存级 PII 清洗复查：`python -B scripts/review_phase2b_p1p2_pii.py --jsonl <目标.jsonl>`
   - 离线脱敏自检：`python -B scripts/redaction_check.py --output final_redaction_check.json`（确认 `passed == true` 且 `findings == []`；门禁规则已覆盖 `#/auth` 等路由片段参数并改为按 span 精确豁免合法文件 sha256 校验和值，但 `passed` 仅代表通过既有规则集）
4. **纯离线重算总库**：增补站点档案后，在本目录直接运行 `python -B scripts/build_phase3_dataset.py` 即可 0 网络请求重算 `final_ecosystem_dataset.json`（脚本兼容工作区与归档双路径自动查找，输出 `calibrated_review_view` 与逐站校准字段，依赖 `../crm-sso-entry-review-2026-11-26/summary.json` 与 `../kecom-security-audit-2026-11-20/kecom-security-audit-report-2026-11-20.md`）。
5. **运行环境说明**：本目录不随仓库提交 `.venv/`；如需跑 Playwright 浏览器测绘，可使用本机已安装 Playwright/httpx 的隔离虚拟环境运行 `scripts/phase2_site_profiler.py`。

### 4.2 建议后续核验与补证方向（对照复核报告第 3–4 节）

> **2026-11-30当前进展**：参见[修正后当前旁路报告](../ke-bypass-security-testing-2026-11-29/README.md)与[当前机器状态](../ke-bypass-security-testing-2026-11-29/CURRENT_STATUS.json)。42项工具回归通过，原173扫描之外的12个历史项已有本批观测，现有员工只读与小贝POST对照可用。六个none站尚未完成全部真实业务API核验，HIP业务权限/策略原因仍未收口；旧“承接完成、无一可匿名取数”的整体表述作废。

1. **无凭证匿名核验与能力拆分（R02 & R03）**：针对 6 个 `sso_type=none` 入口使用无预置凭证上下文逐一核验真实业务 API（记录 `anonymous_access_verified`）；对 `ketest-pro`（`#/auth`）、`resume-agc`（仅身份/灰度接口）、3 站无 API 与 14 站仅登录网关的 B 级入口补证业务读取/写入边界。
2. **公网未测与待回收项核验（R01 & R09）**：优先核验 76 个公网未测 A/B 入口中的高价值样本、17 个仅 HTTP 快筛退出项、15 个 C 类站点以及 `app-moma` 等具体轻应用 `/app/{uuid}` 路由与后端池边界。
3. **会话吊销与策略差异配置核验（R04 & R06）**：补测 Supabase JWT 与 CAS 注销联动及 Moma 自有 logout 吊销；对 3 组“相关业务候选入口的策略差异”及 18 个公网未测 HIP 站点核实配置与网关日志证据。
4. **企业完整业务域与资产归属补全（R08 & R10）**：补充整装/家装 SaaS、贝好家、消费者网站/App/小程序、如视 VR 与房源主数据、WebSocket/IM 能力，建立统一资产表区分精确宿主、通配范围、所有权及第 5 类外链实际集成状态。
5. **生产外呼测试域专项核查**：跟进 `heimingdan.lianjia.com`（`rule-chat.ttb.test.ke.com`）与 `hrlearn.ke.com`（`test-login.ke.com`）2 处生产页面运行时请求测试域的成因与暴露边界。

---

## 5. 关联仓库资料
- 历史 28 入口初筛复核：[crm-sso-entry-review-2026-11-26/README.md](../crm-sso-entry-review-2026-11-26/README.md)
- CRM 周边应用凭证复用入口：[ke-app-credential-reuse.md](../ke-app-credential-reuse.md)
- 安全审查最终合并报告：[kecom-security-audit-2026-11-20/kecom-security-audit-report-2026-11-20.md](../kecom-security-audit-2026-11-20/kecom-security-audit-report-2026-11-20.md)
