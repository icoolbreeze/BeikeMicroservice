# 员工账号视角的应用入口与浏览器依赖图谱（企业生态架构修订报告）

> **重要范围声明**：本文梳理的是**员工账号视角下的目标企业应用入口与浏览器依赖图谱**，**并非 `BeikeMicroservice` 项目本身的软件工程架构**，当前成果亦尚不能称为全企业完整生态架构或全企业资产总量。
>
> **核心稳健摘要（采纳 [04-independent-review-2026-11-28.md](./04-independent-review-2026-11-28.md) 第 5 节口径）**：
> 本轮从七个员工门户与既有资料中整理了 173 个内部 Web 候选，其中 156 个入口主机有浏览器观测，17 个仅完成 HTTP 快筛。原规则将 91 个入口列为 A/B，按两组终态重定向合并为 89 个入口组；这不等于 89 个经所有者确认的独立系统，也不证明完整读写权限。已在公网观察到 11 个 A/B 入口，在内网观察到另外 80 个，其中 76 个尚未测试公网。CAS、Cookie 和跨站请求提供了平台关联线索；匿名能力、会话互认、业务权限和安全绕过须分别验证。当前成果是员工账号视角的应用入口与依赖图谱，完整企业生态范围仍需补充业务线、消费者/移动端、轻应用及基础设施资料。
>
> **证据基线与未覆盖边界**：本文事实源自离线汇总数据集 [final_ecosystem_dataset.json](./final_ecosystem_dataset.json)、只读安全审计基线 [kecom-security-audit-report-2026-11-20.md](../kecom-security-audit-2026-11-20/kecom-security-audit-report-2026-11-20.md) 与独立复核 [04-independent-review-2026-11-28.md](./04-independent-review-2026-11-28.md)。**未覆盖的业务域边界**（见独立复核报告第 3 节）：整装/家装 SaaS、贝好家未形成独立覆盖记录；消费者网站/App/小程序及 A+/Link 客户端能力尚未系统覆盖；如视 VR 与房源/小区/楼栋/房屋主数据关系未独立成图；轻应用子应用路径与签名/令牌边界、消息/WebSocket、12 项历史未重测、17 项快筛退出及多角色/区域品牌仍待补证。

---

## 1. 本轮观测定量基线与方法学边界

