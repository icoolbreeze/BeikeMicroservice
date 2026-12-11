# MOMA-API 底层业务能力网关接口说明书（613 接口全集）

## 1. 网关协议、鉴权与实测注意事项

Moma 内部封装了 **613 个跨业务线后端 HTTP 接口**（`56` 个 `providerCode` × `89` 个 `group`），统一注册于能力网关元数据表，供 **应用（`platform_ability` Kit）** 与 **专家（`connector_interfaces_map["1"]`）** 按白名单精准挂载调用。

### 1.1 元数据管理接口（已实测可用 `200`）

| 功能 | Method | URL | 参数说明 | 实测结论 |
| --- | --- | --- | --- | --- |
| 全量底层能力接口库（含 Schema） | `GET` | `https://prd-assistant-backend.ke.com/api/connector/moma-api/interfaces` | 无必填参数；**响应约 11.27 MB**，注意放宽客户端读取上限 | **可用(200)**（返回 613 条） |
| 可浏览能力清单 | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/browse` | `page`, `pageSize`, `chatId`, `boundOnly` | **可用(200)**（返回 273 条） |
| 平台能力目录 | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/platform-api/catalog` | `page`, `pageSize`, `chatId` | **可用(200)**（返回 273 条） |
| 按提供方检索能力 | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/provider-list` | `providerCode`（必填）, `page`, `pageSize`, `keyword` | **可用(200)**（返回 127 个提供方或对应列表） |
| 单能力全量详情（含入出参） | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/detail/{id}` | `{id}` **必须为数值型 ID**（如 `24`、`118`），不可传 `abilityCode` | **可用(200)**（613/613 全部可达） |
| 查询我的策略与授权 | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/{abilityCode}/my-permission` | 路径段 **必须传 `abilityCode`**（如 `GXnGRdnEQxqRnbopnUbrGiykabBhMWXr`），可选 `?chatId=` | **可用(200)**；传数值 ID 报 `接口不存在` |
| 能力分类树 | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/category/tree` | 可选 `providerCode` | **可用(200)**（63 个分类节点） |
| 平台分类与目录 | `GET` | `https://prd-assistant-backend.ke.com/api/platform-api/categories`、`.../abilities` | `page`, `pageSize`, `providerCode`, `keyword` | **可用(200)** |
| 提供方域名映射 | `GET` | `https://prd-assistant-backend.ke.com/api/gateway/ability/provider/{providerCode}/host-mapping` | `providerCode` | **可用(200)**（返回 `prodHost`/`testHost` 等配置项） |

### 1.2 能力网关执行接口实测真相（`execute`）

- **静态路径不可直连**：能力详情里的 `path` 字段统一写作 `/api/ability/execute/<abilityCode>`，但直接向 `prd-assistant-backend.ke.com/api/ability/execute/<code>` 或 `moma.ke.com/api/ability/execute/<code>` 发起 `GET`/`POST` 均返回 **HTTP 404**。
- **实际执行入口**：`POST https://prd-assistant-backend.ke.com/api/gateway/ability/execute/<abilityCode>`
  - 网关入口只接受 **`POST`**（即使目标上游业务接口本身为 `GET`，用 `GET` 调网关也会返回 `Request method 'GET' not supported`）。
  - 请求 Body（JSON）强制依次校验：**`chatId`**（未传报 `chatId 不可为空`）与 **`operateUcId`**（仅传 `chatId` 报 `operateUcId 不可为空`），并结合会话/专家绑定策略（`abilityToken`）放行。
  - **定位结论**：外部客户端不应绕过运行时单独裸调 `/gateway/ability/execute/<code>`；正确集成方式是在 Moma 应用内挂载 `platform_ability` Kit 或通过具备 `connector_interfaces_map` 授权的专家会话触发调用。

### 1.3 613 能力池质量清洗与 273 前台编目差异说明

2026-12-11 对全量 **613** 个 MOMA-API 底层能力按 `apiUrl`、`abilityName`、`group`、`providerCode` 开展质量清洗（见 [gateway-abilities.csv](gateway-abilities.csv) 新增列 `quality_tier` 与 `quality_flags`，以及 [summary.json](summary.json) 的 `ability_quality` 统计）：

1. **互斥质量主分级（`quality_tier`，优先级：`deprecated` > `test_or_internal_name` > `test_or_preview_url` > `prod_clean`）**：
   - **`prod_clean`（干净生产能力）**：**477** 个（占全池 77.8%）；
   - **`test_or_preview_url`（测试域 / 预览域 / 内网裸 IP）**：**91** 个；
   - **`test_or_internal_name`（测试 / 勿申请 / XSS / demo / 不对外提供等命名或分组）**：**40** 个；
   - **`deprecated`（名称含过时 / 废弃 / `deprecated`）**：**5** 个。
2. **多维风险标记分布（`quality_flags`，单条能力可同时命中多类标记）**：
   - `preview_url`（`apiUrl` 含 `preview-`）：**58** 条；
   - `test_name_or_group`（名称/分组/提供方含 `测试`、`勿申请`、`xss`、`ceshi`、`prd_test`、`demo`、`不对外提供`）：**40** 条；
   - `test_domain`（`apiUrl` 含 `.test.`、`test-api.`、`test-xy.`）：**39** 条；
   - `private_ip`（`apiUrl` 含内网 `10.x.x.x` IP）：**14** 条；
   - `deprecated_name`（名称含 `过时`、`废弃`、`deprecated`）：**5** 条。
3. **`in_gateway_browse=True`（273 前台编目）vs `False`（340 未上编目）对照**：

| 队列 (`in_gateway_browse`) | 总数 | `prod_clean` | `test_or_preview_url` | `test_or_internal_name` | `deprecated` | 说明 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| **`True`（前台能力市场可见）** | **273** | **183** | 85 | 4 | 1 | 前台 273 条中仍有 90 条（33.0%）携带测试/预览/过时标记，接入前应先过滤 `quality_tier=prod_clean` |
| **`False`（仅全量接口库可见）** | **340** | **294** | 6 | 36 | 4 | 未上前台的 340 条中反而包含 **294** 个干净生产能力（经 `GET /api/connector/moma-api/interfaces` 暴露） |
| **合计** | **613** | **477** | **91** | **40** | **5** | — |

---

## 2. 提供方全览（56 个 `providerCode`）

| `providerCode` | 接口数 | 主要上游业务域名 |
| --- | ---: | --- |
| `moma-pm` | 99 | `api-penalize.ke.com, api.bkjk-inc.com, api.sinan.lianjia.com, crm.ke.com, delivery.house.ke.com, freeform.lian` |
| `moma` | 57 | `amap-proxy.ke.com, api.map.baidu.com, ark.cn-beijing.volcengineapi.com, ark.cn-beijing.volces.com, falcon.ke.c` |
| `design-anything` | 47 | `i.utopia-life-fe-bff-rubiks.home.ke.com, preview-design-anything.ke.com` |
| `bhjia` | 38 | `c2m-moma.api.ke.com` |
| `jioayi_center` | 37 | `10.203.247.76:3001, api.signcenter.ke.com, appoint.signcenter.ke.com, aston.ke.com, dispatch.signcenter.ke.com` |
| `moma-email` | 35 | `api.sinan.lianjia.com, api.test.tta.test.ke.com, flow-forge.ttb.test.ke.com, freeform.lianjia.com, i.aroute.ke` |
| `sinan` | 33 | `agent-runtime.ke.com, api.sinan.lianjia.com, api.test.tta.test.ke.com, i.reds-gateway.ke.com, pinzhi-measure.k` |
| `zhengzhuangxiaoshoupinzhi` | 32 | `aigc-agent.xixiaobin.ttb.test.ke.com, i-aigc-agent.home.ke.com, i.activity.home.ke.com, preview-tmp.utopia-act` |
| `finance_compliance` | 20 | `fssc-time-platform.fssc-test.ttb.test.ke.com, fssc-time-platform.ke.com` |
| `lft` | 18 | `api-inc.ehomepay.com.cn, vastlens-mcp-server.lft-test1.ttb.test.ke.com` |
| `buding` | 14 | `i.chat.ke.com, i.osa-os-api.ke.com, i.osa-os-core.ke.com, langfuse.ke.com` |
| `lft-aiagent-platform-gateway` | 14 | `lft-aiagent-platform-gateway.ke.com` |
| `bpm` | 13 | `api.sinan.lianjia.com, bpm.ke.com` |
| `beiyizhuan` | 12 | `api-inc.ehomepay.com.cn, api.ehomepay.com.cn, test-api.ehomepay.com.cn` |
| `aims` | 11 | `preview-rent-search-strategy.bke.com` |
| `renderloom` | 10 | `renderloom.ttb.test.ke.com` |
| `shengxz_house` | 9 | `api.trusteeship.house.lianjia.com` |
| `bkbi` | 8 | `i.b.ke.com` |
| `cashcow` | 8 | `i.aroute.ke.com` |
| `huijuyunguanjia` | 7 | `api.cloud.keeper.lease.ke.com, api.huiju.house.octopus.ke.com, api.sinan.lianjia.com, smart-butler-cli.ke.com` |
| `moma-火山` | 7 | `ark.cn-beijing.volcengineapi.com, mediakit.cn-beijing.volces.com` |
| `gongdanQA` | 6 | `agent-runtime.ke.com, api.sinan.lianjia.com, centralized-knowledge.ke.com` |
| `User-Roles` | 5 | `sa-odin.api.ke.com` |
| `fengkong` | 5 | `pc-service.taigong.ke.com, public-risk-control-home.ke.com, risk-content-security-manager.ke.com, riskplatform` |
| `kang_zuo` | 5 | `zhanting.ke.com` |
| `shandian-platform` | 5 | `api.sinan.lianjia.com, sinan-agent-server.ke.com, sinan-im.ke.com` |
| `jtpzswx` | 4 | `data.label.api.ke.com, i.data.api.lianjia.com, pinzhi-ai.ke.com` |
| `moma-footprint-data` | 4 | `mr-saas.ke.com, saas-xinxuan.ke.com` |
| `talk-heart` | 4 | `i.aroute.ke.com` |
| `caigou` | 3 | `caigou-intra.ke.com` |
| `iot` | 3 | `i.utopia-scs-saas.home.ke.com` |
| `mdm` | 3 | `i.aroute.ke.com` |
| `tax-platform` | 3 | `i.aroute.ke.com` |
| `test` | 3 | `（未标明/网关内置）` |
| `yezhuyingxiao` | 3 | `i.aroute.ke.com` |
| `ai-ml-agent` | 2 | `ai-ml-agent.aistudio-rent-plat-algo.kcs.ke.com` |
| `bella` | 2 | `bore.ke.com` |
| `hanbao` | 2 | `dwh-chatbi.api.ke.com` |
| `prd_test` | 2 | `test-xy.ke.com, weapons.ke.com` |
| `space-api` | 2 | `falcon.ke.com` |
| `supbase-skill-api` | 2 | `moma-supabase-gw.ke.com` |
| `yusuankongzhi` | 2 | `budget-control.ke.com, i.aroute.ke.com` |
| `AI-yunchou` | 1 | `query.data.lianjia.com` |
| `Moma-appHub` | 1 | `i.aroute.ke.com` |
| `cdaunpingtai` | 1 | `i.map-service.ke.com` |
| `hegui` | 1 | `enlawten.ke.com` |
| `huijuzuwu` | 1 | `api.quality.core.huiju.ke.com` |
| `lifangtongfenzhang` | 1 | `api-inc.ehomepay.com.cn` |
| `mdyy` | 1 | `diandong.ke.com` |
| `moma-internal` | 1 | `i-moma.ke.com` |
| `panfangxitong` | 1 | `prod-hj-rent-search-strategy.bke.com` |
| `profile-platform` | 1 | `data.label.api.ke.com` |
| `wx-service` | 1 | `qyapi.weixin.qq.com` |
| `xingyun-force-lavanna-lj` | 1 | `lavanna-lj.intra.ke.com` |
| `xinquanxian` | 1 | `api.permission.lianjia.com` |
| `zulinc` | 1 | `app-center-rentplat-activity.ttb.test.ke.com` |

