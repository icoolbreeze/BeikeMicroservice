# 商办归档实施补充证据与复核要求（2026-11-30）

> 2026-12-02 采集时段复核更正：此前高页码仅验证 HTTP 成功，未验证唯一性。真实对比证明每页 50 条时第 21 页重复第 20 页，每页 20 条时第 51 页重复第 50 页，存在 1,000 条结果窗口。全城遍历必须使用已验证的价格/面积分段；以 commercial-runtime-window-2026-12-01.md 后续验收记录为准。

本文件由主审核进程独立完成真实接口取证后写入。配套机器可读证据为 `docs/commercial-archive-contract-evidence-2026-11-30.json`。仅保存字段结构、非敏感统计和公共静态代码来源，不保存身份令牌、原始房源 ID、电话、门牌或员工身份。

## 已验证的真实契约

| del_type | 物业与交易类型 |
|---|---|
| 13 | 写字楼出租 |
| 14 | 写字楼出售 |
| 15 | 商铺出租 |
| 16 | 商铺出售 |

静态证据：umi.23c519cd.js、p__pc__de__list__index.5721451b.async.js、p__pc__de__detail___id__index.7a14db88.async.js；临时副本在 run/commercial-contract-review/ 下。

1. GET /api/pc/kemis/pc/house/list：已实测参数 city_id=510100、del_type[0]=13/14/15/16、page=1、page_count=2、status=1，各组合均返回 2 条成都对应类型房源。role_id 使用回调 cookie 内本账号当前可见角色，不得硬编码或选择未授权角色。
2. 同一接口 page_count=50 返回 50 条；page=51&page_count=20 返回 20 条成都写字楼出租数据，证明不能套用普通租售的 1000 条硬顶。总数在真实取证中变化，代码不得把某次 total 固化。
3. 列表响应 {code:100000,data:{list:[...],total,kemis_code:0,...}}。house_id 和 housedel_code 都是 int，但详情与图片使用 housedel_code。保留原始数字标识为 str；归档身份需要交易类型、物业类型与 raw housedel_code 隔离。
4. GET /api/pc/delegate/basic/info?housedel_code=真实列表返回值&del_type=对应值。四组合均成功。data 内为 house_info、delegate_info、del_type、housedel_code、online_status 等。house_info 内 room_size、direction、fixtures_desc、total_floor、floor_type、resblock_name、price_info 可归一化；含 floor/house/unit 和 creator_info/holder_info 等敏感内容，必须白名单归一化。
5. GET /api/pc/prospect/detail/info?housedel_code=真实列表返回值。四组合均成功。响应 data 为 {errno:0,errmsg,...,data:{image_list:[{type:int,desc:str,src:str,flag:int,is_main:int}],vr_info,upload_info,tag}}。商铺出租样本存在 desc=户型图；src 为图片 URL 字符串。上传人员信息不能入库。
6. POST /api/user 是只读身份查询，页面 body 为 {url:"/pc/de/list"}。服务器现有 TGC 已可在内存换票获得 crep-listing-token；无需重新扫码。主审核已验证，不能将本机缺凭证误报为整个任务无法取证。

## 重要陷阱

- /api/user 返回 city_id=110000，而商办回调 de_city_id=510100。列表显式 city_id=510100 后真实行 city_id 全部为 510100，不能用身份默认城市覆盖配置城市。
- dict/listForIndex 在直接请求和真实 Edge 页面自动 XHR 中都返回北京区县；追加 city_id 或 city_code 也未改变。它的 rent/buy/sp_rent/sp_buy 分组可参考，但北京 region 不能作为成都切片依据。应验证字典所属城市，默认全成都按四种 del_type 完整分页，别复制住宅归档固定区县切片，也别假称已取得成都字典。此为已观测的上游字典问题，不阻止列表和详情归档。
- 出租列表 total_price 是整套月租总额；month_price 是每平方米每月价格，不能直接填 monthly_rent_yuan。例如 area=2000、month_price=70、total_price=140000。出售 total_price 是整套总价（元）。
- 不要以“尚待用户填写 query 参数”的 ContractConfig 完成任务。现在已有真实参数，应提供经过取证的默认 adapter；保留高级覆盖能力可以，但普通启用必须可运行。
- 列表层和详情层应分别处理 ID、物业类型和价格单位；合并 del_type 为一个 property_type 参数或一个 trade_type 参数会漏掉四组合。

## 主审核已发现、待收尾复核的实现风险

- 新 sanitizer 的全字符串手机号替换会破坏恰好像手机号的房源 ID 或 URL 路径。ID/图片 URL 应先严格验证并原样保留，敏感字段白名单剥离与自由文本脱敏分开。
- basic/info 的 floor、house、unit、creator_info、holder_info、user_name、physical_floor、floor_name、house_name 等不得原样归档；normalized attributes 也不能重新带入。
- 商办认证 cookie 应只发送 listing-de，不要加入所有住宅/托管域共用的 compat cookie 集。优先 lazy CAS，不要在所有旧登录流程中无条件新增商办换票。
- 商办独立会话失效（如 100302 登录跳转）要清理商办缓存并尝试一次受控重新换票；避免破坏仍健康的 CRM 主会话，也不能永久复用过期商办缓存。
- 完整性保护需检查累计唯一 ID 数、重复页/总数变化、提前空页和硬顶，不完整不能下架。全城扫描下架范围按实际扫描的类型/单元限定，不能用虚拟全城 district_id 与真实行 district_id 比较。
- 保留现有 dirty worktree；不要覆盖与本任务无关的视觉/安全审查改动。主审核负责上述证据文件，其他代码继续由 agy 实施。