在阅读架构视图之前，锚定本轮门户抽样与浏览器观测的精确复算口径及边界限制：
- **门户抽样闭环规模**：Phase 1 枢纽导航抽取与差异聚类共识别 **173** 个进入 Phase 2 评估的内部 Web 候选入口（156 站进入浏览器深扫 + 17 站 HTTP 快筛淘汰），另登记 **5** 个显式别名、**12** 个未重测历史项、**30 条目**后端/支撑记录（Phase 1 第 2 类 17 项 + 本轮 XHR 新观测 13 宿主，含通配模式 `*.ttb.test.ke.com` 与外部 `restapi.amap.com`，不应将这 30 项统视为内部隐性后端主机；另有 `app-prd.ke.com`、`hip.ke.com`、`hip.lianjia.com`、`secondx.data.lianjia.com` 4 个出现在重定向拓扑中但原台账未计入的设施宿主），以及 **35 个第 5 类外部导航/关联记录**（未分层证明 SSO 集成或资产归属）。
- **156 站原规则分级结构**：**91 站原判 A+B（38 A + 53 B，占比 `58.3%`；按两组重定向合并为 89 个候选业务入口组，尚未按系统所有者/产品标识核验独立系统实体）**、**15 站 C 级**（`9.6%`，混合 401/无权/超时/二次 SSO 滞留与裸根空壳）、**50 站 D–G**（D 级业务 RBAC 19 + E 级 HIP 拦截 23 + F 级独立认证 3 + G 级错误/不可达 5）。**A/B 级不自动等同完整业务读写权限**：B 级中 **3 站未捕获任何后端 API**、**14 站仅捕获 `login.ke.com`**，另有 `ketest-pro.ke.com`（停留在 `#/auth` 片段路由）与 `resume-agc.ke.com`（仅捕获身份与灰度接口）存在明确能力边界。
- **双网观测边界**：在 **22** 个公网直连深扫目标中，**11 站**按原规则判为 A/B；在内网隧道测试的 **144** 站中，观测到 **80 个内网 A/B 入口**（其中 **76 站公网未测**，仅 `chat-excel`、`jixiao`、`ketest-pro`、`speechhub` **4 站**记录了本次测试环境下公网失败、内网进入 B 类页面的可达性差异）；在 23 个 HIP 终态中，仅 **4 站**双网均记录 HIP 拒绝、**1 站**（`app-fly`）公网建连失败/内网 HIP 拒绝、**18 站**公网未测。
- **认证检测器与只读/脱敏门禁边界（R02 & R12）**：
  - `cas_redirect` 占比 **118 / 156（`75.6%`）**、A/B 中 **84 / 91（`92.3%`）** 为**脚本检测器分类结果**，`infer_sso_type()` 包含跳转/回调检测及基于 `SESSION`/`JSESSIONID`/`PHPSESSID`/`rememberMe`/`saas_token` 等 Cookie 名称的启发式推断分支，不等于逐站独立确认协议和权限；**6 个 `sso_type=none`**（`aiglasses`、`chat-excel`、`mobile.lianjia`、`speechhub`、`trusteeship.link.lianjia`、`vprivacy`）**不代表免登录或无需认证**，仅表示在预置 CAS 与既有业务 Cookie 的采集上下文下未观察到登录跳转（特别是托管系统 `trusteeship.link.lianjia.com` 系持预置凭证进入），真实匿名能力须以无凭证上下文专门核验业务 API。
  - **只读与脱敏边界**：采集器 `route.abort()` 仅拦截 `logout`/`signout`/`logoff` 路径，**不能证明严格只读**（本轮即记录到 `moma`/`app-moma` 页面加载触发 `POST prd-assistant-backend.ke.com/api/user/clear-cookies` 返回 200）；既有记录中的 `POST`（58 条）与 `GET`（617 条）多为查询/配置/初始化，后续须按接口语义界定只读允许范围。本轮已修补 `#/auth` 等认证路由片段参数脱敏逻辑并补齐检测规则，且离线门禁 `passed: true` **仅代表通过既有规则集**，不构成不存在任何敏感信息的绝对证明。

---

## 2. 员工账号视角四层应用入口与依赖图谱

以下视图将本轮观测到的 156 个应用入口节点、底层支撑网关、独立设施宿主与外部导航关联归纳为四个层次。**图例约定（区分三类证据边）**：
- **实线箭头（`-->`）**：本轮浏览器抓包直接**观察到的请求或跳转**（统一为 `调用方 → 被调用方`）；
- **加粗实线（`==>`）**：源自只读安全审计基线的**历史独立实证**（如 `KE-04`、`KE-24`）；
- **虚线箭头（`-.->`）**：基于 Cookie 名称共现簇、导航外链或技术特征形成的**关联线索 / 推断**。