---

## 3. 业务分类组分布（89 个 `group`）

| 分类组 `group` | 接口数 | 分类组 `group` | 接口数 | 分类组 `group` | 接口数 |
| --- | ---: | --- | ---: | --- | ---: |
| `sinankf` | 140 | `other` | 26 | `benefits/tijian` | 25 |
| `design_anything/xiaoquye` | 24 | `zhuang/legao` | 21 | `map` | 19 |
| `lftong` | 18 | `jiaoyi/shengxinzuhetong/ceshi` | 14 | `design_anything/yiyezhi` | 13 |
| `beiyizhuan` | 12 | `moma` | 12 | `video/huoshan` | 12 |
| `aims` | 11 | `design_anything/lingganku` | 10 | `cjhg/gongxiangzuoye` | 10 |
| `cjhg/shenheshixiaoxitongshengchan` | 10 | `video/ait` | 10 | `renderloom` | 10 |
| `zhuang/gongfu` | 9 | `bkbi` | 8 | `cashcow/xinchoudayi` | 8 |
| `shengxz` | 8 | `bpm/bpm_yingyongquanxianjiekou_xin` | 7 | `buding/matrix` | 7 |
| `jiaoyi/jiqian` | 7 | `jiaoyi/ershouhetong` | 7 | `beihaoj/tudi` | 6 |
| `beihaoj/zhoubianpeitao` | 6 | `bpm/bpmyingyongquanxianjiekou_lao` | 5 | `security/fengkongzhongtai` | 5 |
| `jiaoyi/lvyue` | 5 | `zhuang/zhanting2_0` | 5 | `uc` | 5 |
| `video/huoshan_ait` | 5 | `beihaoj/loupan` | 4 | `beihaoj/shujubaobiao` | 4 |
| `beihaoj/zidingyikebijia` | 4 | `beihaoj/tongyongzhinengti` | 4 | `jiaoyi` | 4 |
| `emp_cert` | 4 | `beihaoj/chengshi_bankuai_xingzhengqu` | 3 | `buding/langfuse` | 3 |
| `caigou` | 3 | `yunguanjia/xiansuobaopan` | 3 | `yunguanjia/diandongxiansuo` | 3 |
| `zhuang/zhihuigongdi` | 3 | `jituanpinzhi/pinzhiyezhufuwu` | 3 | `beiyizhuan/zhifuzhinengti` | 3 |
| `mdm` | 3 | `tax_platform` | 3 | `yezhu/loupanyoushi` | 3 |
| `ai_ml_agent` | 2 | `bella` | 2 | `beihaoj/kaipanjiance` | 2 |
| `beihaoj/liangjiazhesuanxishu` | 2 | `beihaoj/kehudongcha` | 2 | `buding/osa_api` | 2 |
| `hanbao` | 2 | `zhifushanghu` | 2 | `beiyizhuan/zhifushucai` | 2 |
| `beiyizhuan/zhifuhexin` | 2 | `beiyizhuan/zhifuzhishiku` | 2 | `beiyizhuan/zhifujiejuefangan/daishoumokuai` | 2 |
| `speech` | 2 | `video/aliyun` | 2 | `wx_service` | 2 |
| `prd_test/momazhinengyingyong` | 2 | `video/hyperframes` | 2 | `yusuankongzhi` | 2 |
| `ai_yunchou` | 1 | `beihaoj/sousuo` | 1 | `bpm/renyuanquanxianjiekou` | 1 |
| `buding/wuliao` | 1 | `cduanpingtai` | 1 | `cjhg` | 1 |
| `yunguanjia/sinanwaihu` | 1 | `huijuzuwu` | 1 | `jituanpinzhi/youjiqiaoxun` | 1 |
| `beiyizhuan/anlibaoxian` | 1 | `mdyy` | 1 | `zhuang` | 1 |
| `panfang` | 1 | `prd_test/fenlei1/fenlei11` | 1 | `prd_test/fenlei2` | 1 |
| `profile_platform/keshuju` | 1 | `xss_test_group` | 1 | `benefits` | 1 |
| `security/xinquanxian` | 1 | `zulin` | 1 |  |  |

---

## 4. 重点已绑定 / 核心业务底层能力详表（含入参 & 出参 Schema）

下表精选 **专家实际高频绑定（Top 40 专家 `connector_interfaces_map` 实测命中 52 个接口）** 及主要业务提供方（`moma`、`moma-pm`、`bhjia`、`design-anything`、`jioayi_center`、`sinan`、`finance_compliance`、`lft`、`bpm`、`beiyizhuan`、`bkbi`、`renderloom` 等）的代表性接口。全量 **613 个接口** 逐条 Schema 请直接检索 [gateway-abilities.csv](gateway-abilities.csv) 或 [moma-api-catalog.xlsx](moma-api-catalog.xlsx) 的 `底层能力613` 工作表。