```mermaid
flowchart TD
    subgraph L1["1. 观测网络与零信任网关边界 (Observation Network & Edge)"]
        PUB["公网直连观测面 (22 站实测: 11 A/B + app-moma 裸根 C)"]
        VPN["内网隧道观测面 (144 站实测: 80 A/B 入口, 其中 76 站公网未测)"]
        HIP["HIP 网关 (hip.ke.com 21站 + hip.lianjia.com 2站; 仅4站双网均拒)"]
        CDN["静态资源与对象存储 (img.ljcdn.com / file.ljcdn.com / ods.lianjia.com)"]
        TELE["行为上报与埋点网关 (public-digc.ke.com / public-h5-be-report.ke.com)"]
    end

    subgraph L2["2. 认证检测分类与 Cookie 名称共现线索 (IAM Detector & Cookie Co-occurrence)"]
        CAS["CAS 登录入口 login.ke.com (检测器分类 118/156, 含启发式推断分支)"]
        SUPA["Moma/轻应用 CAS+Supabase 链 (moma / app-moma / app-fly; app-prd 桥接)"]
        BEAR["本地存储 Bearer 模式 (wandou.ke.com localStorage.token)"]
        ISOL["认证孤岛或未完成认证 (admin-sunshine / zlogin / mail OWA / wiki / dawei / dooioo.com)"]
        CK16["16 组 Cookie 名称共现簇 / 平台关联线索 (仅记录名称, 非共享会话证明)"]
    end

    subgraph L3["3. 七大业务域候选入口分布 (91 原判 A+B / 89 候选入口组 + 15 C 级)"]
        D1["域1 房源新房与交易 20/28原判A+B (shouye / house / hetong / lease-pz / trusteeship / xinfang.a / deal.fang / listing-de)"]
        D2["域2 客源线索与触达 12/13原判A+B (ke.deyoulife / clue.a / wandou / helper / xiaobei / luoshu / m-jury / kemcc)"]
        D3["域3 商业化与规则风控 11/17原判A+B (b / brand / liulian / newhouse-cps / wrule / heimingdan / limu / flint)"]
        D4["域4 AI与数据智能 14/21原判A+B (moma / chatbi / odin / codin / is-prod / letsai / speechhub / biz-data / fast)"]
        D5["域5 员工门户与HR薪酬 16/30原判A+B (family / hr / kaoqin / xinchou / nltx / recruit / salary-middle / study)"]
        D6["域6 财务资产法务审批 8/24原判A+B (budget-control / bfa / pay / kepler / mzichan / contract / mknow / workflow)"]
        D7["域7 产研基建文化行政 10/23原判A+B (apollo.portal.life / cloud.intra / easy.intra / compass / its / mcg / wen)"]
    end

    subgraph L4["4. 观测后端依赖、测试域信号与外部关联 (Observed Backends & Signals)"]
        APPLUS["A+与德佑角色底座 (session-saas-a.* / main.* / saas.a.ke.com)"]
        NHGW["新房共享配置与业务网关 (darius.api.ke.com / i-wp.ke.com)"]
        WEBFE["统一知识规则服务网 (/web/fe/* + /web/loginUser/*)"]
        AIBK["AI与轻应用后端 (prd-assistant-backend / smart-mo-api / is-prod / moma-data)"]
        TESTE["云内网测试与异常信号 (rule-chat.ttb.test.ke.com / test-login.ke.com)"]
        EXT["第5类外部链接与第三方接口 (35导航关联未证SSO/归属 + restapi.amap.com)"]
    end

    PUB -->|"[实测跳转/请求]"| CAS
    PUB -->|"[实测请求]"| BEAR
    PUB -->|"[实测跳转 4站]"| HIP
    VPN -->|"[实测跳转/请求]"| CAS
    VPN -->|"[实测跳转 19站]"| HIP
    VPN -->|"[实测跳转/回落]"| ISOL

    CAS -.->|"[线索/检测分类]"| CK16
    CAS -->|"[实测跳转]"| SUPA
    CK16 -.->|"[名称共现线索]"| D1
    CK16 -.->|"[名称共现线索]"| D2
    CK16 -.->|"[名称共现线索]"| D3
    CK16 -.->|"[名称共现线索]"| D4
    CK16 -.->|"[名称共现线索]"| D5
    CK16 -.->|"[名称共现线索]"| D6
    CK16 -.->|"[名称共现线索]"| D7
    SUPA -->|"[实测入页]"| D4
    BEAR -->|"[实测入页]"| D2

    D1 -->|"[实测请求]"| APPLUS
    D1 -->|"[实测请求 darius.api/i-wp]"| NHGW
    D1 -->|"[实测请求 restapi.amap.com]"| EXT
    D2 -->|"[实测请求]"| APPLUS
    D2 -->|"[实测请求]"| WEBFE
    D3 -->|"[实测请求]"| WEBFE
    D4 -->|"[实测请求]"| AIBK
    D5 -->|"[实测请求 is-prod]"| AIBK
    D6 -->|"[实测请求 contract->is-prod]"| AIBK
    D6 -->|"[实测请求]"| WEBFE
    D3 -.->|"[实测生产外呼测试域]"| TESTE
    D5 -.->|"[实测生产外呼测试域]"| TESTE
    D1 -->|"[实测静态/对象加载]"| CDN
    L3 -->|"[实测埋点/上报]"| TELE
    D5 -.->|"[导航外链线索: 未证SSO或归属]"| EXT
```

---

## 3. 统一身份认证（IAM / CAS）与会话边界图

本轮观测显示出 **“表层 CAS 入口高频出现，底层认证机制、Cookie 作用域与会话生命周期边界尚未充分验证”** 的结构特征：
1. **CAS 检测器分类（118 / 156，A/B 中 84 / 91）**：脚本除观测 `login.ke.com` 跳转与 `/cas` 回调外，还包含基于常见会话 Cookie 名称的启发式推断分支；同时全量样本存在 `supabase_cas`（3 站）、`localstorage_bearer`（1 站）、`independent_login`（1 站及快筛 7 站）以及预置凭证上下文未见跳转的 `sso_type=none`（6 站，非免认证证明）。
2. **A+ 双重角色上下文底座**：`shouye`、`house`、`hetong`、`lease-pz`、`ke.deyoulife`、`clue.a` 在浏览加载中调用 `session-saas-a.*` 与 `main.*` 接口获取经纪人角色上下文。
3. **Moma 与 Supabase 会话边界纠偏（`KE-24` 与 R04）**：
   - `moma.ke.com`（Origin 1）经 CAS 后签发带浏览器持久化属性 **`Expires=2083` 的业务 Cookie `prd-assistant-token-prod`**（**该浏览器属性不证明服务端实际有效期至 2083，亦不足以将该 Cookie 定性为长期有效的 JWT**），主要调用后端 `prd-assistant-backend.ke.com` 及扩展接口域 `smart-mo-api.ke.com`（Origin 3）；
   - `app-moma.ke.com`（Origin 2）与 `moma.ke.com`、`smart-mo-api.ke.com` **属于三个不同的 Origin**；**“同源共享 `localStorage`”仅限定在 `app-moma.ke.com` 同一 Origin 内托管的多个轻应用之间**，不能跨 Origin 扩展到 `moma.ke.com` 与 `smart-mo-api.ke.com`；
   - 根据原安全审计报告实证边界：**CAS `/logout` 后重放 Moma 主站业务会话（`prd-assistant-backend.ke.com`）仍有效（二期配对实证）**；而 **Supabase JWT 与 CAS 注销的联动**（未取得有效前后配对）以及 **Moma 自有 logout 的服务端吊销**（round5 配对台账丢失）**均仍为阻塞待测**——撤回此前“CAS logout 不会吊销 Supabase 会话”的确定判断。
4. **跨业务令牌互认特定历史实证（`KE-04`）**：`wandou.ke.com` 采用 `localStorage.token` Bearer 模式，历史独立实验证实其网关接受内网普租 `puzu_lease_token` 与省心租托管 `lianjia_trusteeship_token` 作为合法 Bearer 凭据；该结论仅适用于此项独立验证，不能推广至全部 16 组 Cookie 名称共现簇。

```mermaid
flowchart LR
    U["员工账号预置浏览器上下文"] -->|"[实测跳转]"| CAS["CAS 登录中心 login.ke.com (检测器分类 118/156, 含启发式分支)"]

    CAS -->|"[检测分类 84 A/B站]"| G_CK["Cookie 名称共现线索层 (16 命名簇; 仅名未录Domain/Path/指纹)"]
    G_CK -.->|"[线索: MAIN_JSESSIONID/saas_token]"| SAAS["A+/德佑底座 (session-saas-a.* & main.*)"]
    G_CK -.->|"[线索: intelligentService_*]"| IS["智能服务簇 8 站 (其中 5 站实测调用 is-prod)"]
    G_CK -.->|"[线索: odin_token/dwh-*]"| OD["Odin 簇 3 站 (odin / codin / chatbi)"]
    G_CK -.->|"[线索: lianjia_token / DK / CG]"| BIZ["新房 10 站 & 德佑 DK 5 站 & CG 文化 5 站"]
    G_CK -.->|"[单站 Cookie 但业务无权/受限]"| RBAC["19 站 D 级 RBAC 403 + 15 站 C 级受限 (混合超时/401/空壳)"]

    CAS -->|"[实测跳转+KE-24: 签发 Expires=2083 Cookie]"| MOMA["Origin 1: moma.ke.com"]
    MOMA ==>|"[实测请求 /api/*; KE-24 历史实证: CAS注销后重放主站会话仍有效]"| PRDBK["prd-assistant-backend.ke.com (/api/*; Moma自有logout吊销待测)"]
    MOMA -->|"[实测跨Origin请求 /api/xiaomo/*]"| SMARTMO["Origin 3: smart-mo-api.ke.com"]
    CAS -->|"[实测跳转/app-prd桥接]"| APPMOMA["Origin 2: app-moma.ke.com (仅同源轻应用间共享 localStorage)"]
    APPMOMA -->|"[裸根落回 moma.ke.com/deploy_404 后实测请求 /api/*]"| PRDBK
    APPMOMA -->|"[app-fly 浏览器实测同源请求 /falcon/supabase-volc/*; JWT与CAS联动待测]"| FALCON["app-moma 同源 Falcon 网关 (app-moma.ke.com/falcon/supabase-volc/*)"]
    FALCON -.->|"[服务端代理关系待确认: 缺上游转发独立实证]"| FALCON_UP["上游后端 / Supabase 服务池 (服务端代理关系待确认)"]

    LEASE["内网租赁域 lease-pz & trusteeship"] ==>|"[KE-04 历史独立实证: 跨业务令牌被网关接受]"| WDGW["公网 wandou.ke.com 网关"]
    WD["wandou.ke.com 前端 localStorage.token"] -->|"[实测 Bearer 请求]"| WDGW

    U -.->|"[未入CAS或回落登录]"| ISO["认证孤岛群 (admin-sunshine / zlogin / mail OWA / wiki / dawei / hecapp / dooioo.com)"]
```