| ID | `abilityCode` | 提供方 | 名称 | 方法 | 真实上游 `apiUrl` | 入参 Schema（`*` 必填） | 出参核心字段 |
| ---: | --- | --- | --- | --- | --- | --- | --- |
| 570 | `u_29239439_4203620b` | `AI-yunchou` | Doris查询 ★专家绑定 | `POST` | `http://query.data.lianjia.com/api/query/sql` | connectParam*:object; connectParam.password*:string; connectParam.userName*:string; connectParam.clusterId*:string; engine*:string; sql*:str | code*:integer; data*:object; data.columnType*:['null', 'string', 'object']; data.list*:array; data.list[].area_name*:str |
| 157 | `u_31282463_8be0440a` | `Moma-appHub` | 系统号/ucid获取用户信息 | `GET` | `http://i.aroute.ke.com/uc/ehr/user` | userCode:integer; account:string; id:integer; email:string | （未定义） |
| 110 | `u_30881389_f1bd70fd` | `User-Roles` | （测试中勿申请）贝联权限权限 | `GET` | `http://sa-odin.api.ke.com/auth/getUserRoles` | ucid*:string | code*:integer; data*:object; data.ucid*:string; data.roleVos*:array; data.roleVos[].roleId*:integer; data.roleVos[].role |
| 111 | `u_30881389_241eda12` | `User-Roles` | （测试中勿申请）贝联用户下门店 | `GET` | `http://sa-odin.api.ke.com/auth/getMemberShop` | ucid*:string; appType*:string | code*:integer; data*:array; data[].shopCode*:string; data[].shopName*:string; data[].brandName*:string; data[].brandCode |
| 112 | `u_30881389_ff1185c5` | `User-Roles` | （测试中勿申请）诊断进度 | `GET` | `https://sa-odin.api.ke.com/diagnosis/alliance/diagnosisStatus` | shopCode*:string; statMonth*:string | code*:integer; data*:integer; msg*:string |
| 113 | `u_30881389_3758bdbf` | `User-Roles` | （测试中勿申请）财务诊断数据 | `POST` | `http://sa-odin.api.ke.com/diagnosis/alliance/diagnosisFinance` | shopCode*:string; statMonth*:string; cityCode*:string; ucid*:string | code*:integer; msg*:string; data*:object; data.costData*:object; data.agentData*:object; data.commissionData*:object; da |
| 490 | `u_31378349_00a1d69e` | `ai-ml-agent` | 创建建模项目 | `POST` | `https://ai-ml-agent.aistudio-rent-plat-algo.kcs.ke.com/api/moma/v1/projects` | title:string; demand*:string; task_type:string | project_id*:string; title:string; task_type:string; project_url*:string; next_step:string |
| 491 | `u_31378349_fb8d936c` | `ai-ml-agent` | 查询项目状态 | `GET` | `https://ai-ml-agent.aistudio-rent-plat-algo.kcs.ke.com/api/moma/v1/projects/{project_id}` | project_id*:string | project_id*:string; title:string; task_type:string; contract_confirmed:boolean; task_status*:string; project_url*:string |
| 452 | `u_31529846_10c7dfd7` | `aims` | 查询网格地图数据（只读） | `GET` | `http://preview-rent-search-strategy.bke.com/api/v1/customMap/getMapData` | cityId*:string; mapType*:integer; mapId*:string; resetType*:integer | code*:integer; message:string; data*:object; data.mapId*:integer; data.mapName:string; data.mapType:integer; data.region |
| 453 | `u_31529846_3ca2812d` | `aims` | 查询网格经营概览（只读） | `GET` | `http://preview-rent-search-strategy.bke.com/api/v1/customMap/getMapCardData` | id*:string; idType*:integer; regionCode*:string; areaCode*:string; cityId*:string; mapId*:integer | code*:integer; message:string; data*:object |
| 454 | `u_31529846_dfdcf280` | `aims` | 查询经纪人分层统计（只读） | `GET` | `http://preview-rent-search-strategy.bke.com/api/v1/customMap/getBrokerLayerStats` | id*:string; idType*:integer; regionCode*:string; areaCode*:string; cityId*:string; mapId*:integer | code*:integer; message:string; data*:array; data[].layerCode:string; data[].layerName:string; data[].brokerCnt:integer;  |
| 455 | `u_31529846_8d793b94` | `aims` | 查询网格健康概览（只读） | `GET` | `http://preview-rent-search-strategy.bke.com/api/v1/areaHealth/gridHealth` | cityId*:string; mapType*:integer; gridName*:string | code*:integer; message:string; data*:object |
| 97 | `u_31509580_fb3de2fa` | `bella` | bella知识库保存QA对 | `POST` | `http://bore.ke.com/knowledge/openapi/v1/saveQaPair` | Authorization*:string; fileId*:string; question*:string; answer*:string; cities*:array | data*:object; data.knowledgeGroupId*:string |
| 98 | `u_31509580_7c1a295d` | `bella` | bella知识库删除QA对 | `POST` | `http://bore.ke.com/knowledge/openapi/v1/deleteQaPair` | fileId*:string; knowledgeGroupId*:string; Authorization*:string | data*:object; data.knowledgeGroupId*:string |
| 25 | `u_20165182_dbfc7811` | `bhjia` | 查询城市板块列表 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/block/list/full-detail/v1` | cityCode*:string; cityName*:string; coordinateType*:string | code*:string; message*:string; data*:array; data[].cityCode*:string; data[].cityName*:string; data[].districtCode*:strin |
| 27 | `u_28795083_5862438b` | `bhjia` | 查询用户授权城市列表 ★专家绑定 | `GET` | `https://c2m-moma.api.ke.com/permission/city/list/v1` | （无显式入参） | code*:string; message*:string; data*:array; data[].name*:string; data[].code*:string; requestId*:string; success*:boolea |
| 28 | `u_20165182_7ba33b60` | `bhjia` | 查询新房楼盘基础信息 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/resblock/new/base-info/v1` | cityCode*:string; cityName*:string; resblockId*:string | code*:string; message*:string; data*:object; data.resblockId*:string; data.resblockName*:string; data.projectCode*:strin |
| 29 | `u_20165182_fec400ba` | `bhjia` | 查询二手楼盘基础信息 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/resblock/second/base-info/v1` | cityCode*:string; cityName*:string; resblockId*:string | code*:string; message*:string; data*:object; data.resblockId*:string; data.cityName*:string; data.cityCode*:string; data |
| 58 | `u_31421099_1d6ef9e6` | `bhjia` | 查询土地详情 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/land/corrected/detail/v1` | cityCode*:string; cityName*:string; sourceSystem:string; id*:string; coordinateType*:string | code*:string; message*:string; requestId:string; success*:boolean; data:object; data.id:string; data.landNo:string; data |
| 62 | `u_31421099_3c1c22aa` | `bhjia` | 周边配套(交通、教育、商业、医疗、景观)查询 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/land/surround/query/v1` | cityCode*:string; cityName*:string; landId*:string; location*:string; key:string; coordinateType*:string; distanceParams:object; distancePar | code*:string; message*:string; requestId:string; success*:boolean; data:object; data.total:object; data.total.queryDista |
| 66 | `u_31421099_f9c85cb1` | `bhjia` | 查询不利因素 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/land/disadvantage/query/v1` | cityCode*:string; cityName*:string; landId*:string; location*:string; key:string; coordinateType*:string | code*:string; message*:string; requestId:string; success*:boolean; data:array; data[].distance:integer; data[].walkDista |
| 70 | `u_31421099_e4455618` | `bhjia` | 查询楼盘分布(按坐标和范围) ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/resblock/location/query/v1` | cityCode*:string; cityName:string; location*:string; distance:number; typeList:array; coordinateType*:string; status:string | code*:string; message*:string; requestId:string; success*:boolean; data:array; data[].name:string; data[].alias:string;  |
| 88 | `u_30677169_e2f50ad1` | `bhjia` | 纵横数据报表指标趋势查询 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/dashboard/metric/trend/v1` | cityCode*:string; cityName*:string; startDate*:string; endDate*:string; period*:string; region*:object; region.type*:string; region.list*:ar | code*:string; message*:string; data*:array; data[].date:string; data[].rowName:string; data[].columnName:string; data[]. |
| 134 | `u_31421099_5e2bd3ad` | `bhjia` | 查询贝壳行政区电子围栏列表 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/city-district/ke-rail/list/v1` | cityCode*:string; cityName*:string; coordinateType*:string | code*:string; message*:string; requestId:string; success*:boolean; data:array; data[].id:integer; data[].provinceCode:st |
| 136 | `u_31477190_fe724a3d` | `bhjia` | 查询KMI指数数据 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/kmi/query/v1` | cityName*:string; cityCode:string; startDate*:string; endDate*:string; period*:string; targetCodeList*:array | code*:string; message*:string; requestId:string; success*:boolean; data:array; data[].date*:string; data[].newDealVolume |
| 137 | `u_31477190_270e5bf3` | `bhjia` | 查询成交明细 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/dashboard/deal/detail/v1` | cityCode*:string; cityName:string; startDate*:string; endDate*:string; type*:string; period*:string; region*:object; region.type*:string; re | code*:string; message*:string; data*:object; data.detail*:object; data.detail.page*:integer; data.detail.pageSize*:integ |
| 323 | `u_30677169_e01ac12e` | `bhjia` | 根据楼盘名称模糊搜索楼盘列表 ★专家绑定 | `POST` | `https://c2m-moma.api.ke.com/resblock/keyword/query/v1` | cityCode*:string; cityName*:string; key*:string; typeList*:array | code*:string; message*:string; data*:array; data[].name:string; data[].alias:string; data[].code:string; data[].type:str |
| 39 | `CyhgAgFMObjPtFSmgxJaKXlfXRJPVmGM` | `bkbi` | 查询贝壳币账户详情(过时) | `POST` | `/api/ability/execute/CyhgAgFMObjPtFSmgxJaKXlfXRJPVmGM` | accountNo*:string | code:string; msg:string; data:object; data.customerId:string; data.accountNo:number; data.accountName:string; data.custN |
| 40 | `aaLxCvpOFbENTPLAQwOVebXMVRulQOGu` | `bkbi` | 获取管理员的账号列表(过时) | `POST` | `/api/ability/execute/aaLxCvpOFbENTPLAQwOVebXMVRulQOGu` | customerId*:string; customerType*:integer; subAccountTypes*:string; accountClasses*:string | code*:string; msg*:string; sign*:string; data*:object; data.personalAcctInfos:array; data.personalAcctInfos[].accountNo* |
| 42 | `XwYaFcjPwiRJGTdaPJFcldfoKqnsupdo` | `bkbi` | 贝壳币转账(过时) | `POST` | `/api/ability/execute/XwYaFcjPwiRJGTdaPJFcldfoKqnsupdo` | outTradeNo*:string; payAccountNo*:string; targetAccountNo*:string; amount*:number; title*:string; expireDate*:string | code*:string; msg*:string; sign*:string; data*:object; data.transactionNo*:string |
| 44 | `YWGGAgdRyaZkOVUMSlkonubOxxmBwtXw` | `bkbi` | 根据交易流水号查询交易详情(过时) | `POST` | `/api/ability/execute/YWGGAgdRyaZkOVUMSlkonubOxxmBwtXw` | transactionNo*:string | code:string; msg:string; sign:null; data:object; data.transactionNo:string; data.outTradeNo:string; data.requestAppId:st |
| 36 | `u_31509580_d9c22832` | `bpm` | 通过实例id获取审批记录 | `GET` | `http://api.sinan.lianjia.com/v2/luoshu-component/bpmApiServiceImpl/keProcessCommentsGet` | processInstId*:string; activeNode:boolean; callPreview*:boolean | msg*:string; feVersion*:string; code*:integer; data*:object; data.msg*:['string', 'null']; data.result*:string; data.dat |
| 37 | `u_31509580_0af1f19e` | `bpm` | BPM对指定的BO表新增记录 | `POST` | `http://api.sinan.lianjia.com/web/fe/an/luoshu-component/bpmApiServiceImpl/boCreates` | uid:string; boName*:string; recordDatas*:array; callPreview*:boolean; bindId*:string | msg:string; feVersion*:string; code*:integer; data*:object; data.msg:['string', 'null']; data.result*:string; data.data* |
| 38 | `u_31509580_baec0282` | `bpm` | 调起bpm流程 | `POST` | `http://api.sinan.lianjia.com/web/fe/an/luoshu-component/bpmApiServiceImpl/keProcessCreateStartCompleteV3` | uid*:string; boName*:string; nextParticipant*:string; vars*:object; processBusinessKey*:string; processDefId*:string; recordData*:object; re | msg*:string; feVersion*:string; code*:integer; data*:object; data.msg*:['string', 'null']; data.result*:string; data.dat |
| 54 | `u_31509580_98ad3ffa` | `bpm` | BPM通用接口调用 | `POST` | `http://api.sinan.lianjia.com/web/fe/an/luoshu-component/bpmApiServiceImpl/baseRequest` | cmd*:string; params*:string; callPreview*:string | msg*:string; feVersion*:string; code*:integer; data*:object; data.result*:string; data.success*:boolean |
| 215 | `u_26743921_31fc080b` | `buding` | 创建或更新提示词 | `POST` | `https://langfuse.ke.com/api/public/v2/prompts` | name*:string; type*:string; prompt*:string; labels:array; tags:array; config*:object; config.model*:string; config.temperature*:number; comm | id*:string; createdAt*:string; updatedAt*:string; projectId*:string; createdBy*:string; prompt*:string; name*:string; ve |
| 216 | `u_26743921_e78ff344` | `buding` | 分页获取所有提示词 | `GET` | `https://langfuse.ke.com/api/public/v2/prompts` | fields:string; limit:integer; filter*:string; cursor:string | data*:array; data[].name*:string; data[].tags*:array; data[].lastUpdatedAt*:string; data[].versions*:array; data[].label |
| 217 | `u_26743921_f9ee5c7d` | `buding` | 获取提示词详情 | `GET` | `https://langfuse.ke.com/api/public/v2/prompts/${prompt_name}` | prompt_name*:string | id*:string; createdAt*:string; updatedAt*:string; projectId*:string; createdBy*:string; prompt*:string; name*:string; ve |
| 306 | `u_31342824_10e47dfa` | `buding` | 物料查询 | `POST` | `http://i.chat.ke.com/v1/osa/search/task/material` | id:string; entity_id:string; entity_ids:array; entity_type:string; entity_name:string; material_type:string; material_format:string; topic:s | data*:object; data.list*:array; data.list[].id*:['integer', 'string']; data.list[].entity_id*:['integer', 'string']; dat |
| 150 | `u_26716662_80850cb6` | `caigou` | 根据关键词搜索商品信息 | `GET` | `http://caigou-intra.ke.com/ai/api/v1/product/productSearch` | keyword*:string; pageSize:integer | errno*:integer; errmsg*:string; data*:object; data.list*:array; data.list[].id*:integer; data.list[].supplierId*:integer |
| 413 | `u_26716662_fd9fd495` | `caigou` | 查询活动资源及价格信息 | `GET` | `http://caigou-intra.ke.com/ai/api/v1/priceLibrary/activityResourcePriceSearch` | priceName:string; code:string; pageNo*:integer; pageSize*:integer; userid*:string | data*:array; data[].resourceId*:integer; data[].resourceCode*:string; data[].plCategoryCode*:string; data[].activityNatu |
| 414 | `u_26716662_e6f123aa` | `caigou` | 查询广告资源及价格信息 | `GET` | `http://caigou-intra.ke.com/ai/api/v1/priceLibrary/adResourcePriceSearch` | priceName:string; code:string; pageNo*:integer; pageSize*:integer; userid*:string | data*:array; data[].resourceId*:integer; data[].resourceCode*:string; data[].plCategoryCode:string; data[].name*:string; |
| 694 | `u_26560957_6a7d1a84` | `cashcow` | get_salary_order_detail | `GET` | `http://i.aroute.ke.com/mercury/api/mcp/proxy/v2/sm/ps/server/mcp/salary/order/detail/v2` | userCode*:integer; settlementMonth*:integer | userCode:integer; settlementMonth:integer; contractFlag:integer; templateVersion:string; subjects:array; subjects[].node |
| 700 | `u_26560957_915e0f3c` | `cashcow` | query_base_salary | `GET` | `http://i.aroute.ke.com/mercury/api/mcp/proxy/v2/cashcow/server/mcp/baseSalary` | userCode*:number; salaryMonth*:string | code:integer; data:array; data[].salaryGroupCode:string; data[].summary:object; data[].details:array |
| 701 | `u_26560957_33bfe902` | `cashcow` | query_commission_summary | `GET` | `http://i.aroute.ke.com/mercury/api/mcp/proxy/v2/plutus/server/mcp/delay/commissionShow/v1/search` | settlementMonth*:string; userCode*:integer | code:integer; data:array; data[].allUnpaid:string; data[].currentUnpaid:string; data[].settlementMonth:string; data[].us |
| 702 | `u_26560957_5c54600b` | `cashcow` | query_commission_paid | `GET` | `http://i.aroute.ke.com/mercury/api/mcp/proxy/v2/plutus/server/mcp/delay/commissionDetail/v1/paidSearch` | userCode*:integer; settlementMonth*:string; settlementMonthEnd:string; settlementMonthStart:string; performanceMonthEnd:string; performanceM | code:integer; data:array; data[].businessCode:string; data[].commissionMoney:string; data[].contractCode:string; data[]. |
| 837 | `u_29403006_3bd8486b` | `cdaunpingtai` | 学校周边小区获取 | `GET` | `http://i.map-service.ke.com/api/search/schoolCommunityList` | cityId*:integer; schoolId*:integer; page*:integer; pagesize*:integer; from*:string | （未定义） |
| 739 | `u_31441249_d906d12b` | `design-anything` | 查询一页纸基础信息 | `POST` | `http://preview-design-anything.ke.com/api/aicube/one-page/basic/query` | gbCode*:string; pageCode*:string | code*:integer; message*:string; data*:object; data.pageCode*:string; data.status*:integer; data.title*:string; data.uplo |
| 740 | `u_31441249_ffb6a266` | `design-anything` | 查询一页纸户型点评 | `POST` | `http://preview-design-anything.ke.com/api/aicube/one-page/house-review/query` | pageCode*:string | code*:integer; message*:string; data*:object; data.originalFrameImageUrl*:string; data.frameProblem*:string; data.frameS |
| 741 | `u_31441249_c6dd35bd` | `design-anything` | 查询一页纸平面方案 | `POST` | `http://preview-design-anything.ke.com/api/aicube/one-page/layout-plans/query` | pageCode*:string | code*:integer; message*:string; data*:object; data.schemeGroups*:array; data.schemeGroups[].planCode*:string; data.schem |
| 742 | `u_31441249_0152c20c` | `design-anything` | 查询一页纸效果方案V2 | `GET` | `http://preview-design-anything.ke.com/api/onePage/queryDesignEffectV2` | pageCode*:string | code*:integer; message*:string; data*:array; success*:boolean |
| 219 | `u_30954788_974a9935` | `fengkong` | 【风声-红绿灯】个人数据权限查询 | `GET` | `http://public-risk-control-home.ke.com/rgl/open/userPerm` | ucid*:string | raw_response*:string; field_description:string |
| 286 | `u_30954788_f25d7cce` | `fengkong` | 【策略平台】规则引擎-决策流检测接口 ★专家绑定 | `POST` | `http://riskplatform-rule-batch-process.ke.com/risk/platform/v2/realTime/riskControl` | eventCode:string; dataSourceCode*:string; businessType*:string; requestData*:object; requestData.ucid*:string; requestData.f1*:string; uuid* | （未定义） |
| 354 | `u_29153406_f09e8971` | `fengkong` | 【太公平台】任务录音信息获取 | `GET` | `http://pc-service.taigong.ke.com/api/v1/open/task/detail` | taskCode*:string; taskTargetType*:string | code*:integer; message*:string; errno*:integer; error*:string; data*:object; data.sceneType*:string; data.templateName*: |
| 652 | `u_30778741_2271033d` | `fengkong` | 【内容风控】文本识别接口 | `POST` | `https://sensitive-word-match.ke.com/risk/manager/sensitive/match/v3` | requestId*:string; text*:string; tenantCode*:string; projectCode*:string; serviceId*:string | degrade*:boolean; code*:integer; message*:string; data*:['object', 'null']; data.requestId*:string; data.finalSuggestion |
| 599 | `u_31717296_7433e885` | `finance_compliance` | 获取审核耗时指标卡 | `GET` | `https://fssc-time-platform.ke.com/api/v1/audit-time/summary` | startTime:string; endTime:string; billType:string; bizCategory:string; bizSubCategory:string; auditNodeType:string; sourceSystem:string; ope | code:integer; message:string; data:object; data.totalCount:integer; data.aiCount:integer; data.humanCount:integer; data. |
| 600 | `u_31717296_89799041` | `finance_compliance` | 看板主视图：按单据类型对比 AI / 人工 | `GET` | `https://fssc-time-platform.ke.com/api/v1/audit-time/bill-type-node-stats` | startTime:string; endTime:string; billType:string; bizCategory:string; bizSubCategory:string; auditNodeType:string | code:integer; message:string; data:array; data[].billType:string; data[].auditNodeType:string; data[].totalCount:integer |
| 601 | `u_31717296_58ec6ea8` | `finance_compliance` | 按单据类型+节点的配对对比 | `GET` | `https://fssc-time-platform.ke.com/api/v1/audit-time/bill-type-pair-stats` | startTime:string; endTime:string; billType:string; bizCategory:string; bizSubCategory:string; auditNodeType:string | code:integer; message:string; data:array; data[].billType:string; data[].auditNodeType:string; data[].pairCount:integer; |
| 602 | `u_31717296_a939a5e7` | `finance_compliance` | 获取每日AI与人工耗时趋势 | `GET` | `https://fssc-time-platform.ke.com/api/v1/audit-time/daily-trend` | startTime:string; endTime:string; billType:string; bizCategory:string; bizSubCategory:string; auditNodeType:string; sourceSystem:string; ope | code:integer; message:string; data:array; data[].day:string; data[].aiCount:integer; data[].humanCount:integer; data[].a |
| 107 | `u_20189583_bbd6ccaf` | `gongdanQA` | 工单时间轴 | `GET` | `http://api.sinan.lianjia.com/v2/qc/ticketReq/getCrmTimerShaftList` | ticketId*:integer; project*:string; order:boolean; ucId*:integer | msg*:string; feVersion*:string; code*:integer; data*:array; data[].name*:string; data[].time*:string; data[].fields*:arr |
| 108 | `u_31282463_0d649f12` | `gongdanQA` | 查询一级目录 | `GET` | `http://api.sinan.lianjia.com/fe/an/knowledge/relationTreeOpenApiServiceImpl/getSubTreeList` | ucid*:string; level*:string; type*:string | msg*:string; feVersion*:string; code*:integer; data*:array; data[].nodeName*:string; data[].city*:['string', 'null']; da |
| 109 | `u_31282463_76862b08` | `gongdanQA` | 查询子级目录 | `GET` | `http://api.sinan.lianjia.com/fe/an/knowledge/relationalServiceImpl/getSubgradeRelationalTreeListForB` | type*:string; level*:string; fatherId*:string | msg*:string; feVersion*:string; code*:integer; data*:array; data[].nodeName*:string; data[].city*:array; data[].city[].v |
| 141 | `u_20189583_f186be3b` | `gongdanQA` | 知识库更新 | `POST` | `http://api.sinan.lianjia.com/fe/an/knowledge/knowledgeServiceImpl/addKnowledge` | workGroup*:string; level*:string; applicableBrand[0]*:string; id*:string; title*:string; applicableCity[0]*:string; knowledgeType*:string; a | msg*:string; feVersion*:string; code*:integer; data*:string |
| 288 | `u_29401656_06d1bf2f` | `hanbao` | 智能问答 ★专家绑定 | `POST` | `http://dwh-chatbi.api.ke.com/chat/completion/moma` | query*:string; sessionId*:string; extra*:object; extra.userCode*:string; extra.appKey*:string; intent*:string | success*:boolean; code*:integer; data*:object; data.sessionId*:string; data.requestId*:string; data.queryMsgId*:integer; |
| 428 | `u_29401656_ed4f0603` | `hanbao` | 快速取数 ★专家绑定 | `POST` | `http://dwh-chatbi.api.ke.com/chat/completion/moma` | query*:string; sessionId*:string; extra*:object; extra.userCode*:string; extra.appKey*:string; intent*:string | success*:boolean; code*:integer; data*:object; data.sessionId*:string; data.requestId*:string; data.queryMsgId*:integer; |
| 696 | `u_26709834_c3f7d779` | `hegui` | RTD诉讼全量台账 | `POST` | `https://enlawten.ke.com/openapi/moma/rtd/litigation-dataset` | pageNum*:integer; pageSize*:integer | pageNum*:integer; pageSize*:integer; totalCount*:integer; fields*:array; fields[].key*:string; fields[].label*:string; f |
| 347 | `u_31409153_a90c98fd` | `huijuyunguanjia` | 线索找维护人日志查询 ★专家绑定 | `GET` | `http://api.cloud.keeper.lease.ke.com/cloudHouseKeeper/clue/findLog` | （无显式入参） | errno*:integer; error*:string; data*:['string', 'null'] |
| 426 | `u_30821272_ac7a657d` | `huijuyunguanjia` | 根据房源编码查询线索id ★专家绑定 | `GET` | `http://api.cloud.keeper.lease.ke.com/cloudHouseKeeper/clue/getClueId` | （无显式入参） | errno*:integer; error*:string; data*:integer; traceId*:string; brand*:['null', 'string'] |
| 442 | `u_30821272_34f4191b` | `huijuyunguanjia` | 批量提交店东任务 | `POST` | `http://api.huiju.house.octopus.ke.com/storeOwner/clue/batchSubmit` | clues*:array; clues[].cityCode:string; clues[].cityName:string; clues[].channel:integer; clues[].delCode:string; clues[].standardHouseId:int | errno*:integer; error*:string; data*:object; data.batchNo*:string; data.total*:integer; data.ids*:array; traceId*:string |
| 494 | `u_30821272_399b7dc7` | `huijuyunguanjia` | 店东线索任务列表查询 ★专家绑定 | `GET` | `http://api.huiju.house.octopus.ke.com/storeOwner/clue/batch/list` | pageNo*:integer; pageSize*:integer; standardHouseId*:string; delCode*:integer; storeCode*:string; startTime*:string; endTime*:string | errno*:integer; error*:string; data*:object; data.pageSize*:integer; data.pageNo*:integer; data.list*:array; data.list[] |
| 819 | `u_31310248_1e243a8b` | `huijuzuwu` | 查询房源管控现状 | `GET` | `http://api.quality.core.huiju.ke.com/test/queryLabelMapping` | houseCode*:string; x-beike-ucid:string | errno*:string; errmsg*:string; data*:object; data.code*:integer; data.message*:string; data.data*:object; data.data.hous |
| 679 | `u_31535748_ac345a3c` | `iot` | 工地详情 | `GET` | `http://i.utopia-scs-saas.home.ke.com/construction/detail` | orderId*:string | code*:integer; message*:string; data*:object; data.orderId*:string; data.address*:string; data.status*:string; data.orde |
| 685 | `u_31535748_fbb6a2b2` | `iot` | 工地列表 | `POST` | `http://i.utopia-scs-saas.home.ke.com/construction/es/search` | address:string; orderStatus:integer; head:string; orgCode:string; cameraStatusCode:integer; cameraBindingStatusCodeList:array; cameraNum:arr | code*:integer; message*:string; data*:object; data.currentPage*:integer; data.pageSize*:integer; data.total*:integer; da |
| 124 | `u_30998188_4dd6b234` | `jioayi_center` | ASR工作流接口 | `POST` | `http://service-nts-aigc.ke.com/v1/workflows/run` | inputs*:object; inputs.s3Key*:string; inputs.bucket*:string; response_mode*:string; user*:string | code*:string; message*:string; status*:integer |
| 126 | `u_26684578_543dc070` | `jioayi_center` | 签约中心签约室查询接口 | `GET` | `http://api.signcenter.ke.com/appoint/api/moma/sign-room/available/list` | placeCode*:string | errno:integer; errmsg:string; data:array; data[].placeCode*:string; data[].placeName:string; data[].roomCode*:string; da |
| 128 | `u_30998188_d0c03b04` | `jioayi_center` | 签约服务报告回调接口 | `POST` | `http://dispatch.signcenter.ke.com/api/skill/callback` | orderCode*:string; skillResult*:string; skillType*:string | code*:integer; msg*:string |
| 287 | `u_30998188_bafe893a` | `jioayi_center` | 根据交易单号查询待办信息 ★专家绑定 | `GET` | `http://sign-trade-ai-service.ke.com/cli/data/process` | businessCode*:string | code*:integer; msg*:string; data*:object; data.currentTodo*:string; data.lifecycle*:array; data.lifecycle[].nodeName*:st |
| 706 | `u_26500714_7f0d0dcc` | `jtpzswx` | 带看客户画像及偏好 | `POST` | `http://data.label.api.ke.com/api/v3/capi/query/2129` | id*:string; uidType*:integer; labelList*:array; appNameList*:array | errno*:string; errmsg*:string; data*:object; data.30006:string; data.30022:string; data.30024:string; data.30181:string; |
| 818 | `u_26500714_920af7d0` | `jtpzswx` | 看房客户后续行为 | `POST` | `http://data.label.api.ke.com/api/v3/capi/query/2141` | id*:string; uidType*:integer; labelList*:array; appNameList*:array | errno:string; errmsg:string; data:object; data.30220:string; success:boolean; ext:object; permit:null; total:null; pageS |
| 833 | `u_30924314_24cc298e` | `jtpzswx` | 有迹壳寻公众号发送/撤回 | `POST` | `https://pinzhi-ai.ke.com/api/open/public-account/message` | action*:string; to_ucids*:array; msg_type*:string; title*:string; content*:string; cover_url*:string; url:string; mode:integer; biz_no:strin | code:integer; msg:string; errno:string; errmsg:string; data:['object', 'null']; data.action:string; data.request_id:stri |
| 838 | `u_26500714_48301b32` | `jtpzswx` | 业主服务报告-房源30天带看客户 | `POST` | `http://i.data.api.lianjia.com/v2/meta/daikan/queryUcids` | housedel_id*:string | errno*:string; errmsg*:string; data*:object; data.list*:array; data.list[].cust_ucid*:string; data.list[].custdel_id*:st |
| 158 | `u_31584684_2065baf7` | `kang_zuo` | 项目列表分页 | `POST` | `https://zhanting.ke.com/platform/openapi/moma/project/page` | id:integer; page*:integer; size*:integer; projectNumber:string; storeNumber:string | errorCode*:integer; errorMessage*:string; data*:object; data.navigatepageNums:array; data.startRow:integer; data.hasNext |
| 164 | `u_20165182_0a737e46` | `kang_zuo` | 项目详情 | `POST` | `https://zhanting.ke.com/platform/openapi/moma/project/detail` | projectId*:integer | errorCode*:integer; errorMessage*:string; data*:null |
| 268 | `u_31584684_60f7409a` | `kang_zuo` | 项目应用记录分页 | `POST` | `https://zhanting.ke.com/platform/openapi/moma/projectAppInstanceData/list` | projectId*:integer; page*:integer; size*:integer | errorCode*:integer; errorMessage*:string; data*:object; data.navigatepageNums:array; data.startRow:integer; data.hasNext |
| 269 | `u_31584684_efc8a19e` | `kang_zuo` | 当前生效排期（V2 数据模型） | `POST` | `https://zhanting.ke.com/platform/openapi/moma/ganttChart/current` | projectId*:integer | errorCode*:integer; errorMessage*:string; data*:object; data.deviationSummary:['object', 'null']; data.stages*:array; da |
| 147 | `u_30716629_08f6587e` | `lft` | 存管衍生卡办卡查询接口 | `POST` | `https://api-inc.ehomepay.com.cn/escrow-card/api/apply-card/query` | phone:string; certNum:string; userId:string; id:string; orderId:string | code*:string; info*:string; data*:array; data[].id:['integer', 'null']; data[].orderId:['string', 'null']; data[].brnNam |
| 151 | `u_30977930_55a34527` | `lft` | 实名认证注销校验 | `GET` | `http://api-inc.ehomepay.com.cn/ewallet/v1/assistant/getUserUnderway` | phone*:string | code*:integer; info*:string; data*:object; data.walletBalance*:number; data.tradingOrderNum*:integer; data.failReason*:s |
| 156 | `u_30977930_a7e802c3` | `lft` | 实名认证查询（UCS） | `POST` | `http://api-inc.ehomepay.com.cn/aggregateQuery/agent/ucs_queryUserAuthByPhone` | phone*:string | code*:string; info*:string; data*:object; data.userList*:array; data.userList[].userId*:integer; data.userList[].partner |
| 162 | `u_30716629_23e62aa9` | `lft` | 数据查询请求接口 ★专家绑定 | `POST` | `http://vastlens-mcp-server.lft-test1.ttb.test.ke.com/api/query/v1` | flowId*:string; ucid:string; sql:string; clusterId:string; engine:string; syncFlag:boolean; fileType:integer | success*:boolean; data:['object', 'null']; data.agentCode:string; data.tables:array; data.flowId:string; data.syncFlag:s |
| 284 | `u_29138508_f0651863` | `lft-aiagent-platform-gateway` | 分账合同查询 | `POST` | `https://lft-aiagent-platform-gateway.ke.com/openapi/moma/capabilities/merchant.profitshare.data/invoke` | queryParam*:string | result:string |
| 337 | `u_29138508_6c347e18` | `lft-aiagent-platform-gateway` | 手续费对账单查询-HZ | `POST` | `https://lft-aiagent-platform-gateway.ke.com/openapi/moma/capabilities/bill.raw-csp-fee-bill-da.query.hz/invoke` | currentPageSize*:integer; list:array; list[].businessLine:string; list[].contractNo:string; list[].deductFeeTime:string; list[].feeMerchantN | currentPageSize*:integer; list:array; list[].businessLine:string; list[].chargeAmount:number; list[].chargeType:string;  |
| 582 | `u_29138508_11c30bd1` | `lft-aiagent-platform-gateway` | 查询wiki页面列表 ★专家绑定 | `POST` | `https://lft-aiagent-platform-gateway.ke.com/openapi/moma/capabilities/wiki.page.list/invoke` | kbId*:string; keyword:string; page:integer; pageSize:integer; pageType:string; tag:string; view:string | hasMore*:boolean; kbId:string; nextPage:integer; page*:integer; pageSize*:integer; records:array; records[].contentChars |
| 583 | `u_29138508_d0947648` | `lft-aiagent-platform-gateway` | 查询Wiki页面详情 ★专家绑定 | `POST` | `https://lft-aiagent-platform-gateway.ke.com/openapi/moma/capabilities/wiki.knowledge.get/invoke` | cursor:string; maxChars:integer; resourceRef:string | complete*:boolean; content:string; contentUnavailableReason:string; hasMore*:boolean; media:array; media[].actions:array |
| 53 | `u_30771843_fa3acb46` | `lifangtongfenzhang` | 查询合同代充金额 | `GET` | `https://api-inc.ehomepay.com.cn/share-profits/api/standard/balance/queryByContractNo` | contractNo*:string | code*:string; info*:string; data*:object; data.contractNo*:string; data.rechargeList*:array; data.rechargeList[].merchan |
| 24 | `GXnGRdnEQxqRnbopnUbrGiykabBhMWXr` | `moma` | 获取UC全量城市列表 ★专家绑定 | `GET` | `（网关内置）` | （无显式入参） | code*:integer; data*:array; data[].cityCode:string; data[].name:string; data[].postCode:string; data[].shortname:string |
| 51 | `u_20165182_a8c45b2e` | `moma` | 高德结构化地址编码 ★专家绑定 | `GET` | `http://amap-proxy.ke.com/amap-api/v3/geocode/geo` | address*:string; city:string | status*:string; info*:string; infocode*:string; count*:string; geocodes*:array; geocodes[].formatted_address*:string; ge |
| 118 | `u_20129746_a6f731aa` | `moma` | 根据用户系统号获取人员信息 ★专家绑定 | `GET` | `http://i.aroute.ke.com/uc/ehr/user/batch` | usercodes:string; ids:string | code*:integer; data*:array; data[].id*:integer; data[].usercode*:string; data[].name*:string; data[].avatar*:string; dat |
| 656 | `u_30759234_dc082807` | `moma` | 高德驾车路径规划 ★专家绑定 | `GET` | `http://amap-proxy.ke.com/amap-api/v3/direction/driving` | origin*:string; destination*:string; extensions*:string | status:string; info:string; infocode:string; count:string; route:object; route.origin:string; route.destination:string;  |
| 659 | `u_30759234_d0c8e666` | `moma` | 高德骑行路径规划 ★专家绑定 | `GET` | `http://amap-proxy.ke.com/amap-api/v4/direction/bicycling` | origin*:string; destination*:string | data:object; errcode:number; errdetail:null; errmsg:string; ext:null |
| 660 | `u_30759234_2aef70e6` | `moma` | 高德步行路径规划 ★专家绑定 | `GET` | `http://amap-proxy.ke.com/amap-api/v3/direction/walking` | origin*:string; destination*:string | status:string; info:string; infocode:string; count:string; route:object |
| 663 | `u_30759234_7fba2202` | `moma` | 高德逆地理编码 ★专家绑定 | `GET` | `http://amap-proxy.ke.com/amap-api/v3/geocode/regeo` | location*:string; extensions:string | status:string; regeocode:object; info:string; infocode:string |
| 665 | `u_30759234_4110ddfe` | `moma` | 高德行政区域查询 ★专家绑定 | `GET` | `http://amap-proxy.ke.com/amap-api/v3/config/district` | keywords:string; subdistrict:integer | status:string; info:string; infocode:string; count:string; suggestion:object; districts:array |
| 671 | `u_30759234_7b806f9a` | `moma` | 高德ID查询 ★专家绑定 | `GET` | `http://amap-proxy.ke.com/amap-api/v3/place/detail` | id*:string | status:string; info:string; infocode:string; count:string; pois:array |
| 94 | `u_31208084_463d8264` | `moma-email` | （测试中勿申请）发送邮件 | `POST` | `http://message.ke.com/mail/send` | from*:string; password*:string; to*:array; cc:array; subject*:string; body*:string; attach:object; nick:string | errno*:integer; error*:string; request_id*:string |
| 187 | `u_31208084_cdaf9195` | `moma-email` | 查询干部身份（体检） | `POST` | `http://api.sinan.lianjia.com/api/v1/ls/KhXqoFjaObpFQSgWPmhFFAckKRHGgSjk/getCadreStatusRank` | cadreUserCode*:string | code; msg; data |
| 196 | `u_31208084_ef71ce7c` | `moma-email` | 查询体检门店列表（体检） | `POST` | `http://api.sinan.lianjia.com/web/fe/an/luoshuBizModel/thirdPartySupplierServiceImpl/getStoreList` | dto*:object; dto.supplierCode*:string; dto.cityCode*:string; dto.packageCode*:string; dto.itemCodes:string; dto.keyword:string; dto.longitud | code; msg; data |
| 209 | `u_31208084_4bed488d` | `moma-email` | 查询体检门店排期（体检） | `POST` | `http://api.sinan.lianjia.com/web/fe/an/luoshuBizModel/thirdPartySupplierServiceImpl/getStoreSchedules` | dto*:object; dto.supplierCode*:string; dto.shopId*:string; dto.packageCode*:string; dto.itemCodes:string; dto.itemNames:string; dto.beginDat | code*:['integer', 'string']; msg:string; data*:array; data[].appointmentDay*:string; data[].isFull*:['integer', 'string' |
| 787 | `u_31009478_c3ff6288` | `moma-footprint-data` | 搜索小区 | `GET` | `https://mr-saas.ke.com/api/Resblock/clientSearch` | cityId*:string; key*:string; size*:string | logId*:string; code*:integer; msg*:string; data*:array; data[].resblockId*:['integer', 'null']; data[].projectName*:['st |
| 788 | `u_31009478_91015e0e` | `moma-footprint-data` | 楼盘基本信息 | `GET` | `https://mr-saas.ke.com/api/Resblock/resblockInfo` | projectName*:string | errno*:integer; errmsg*:string; traceId*:string; data*:object; data.projectName*:string; data.resblockId*:string; data.r |
| 789 | `u_31009478_80683c5a` | `moma-footprint-data` | 模型及日照资源清单 | `GET` | `https://mr-saas.ke.com/api/ue/project/structure/detail` | type*:string; projectName*:string | errno*:integer; errmsg*:string; traceId*:string; data*:object; data.sceneConfig*:object; data.sceneConfig.alpha*:number; |
| 845 | `u_31009478_461fe5fb` | `moma-internal` | 工具权限开通 | `POST` | `http://i-moma.ke.com/api/public/moma-tool-hub-registration/grant-by-kits` | ucid*:string; kit_names*:array | errno*:integer; errmsg*:string; data*:object; data.ucid*:string; data.results*:array; data.results[].tool_id*:integer; d |
| 331 | `u_26643073_78c3cf8d` | `moma-pm` | 通过经纪人组织找对应的带店CA ★专家绑定 | `POST` | `http://invoke.flow-forge.ke.com/api/invoke/dag_985682eb-a15f-4bca-a7b6-9aa887592c21` | ucids*:string; orgCodes*:string; orgType*:string; x_api_key*:string | run_id*:string; status*:string; output*:object; output.status*:integer; output.body*:object; output.body.code*:integer;  |
| 348 | `u_31201081_51b83391` | `moma-pm` | 查询城市code ★专家绑定 | `GET` | `http://api.sinan.lianjia.com/api/form-plat/formComponentWebServiceImpl/getConfigMapByType` | （无显式入参） | msg*:string; feVersion*:string; code*:integer; data*:array; data[].value*:string; data[].key*:string |
| 355 | `u_26643073_a25edcbc` | `moma-pm` | 查询房源小区及维护人角色 ★专家绑定 | `POST` | `http://invoke.flow-forge.ke.com/api/invoke/dag_fb2a798f-b039-4ef0-84fe-db527b12c625` | houseNo*:string; x_api_key*:string | run_id*:string; status*:string; output*:object; output.status*:integer; output.body*:object; output.body.code*:integer;  |
| 410 | `u_31507082_f01721d7` | `moma-pm` | 查询门店字典并关联 ★专家绑定 | `GET` | `http://api.sinan.lianjia.com/api/v1/ls/myymwVgJNHlvkHcWFrwsRPDMgyEqILvo/queryStoreDictionaryAndAssociate` | cityCode*:string; shopName*:string | code*:integer; msg*:string; data*:object; data.options*:array; data.options[].address*:string; data.options[].latitude*: |
| 429 | `u_31201081_a2879050` | `moma-pm` | 人员分页模糊查询 ★专家绑定 | `GET` | `http://i.aroute.ke.com/uc/sug/userPage` | query*:string; orgCodes*:string; pageNo*:integer; pageSize*:integer | code*:integer; data*:object; data.maxPageIndexNumber*:integer; data.pageNumberList*:array; data.totalCount*:integer; dat |
| 501 | `u_31391543_78b1031e` | `moma-pm` | 根据房源编号获取房源 ★专家绑定 | `POST` | `http://invoke.flow-forge.ke.com/api/invoke/dag_19372ac9-518c-46fb-a698-af3eb4e2ed8d` | houseNo*:string | run_id*:string; status*:string; output*:object; output.status*:integer; output.body*:object; output.body.code*:integer;  |
| 539 | `u_31391543_017f1aba` | `moma-pm` | 根据组织编码获取组织详情 ★专家绑定 | `GET` | `http://i.aroute.ke.com/uc/ehr/org` | orgCode*:string | code*:integer; data*:object; data.id*:integer; data.orgCode*:string; data.orgType*:integer; data.shortName*:string; data |
| 549 | `u_31391543_3d7e473a` | `moma-pm` | 根据房源编码查询房源信息-ff ★专家绑定 | `POST` | `http://invoke.flow-forge.ke.com/api/invoke/dag_e1502c2d-24ee-480c-9e39-b64a0c468d4d` | houseNo*:string | run_id*:string; status*:string; output*:object; output.status*:integer; output.body*:object; output.body.code*:integer;  |
| 558 | `u_31507082_8a6d8005` | `moma-pm` | 直营门店获取下级子组织 ★专家绑定 | `GET` | `http://api.sinan.lianjia.com/api/v1/ls/myymwVgJNHlvkHcWFrwsRPDMgyEqILvo/zymdhqxjzzzycsbm` | cityCode*:string; orgCode*:string | code*:integer; msg*:string; data*:object; data.options*:object; data.options.options*:array; instanceId*:integer |
| 559 | `u_31507082_89e5da27` | `moma-pm` | 直营门店获取所属大区 ★专家绑定 | `GET` | `http://api.sinan.lianjia.com/api/v1/ls/myymwVgJNHlvkHcWFrwsRPDMgyEqILvo/zymdhqssdq` | lastOrgName*:string; orgCode*:string | code*:integer; msg*:string; data*:object; data.options*:object; data.options.options*:array; data.options.options[].labe |
| 446 | `u_28795083_2fb81843` | `moma-火山` | 火山(AIT)_拉起真人认证 H5 | `POST` | `https://ark.cn-beijing.volcengineapi.com/` | CallbackURL*:string; ProjectName*:string | （未定义） |
| 448 | `u_28795083_8380371f` | `moma-火山` | 火山(AIT)_获取真人 Asset Group ID | `POST` | `https://ark.cn-beijing.volcengineapi.com/` | BytedToken*:string; ProjectName*:string | （未定义） |
| 449 | `u_28795083_adc18180` | `moma-火山` | 火山(AIT)_素材资源上传资产库 | `POST` | `https://ark.cn-beijing.volcengineapi.com/` | GroupId*:string; URL*:string; Name*:string; AssetType*:string; ProjectName*:string | （未定义） |
| 465 | `u_28795083_d6b24a2d` | `moma-火山` | 火山(AIT)_查询上传素材资产状态 | `POST` | `https://ark.cn-beijing.volcengineapi.com/` | ProjectName:string; Id*:string | （未定义） |
| 841 | `u_23110596_327cdad5` | `panfangxitong` | 查询资管续约任务完成情况 | `GET` | `http://prod-hj-rent-search-strategy.bke.com/api/v1/inventory/renewal/statistics/department-summary` | cityCode*:string; dabuCode*:string | code*:integer; message*:string; data*:['object', 'null']; data.cityCode*:string; data.bizDate*:string; data.renewalCycle |
| 218 | `u_31487865_6878945f` | `shandian-platform` | 查询工单 | `GET` | `http://api.sinan.lianjia.com/v2/qc/ticket/getTicketDetailData` | ticketId*:integer; project*:string | msg*:string; feVersion*:string; code*:integer; data*:object; data.processedUcid*:string; data.sopStartTime*:string; data |
| 229 | `u_31487865_382832cd` | `shandian-platform` | 通话ID转文本 | `GET` | `http://api.sinan.lianjia.com/api/v1/ls/kSlYJZeZRRlyaEsDSPbMsrMrUYmskKsi/getCallText` | callId*:string; type*:string | code*:integer; msg*:string; data*:object; data.callContent*:string; instanceId*:integer |
| 289 | `u_31487865_1eba867a` | `shandian-platform` | 获取IM记录（LLM） | `GET` | `https://sinan-agent-server.ke.com/api/langfuse/sessions/${id}` | id:string | data*:array; data[].createdAt*:string; data[].environment*:string; data[].id*:string; data[].projectId*:string; meta*:ob |
| 312 | `u_31487865_88ff66d7` | `shandian-platform` | 知识库接口-新 ★专家绑定 | `GET` | `http://sinan-im.ke.com/ai/helper/searchKnowledgeWithRerank` | rerankModel*:string; workGroup*:string; query*:string; ucid*:string | code*:integer; msg*:['string', 'null']; data*:object; data.query:['string', 'null']; data.queryId*:string; data.msgType* |
| 173 | `u_29153459_c6b04559` | `shengxz_house` | 查询房源基本信息 ★专家绑定 | `GET` | `http://api.trusteeship.house.lianjia.com/trusteeship/open/data/queryHouseBasicInfo` | bizCode*:integer | errno:integer; error:string; data:object; data.delCode:integer; data.cellCode:integer; data.houseDelCode:integer; data.c |
| 174 | `u_29153459_890589e4` | `shengxz_house` | 查询在管房源 ★专家绑定 | `GET` | `http://api.trusteeship.house.lianjia.com/trusteeship/open/data/queryManagedHouseList` | ucId*:integer | errno:integer; error:string; data:array; data[].bizCode:integer; data[].cellStatus:integer; data[].titleImage:string; da |
| 189 | `u_31047425_8fdfb0a3` | `shengxz_house` | 查询跟进信息 ★专家绑定 | `GET` | `http://api.trusteeship.house.lianjia.com/trusteeship/open/data/queryFollow` | bizCode*:integer | errno*:integer; error*:['string', 'null']; data*:array; data[].voiceInfo*:object; data[].voiceInfo.voiceUrl*:string; dat |
| 190 | `u_31047425_b36ca6fe` | `shengxz_house` | 查询带看数据 ★专家绑定 | `GET` | `http://api.trusteeship.house.lianjia.com/trusteeship/open/data/queryTakeLook` | bizCode*:integer | errno*:integer; error*:['string', 'null']; data*:array; data[].bizCode*:['string', 'null']; data[].delCode*:integer; dat |
| 357 | `u_29153459_094fa8ed` | `shengxz_house` | 查询房源地址信息 ★专家绑定 | `GET` | `http://api.trusteeship.house.lianjia.com/trusteeship/open/data/queryHouseAddressInfo` | bizCode*:integer | errno:integer; error:string; data:object; data.delCode:integer; data.cellCode:integer; data.houseDelCode:integer; data.c |
| 16 | `zpxiDNfKjymJjDdOdxnbdijzewuQLuiR` | `sinan` | 根据通话id获取IM聊天记录 | `GET` | `/api/ability/execute/zpxiDNfKjymJjDdOdxnbdijzewuQLuiR` | callId*:string; businessType*:string | code*:integer; data*:object; data.mediaList*:array; data.replyList*:array |
| 117 | `u_29354851_63bd50f5` | `sinan` | 二手客源工单详情 | `GET` | `http://api.sinan.lianjia.com/v2/qc/ticketReq/getTicketDetail` | project*:string; ticketId*:string; formType*:string; source*:string | msg*:string; feVersion*:string; code*:integer; data*:object; data.customerFollow*; data.cookroomAmount; data.clueType; d |
| 132 | `u_29354851_a671f248` | `sinan` | 租务火灾电气排查工单详情 | `GET` | `http://api.sinan.lianjia.com/v2/qc/ticketReq/getTicketDetail` | project*:string; ticketId*:string; formType*:string; source*:string | msg*:string; feVersion*:string; code*:integer; data*:object; data.processedUcid; data.ResultReason; data.contractType; d |
| 257 | `u_29379019_beb6763d` | `sinan` | 查询贝壳组织 ★专家绑定 | `GET` | `http://api.sinan.lianjia.com/web/fe/application-manage/appsGroupRuleServiceImpl/getAuthRuleTreeByType` | type*:string; parentOrgCode*:string | msg*:string; feVersion*:string; code*:integer; data*:object; data.options*:array; data.options[].label*:string; data.opt |
| 159 | `u_31009478_f75eccc9` | `space-api` | space空间操作 | `POST` | `http://falcon.ke.com/kespace/space/dispatch` | action*:string; space_type:string; space_id:string; file_id:string; folder_name:string; parent_id:string; query:object; content_base64:strin | code*:integer; data*:object; data.id*:string; data.title*:string; data.description*:string; data.owner*:string; data.use |
| 160 | `u_31009478_3cea6eaf` | `space-api` | sapce文件上传 | `POST` | `http://falcon.ke.com/kespace/space/upload` | space_id*:string; files*:string; relative_paths*:string; trigger_parse*:boolean | code*:integer; data*:object; data.total*:integer; data.success_count*:integer; data.failure_count*:integer; data.results |
| 106 | `u_31009478_2b0e9438` | `supbase-skill-api` | 应用数据操作 | `POST` | `https://moma-supabase-gw.ke.com/supabase-volc-skill-api/invoke` | chat_id*:string; table_name:string; rpc_name:string; storage:object; storage.action:string; storage.bucket:string; storage.path:string; stor | code:number; data |
| 148 | `u_31009478_b14db08d` | `supbase-skill-api` | 应用文件上传 | `POST` | `https://moma-supabase-gw.ke.com/supabase-volc-skill-api/invoke/upload` | chat_id*:string; bucket*:string; path*:string; file*:string | detail*:string |
| 593 | `u_31473871_8ecfa1b6` | `talk-heart` | 按员工系统号实时获取中台组织信息 ★专家绑定 | `POST` | `http://i.aroute.ke.com/talk/heart/risk/personnel/organization` | userCode*:string | （未定义） |
| 629 | `u_31473871_5903c4e6` | `talk-heart` | 获取风险人员名单 | `POST` | `http://i.aroute.ke.com/talk/heart/risk/personnel/list` | id:integer; userCode:string; name:string; orgCode:string; orgName:string; updaterName:string; updaterUserCode:integer; status:integer; updat | （未定义） |
| 630 | `u_31473871_48a86f81` | `talk-heart` | 新增风险人员信息 | `POST` | `http://i.aroute.ke.com/talk/heart/risk/personnel/create` | loginUcid*:string; personList*:array; personList[].userCode*:string; personList[].name*:string; personList[].status*:integer | code*:integer; message*:string; data*:integer |
| 644 | `u_31473871_6311058b` | `talk-heart` | 修改风险人员信息 | `POST` | `http://i.aroute.ke.com/talk/heart/risk/personnel/update` | personList*:array; personList[].id:integer; personList[].userCode:string; personList[].name:string; personList[].status:integer | code*:integer; message*:string; data*:integer |
| 835 | `u_26765932_ebce3a75` | `tax-platform` | 税务开票申请按业务编码查询（Aroute） | `POST` | `http://i.aroute.ke.com/tax/platform/server/v1/api/apply/detail` | invoiceSource*:integer; orderNo*:string | code*:integer; message:['string', 'null']; data:['object', 'null']; data.apply:['object', 'null']; data.apply.applyNo:st |
| 840 | `u_26765932_0daf1b4b` | `tax-platform` | 税务申请详情查询（用户登录） | `GET` | `http://i.aroute.ke.com/tax/platform/server/v1/apply/${id}` | id*:integer | apply:object; apply.id:integer; apply.applyNo:string; apply.orderNo:string; apply.billingState:integer; apply.billingSta |
| 72 | `u_31009478_2555eff8` | `wx-service` | （测试中勿申请）企微机器人消息 | `POST` | `https://qyapi.weixin.qq.com/cgi-bin/webhook/send` | msgtype*:string; text*:object; text.content*:string | errcode*:integer; errmsg*:string |
| 119 | `u_31447763_4900029f` | `xingyun-force-lavanna-lj` | 生成就餐扫码二维码 | `POST` | `http://lavanna-lj.intra.ke.com/meal/qcode` | ucid*:string | code*:integer; msg*:string; result*:string |
| 408 | `u_29198056_51456456` | `xinquanxian` | 查询人的权限 ★专家绑定 | `GET` | `http://api.permission.lianjia.com/${appId}/users/${ucId}/roles` | appId*:string; ucId*:string | raw*:string; raw[].id*:string; raw[].name*:string; raw[].name_en*:string; raw[].desc*:string; raw[].ext1:array; raw[].ma |
| 176 | `u_20097089_3f77b9fa` | `yezhuyingxiao` | 查询楼盘优势 | `GET` | `http://i.aroute.ke.com/homeowner/marketing/server/moma/ohd/community/highlights` | community_id*:string | message*:string; success:boolean; code:integer; data:any |
| 181 | `u_20097089_f715cef7` | `yezhuyingxiao` | 编辑楼盘优势 | `PUT` | `http://i.aroute.ke.com/homeowner/marketing/server/moma/ohd/community/highlights` | community_id*:string; highlights*:array; highlights[].id*:string; highlights[].title*:string; highlights[].content*:string; highlights[].sor | code*:integer; message*:string; data:object; data.highlights*:array; data.highlights[].id*:integer; data.highlights[].ti |
| 185 | `u_20097089_2f5a05e7` | `yezhuyingxiao` | 风控校验 | `POST` | `http://i.aroute.ke.com/homeowner/marketing/server/moma/ohd/community/highlights/risk-check` | community_id*:string; highlights*:array; highlights[].id*:string; highlights[].title*:string; highlights[].content*:string; highlights[].sor | success:boolean; code*:integer; message*:string; timestamp:integer; path:string; data:object; data.passed*:boolean; data |
| 278 | `u_26539703_2b9c90a8` | `yusuankongzhi` | 测试-不对外提供 | `POST` | `https://budget-control.ke.com/api/query/managerBudgetUsageByUser` | userCode*:string; yearCode*:integer | code*:integer; message*:string; data*:object; data.list*:array; data.list[].orgCode*:string; data.list[].orgName*:string |
| 294 | `u_26031692_d9528818` | `zhengzhuangxiaoshoupinzhi` | 查询编辑详情 | `GET` | `http://i-aigc-agent.home.ke.com/api/work/material/detail` | artworkId*:integer | （未定义） |
| 297 | `u_26031692_d5d07801` | `zhengzhuangxiaoshoupinzhi` | 查询自制物料列表 | `POST` | `http://i-aigc-agent.home.ke.com/api/work/material/custom/list` | currentPage*:integer; pageSize*:integer | code*:integer; message*:string; data*:object; data.currentPage*:integer; data.pageSize*:integer; data.total*:integer; da |
| 298 | `u_26031692_85a77dd5` | `zhengzhuangxiaoshoupinzhi` | 形象照生成 | `POST` | `http://i-aigc-agent.home.ke.com/api/work/servicer/generate` | role*:string; employeeNo*:string; employeeName*:string; cityCode*:string; cityName*:string; portraitImageUrl*:string; marketingQuery:string; | code*:integer; message*:string; data*:object; data.taskId*:integer; data.artworkId*:integer; data.status*:string; data.p |
| 299 | `u_26031692_c05251d7` | `zhengzhuangxiaoshoupinzhi` | 形象照列表 | `POST` | `http://i-aigc-agent.home.ke.com/api/work/servicer/list/search` | employeeNo:string; currentPage*:integer; pageSize*:integer | code*:integer; message*:string; data*:object; data.currentPage*:integer; data.pageSize*:integer; data.total*:integer; da |