---

## 4. 网络隔离与候选入口边界对照拓扑图

将 **22 站公网直连深扫** 与 **144 站内网隧道深扫**（含 10 站双网交集）置于同一对照视图，必须严格区分“双网实测差”与“公网未测”：
- **公网直连观测 A/B 入口（11 站）**：AI 相关（5 站：`moma`、`letsai`、`chatbi`、`is-prod`、`aiglasses`）、客服/知识/表单/纠纷（5 站：`wandou`、`helper`、`xiaobei`、`luoshu`、`m-jury`）及商办新版（1 站：`listing-de`）。另有 `app-moma.ke.com` 仅访问裸根路径 `/` 落入 `deploy_404`（C 级，**不表示既有 `/app/{uuid}` 轻应用不可用或历史问题已修复**）。
- **内网观测 A/B 入口（80 站）**：其中 **76 站没有公网直连档案（公网未测）**，不能断言为仅限内网可用；仅 **`chat-excel`、`jixiao`、`ketest-pro`、`speechhub` 4 站**在本次测试环境下记录了公网建连失败、内网进入 B 类页面的可达性差异（暂时连接失败不证明长期网络访问策略；且 `ketest-pro` 仍滞留 `#/auth`）。
- **跨站调用关系（统一为 `调用方 → 被调用方`）**：
  - 内网工作台 `shouye.link.lianjia.com`、`link.lianjia.com` 在页面加载时主动跨站请求公网 `xiaobei.ke.com`（实测请求）；
  - 内网 `contract`、`lcm`、`recruit`（B 级）及 `cb`、`leader`（D 级）等 5 站主动跨站请求公网 `is-prod.ke.com/admin/skill/queryMainPage`（实测请求）。
- **HIP 网关拦截边界（23 站）与相关业务候选入口策略差异**：
  - 23 个 HIP 终态中，仅 **`ai-sec`、`bella`、`jianli`、`opengpt` 4 站**在公网与内网双网下均明确记录 HIP 拒绝；`app-fly` 公网建连失败、内网记录 HIP 拒绝（1 站）；其余 **18 站公网未测**。因此不能断言 23 站在公网与内网下的拦截表现相同，也不能据此单独推断 HIP 触发依赖终端准入状态（策略原因仍待配置或网关日志实证）。
  - `jianli.ke.com` / `resume-agc.ke.com`、`homeworld-front.ke.com` / `homeworld.ke.com`、`lingjing.ke.com` / `limu.ke.com` 登记为 **“相关业务候选入口的策略差异”**（**不称绕过**）：当前未证明每对入口共享相同受保护资源、数据范围与预期策略，且 `resume-agc` 缺少简历读取实证。

```mermaid
flowchart LR
    subgraph PUBZ["公网观测暴露面 (2A: 22 站实测 -> 11 原判A/B + app-moma 裸根C)"]
        P_CUS["客服/知识/表单/IM (5 站): helper / wandou / xiaobei / luoshu / m-jury"]
        P_DE["商办房源 (1 站): listing-de.ke.com"]
        P_AI["AI与智能服务 (5 站): moma / letsai / chatbi / is-prod / aiglasses"]
        P_SH["app-moma 裸根404 (C 级: 不代表既有轻应用不可用)"]
    end

    subgraph EDGE["双网对照与 HIP 拦截观测层"]
        FW_FAIL["本次测试公网失败->内网入B级 (4 站): chat-excel / jixiao / ketest-pro(#/auth) / speechhub"]
        HIPGW["HIP 拦截 (23 站: 双网HIP均拒 4站 + 公网失败/内网HIP 1站 + 仅内网测 18站)"]
    end

    subgraph INTZ["内网观测 A/B 入口 (80 站: 76站公网未测 + 4站双网差异)"]
        I_CORE["房源/交易/客源入口 (shouye / house / hetong / lease-pz / trusteeship / ke.deyoulife / clue.a / xinfang.a / deal.fang)"]
        I_HRFI["HR/薪酬/财法/合同入口 (family / hr / xinchou / recruit / resume-agc / salary-middle / bfa / pay / budget-control / kepler / contract / lcm)"]
        I_RND["产研与管理入口 (odin / codin / biz-data / fast / apollo.portal.life / cloud.intra / easy.intra)"]
    end

    I_HRFI -->|"[实测跨站请求 is-prod /admin/skill/queryMainPage]"| P_AI
    I_CORE -->|"[实测跨站请求 xiaobei checkUserLogin/config]"| P_CUS
    I_CORE ==>|"[KE-04 历史实证: puzu/trusteeship 令牌被 wandou 接受]"| P_CUS
    I_RND -.->|"[关联线索: odin_token 同名簇与 /kegate 路径]"| P_AI
    FW_FAIL -->|"[实测内网进入B级页面]"| INTZ

    HIP_EX["HIP 拒绝代表: 双网4站(ai-sec/bella/jianli/opengpt) + app-fly + 18仅内网测站"] ---|"[实测跳转/forbidden]"| HIPGW
    I_HRFI -.->|"[策略差异对照(未证同资源或绕过): resume-agc / homeworld / limu]"| HIPGW
```

---

## 5. 并存技术形态映射（推断）与域名收敛观察

域名后缀（`*.homelink.com.cn` / `*.lianjia.com` / `*.deyoulife.com` / `*.a.ke.com` / `*.ke.com`）、前端渲染特征（服务端直出、传统 SPA 与 Stencil Shadow DOM 等）与 API/认证网关路径仅能支持 **“并存技术形态映射（推断）”**，**不能单独作为严格历史演进时序的证明**。同时须注明：**Shadow DOM 检测（`shadow_dom_detected=true`）仅反映入口壳存在 Shadow Root，不等于已完成全部业务模块、交互流程与微前端框架的验证**。

```mermaid
flowchart LR
    subgraph M1["形态一 (推断): 传统单体与早期链家/德佑关联域 (.lianjia.com / .homelink.com.cn)"]
        M1_DOM["代表入口: workflow.lianjia / gte.lianjia / easy.intra.lianjia / fssc.lianjia / ishop.lianjia / loushu.lianjia / its.lianjia"]
        M1_TECH["观测特征: 服务端直出与早期 SPA, casLogin 或 ?ticket 透传, JSESSIONID / sre_login / gte_servers"]
    end

    subgraph M2["形态二 (推断): A+与德佑微前端入口域 (.link.lianjia / .deyoulife / .a.ke)"]
        M2_DOM["代表入口: shouye.link / house.link / hetong.link / lease-pz.link / ke.deyoulife / xinfang.a / clue.a / saas.a"]
        M2_TECH["观测特征: 9站入口检测到 Shadow DOM 壳(非全模块微前端验证), session-saas-a.* 请求, MAIN_JSESSIONID + saas_token"]
    end

    subgraph M3["形态三 (推断): 前后端分离中台与 AI 轻应用域 (.ke.com)"]
        M3_DOM["代表入口: family / hr / bfa / pay / budget-control / cloud.intra / odin / moma / chatbi / is-prod / speechhub"]
        M3_TECH["观测特征: /papi/* 与 GraphQL / /kegate/* / /web/fe/* 接口, 以及 Moma CAS+Supabase/AI 网关"]
    end

    M1 -->|"[实测重定向合流: link.lianjia->shouye / ke.link->ke.deyoulife]"| M2
    M1 -.->|"[并存历史淘汰/孤岛对照: fssc / 8.lianjia / price / hecapp & zjjg]"| M1_DEAD["第4类5别名(保留路径差异) + 历史淘汰池"]
    M2 -.->|"[推断形态映射/门户上收线索]"| M3
    M2 -->|"[实测双向互调与配置依赖: deal.fang <-> xinfang.a -> darius.api]"| M3
```

---

## 6. 复核校准后的六项关键架构观察

### 观察一：并存技术形态下的域名合流与“双域共存”现象
样本内部呈现多种技术形态并存与局部域名收口：
1. **实测重定向合流**：`ke.link.lianjia.com` 跳入 `ke.deyoulife.com`、`link.lianjia.com` 合流至 `shouye.link.lianjia.com`、`naturaloppty.ke.com` 合流至 `oomp.ke.com`、`bpm-m.ke.com` 合流至 `bpm.ke.com`；另 Phase 1 第 4 类登记 **5 个显式别名**（`elearning`→`study`、`fang.deyoulife`→`house.link`、`helper.lianjia`→`helper.ke`、`home.ehr.lianjia`→`family.ke`、`zhenzhu`→`listing-de`）。需注意：**别名归并仍须保留具体路径对应的业务模块与能力差异**（如学习平台或 `kemcc` 的 `/templatesManage` 与 `/noticeCenter`），不能仅凭域名归并抹去路径差异。
2. **双域共存与区域自治**：如 IT 双域名 `its.ke.com` 与 `its.lianjia.com`；报销域并存 `fssc.lianjia.com`（F 级）、`finops.ke.com`/`rpm.ke.com`（C 级二次 SSO 滞留）及 `budget-control`/`pay`/`bfa`（B/A 级）；上海德佑 `*.dooioo.com` 体系保留 `login.dooioo.com`（9 个上海子域回调）与 `renzi.dooioo.com`。

### 观察二：16 组 Cookie 名称共现簇作为跨业务线“平台关联线索”
剔除通用或统计类 Cookie（`lianjia_ssid`/`secdn_server_bak`/`rememberMe` 等）后，按名称出现关系可归纳出 16 组共现簇（如 A+ 8 站、智能服务 8 站、新房 `lianjia_token` 10 站、德佑 DK 5 站、CG 文化 5 站、Odin 3 站、薪酬中台 3 站等）。**必须限定其证明边界**：本轮仅记录了各页面全部响应 `Set-Cookie`（含跨站组件）的 Cookie 名称，未完整记录签发宿主、Domain、Path、分区属性及脱敏值指纹；因此**同名 Cookie 共现仅作为平台关联线索，不能直接推出跨应用共享会话或横向移动**。当前仅对 `KE-04` 独立历史实验证实的特定跨业务令牌互认（`wandou.ke.com` 接受 `puzu_lease_token` 与 `lianjia_trusteeship_token`）保留确定结论。

### 观察三：双网观测面、公网服务被内网调用及策略差异对照
1. **公网观测入口的能力边界**：在公网无需隧道即可进入的 11 个原判 A/B 入口中（`moma`、`wandou`、`chatbi`、`is-prod`、`listing-de`、`helper`、`xiaobei`、`luoshu`、`m-jury`、`letsai`、`aiglasses`），**11 个入口并不等于均具备员工认证闭环与完整业务读写能力**：其中 `letsai` 仅捕获 `login.ke.com` 登录网关、`aiglasses` 未捕获任何后端 API（且为预置凭证上下文 `sso=none`，匿名能力待无凭证核验）；即使存在 `POST` 请求（全量 58 条），也多为查询/配置/初始化，不直接证明业务写入权限。
2. **内网系统主动调用公网能力组件**：实测捕获内网 `shouye.link.lianjia.com` 与 `link.lianjia.com` 跨站调用公网 `xiaobei.ke.com`；内网 `contract`、`lcm`、`recruit`、`cb`、`leader`（5 站）主动跨站调用公网 `is-prod.ke.com/admin/skill/queryMainPage`。
3. **相关业务候选入口的策略差异（不称“绕过”）**：`jianli`（双网 HIP 拒绝）与 `resume-agc`（内网 B 级，仅捕获身份与灰度判断接口、无简历业务读取证据）、`homeworld-front`（仅内网测 HIP 拒绝）与 `homeworld`（仅内网测 B 级）、`lingjing`（仅内网测 HIP 拒绝）与 `limu`（仅内网测 A 级）三组对照，均仅登记为**相关业务候选入口的策略差异**，未证明共享同一受保护资源或存在安全绕过。

### 观察四：快筛队列与 SPA 终态分流（R09 精确区分）
P1/P2 浏览器复核队列共 **72** 站，最终 **31 / 72（`43.1%`）** 落入 D–G（含 C 类为 `42 / 72 = 58.3%`）。但复核队列包含两种不同前置标签，不应混为“假通过率”：
- **快筛判可访问（`accessible_verified_or_page` 47 站）**：最终 A/B 21 站、C 级 7 站、D–G 硬拒绝 **19 / 47（`40.4%`）**、含 C 类非 A/B 为 **26 / 47（`55.3%`）**；
- **SPA 壳待浏览器确认（`spa_shell_needs_browser` 25 站）**：最终 A/B 9 站、C 级 4 站、D–G 12 站——该 25 站本就是待确认状态，**不应计入已判通过**。
- 此外，全量 15 个 C 类（及上述 11 个复核队列 C 类）混合了明确无权（`/notauth`、`/401`、`/noPerms`）、API 401、二次 SSO 滞留、20 秒沉降超时以及裸根空壳等多种原因，**不宜全部等同鉴权失败**。

### 观察五：认证机制异质性与会话边界待测项
- **Moma 与 Supabase 会话边界（R04 & R11.1）**：`moma.ke.com` 经 CAS 签发 `Expires=2083` 浏览器持久化属性的 `prd-assistant-token-prod` Cookie（不证明服务端实际有效期至 2083）。原安全审计 `KE-24` 配对实证支持“CAS `/logout` 后重放 Moma 主站业务会话仍有效”，而 Supabase JWT 联动与 Moma 自有 logout 吊销仍为阻塞待测；且 `moma.ke.com`、`app-moma.ke.com`、`smart-mo-api.ke.com` 为三个不同 Origin，“同源共享 `localStorage`”仅适用于同一 `app-moma.ke.com` Origin 内的多个轻应用之间（其裸根访问 C 级 404 不代表既有轻应用不可用或历史问题已修复）。
- **跨业务令牌复用特定实证（`KE-04`）**：`wandou.ke.com` 采用 `localStorage.token` Bearer 模式，历史独立实验证实其网关同时接受 `puzu_lease_token` 与 `lianjia_trusteeship_token`。
- **认证孤岛与过渡期阻塞**：10 处未入主 CAS 或回落登录的独立入口（3 站 F 级深扫 + 7 站快筛淘汰），以及 `finops`/`rpm`（`ecs_console` `#/ssoLogin` 滞留）与 `bpm`/`bpm-m`（ActionSoft）。

### 观察六：运行时异常外呼与后端台账口径一致性（R10）
1. **生产页面运行时请求测试环境接口（2 处实证信号）**：`heimingdan.lianjia.com`（A 级）加载时请求 `GET rule-chat.ttb.test.ke.com/api/chat/fixed_script`（`302`）；`hrlearn.ke.com`（D 级）加载时请求 `GET test-login.ke.com/authentication/sdk/init`（`200`）。
2. **失效链路残留请求**：已被 HIP 拦截的 `app-fly.ke.com` 在重定向前仍发起 `app-moma.ke.com/falcon/supabase-volc/.../auth/v1/authorize`（`302`）及 `ai-security-data.ke.com/api/v1/collect/report`（`200`），并经 `app-prd.ke.com` 中转。
3. **后端台账与外链口径修正**：原“30 项”（第 2 类 17 项 + 新观测 13 宿主）包含通配模式 `*.ttb.test.ke.com` 与外部第三方接口 `restapi.amap.com`，不应将这 30 项统视为内部隐性后端主机；已明确将 `app-prd.ke.com`、`hip.ke.com`、`hip.lianjia.com`、`secondx.data.lianjia.com` 4 个出现在重定向拓扑但原未计入 30 项的设施宿主单列说明（系既有总库计数口径不一致，非新发现域）；同时明确第 5 类 35 个外部链接仅为门户导航/关联记录，尚未分层证明 SSO 集成或企业资产归属。
