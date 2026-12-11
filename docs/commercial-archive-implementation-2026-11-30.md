# 商铺、写字楼归档实施与验收（2026-11-30）

> 最新持续运行验收：2026-12-02 已修复统计冷查询、PNG 输入和 other 分类兼容，生产版本 commercial-live-20261202T122009Z-91baa62f46。见 [最新验收](commercial-cache-png-acceptance-2026-12-02.md)。

> 2026-12-02 采集时段复核更正：此前高页码仅验证 HTTP 成功，未验证唯一性。真实对比证明每页 50 条时第 21 页重复第 20 页，每页 20 条时第 51 页重复第 50 页，存在 1,000 条结果窗口。全城遍历必须使用已验证的价格/面积分段；以 commercial-runtime-window-2026-12-01.md 后续验收记录为准。

商办出租、出售归档已补齐，并于 2026-12-01 上线启用，与住宅归档共同运行。生产 HTTP 与两条视觉任务已统一版本并配置四个数据源。详见 [上线验收与回滚记录](commercial-archive-deployment-2026-12-01.md)。下文样本与测试描述 11 月 30 日的验收；生产当前状态以上线记录为准。

## 完成范围

| 能力 | 实现与验证 |
|---|---|
| 四类房源 | 写字楼出租、写字楼出售、商铺出租、商铺出售；真实列表与详情均验证通过 |
| 身份与价格 | 用 housedel_code 作为原始委托号，交易类型、物业类型共同组成归档身份；出租整套月租与每㎡月租分开 |
| 采集与存储 | 全成都按物业类型分页、独立租售 SQLite、持久化游标、内容哈希、TTL、失败退避、工作时段与后台启停 |
| 下架保护 | 空扫描、提前空页、重复页、总数变化、唯一 ID 不足、中断恢复及扫描上限均禁止误下架 |
| API 与看板 | 商办租赁/买卖 status、tick、listings、detail、dashboard、issues；原租赁/买卖接口保留 |
| 两条视觉通道 | 户型图与实勘图分别接入；commercial_rental / commercial_sale 的缓存、扫描与结果身份隔离 |
| 会话 | 现有 TGC 按需内存换票；商办 Cookie 只发给 listing-de；独立会话失效不吊销健康 CRM 主会话 |
| 隐私 | 不归档员工姓名/UCID、电话、具体楼层、门牌、上传人信息及凭据；ID 和有效图片 URL 不被手机号脱敏破坏 |
| 图片下载 | 修复 p.ke.com 图片地址被错误追加 .800x.jpg 后返回 404 的问题；该域名直接使用原始地址，原 ljcdn 缩略图逻辑保留 |

主要实现位于 [crm_connector/app](../services/crm_connector/app)，运行与配置说明位于 [README](../services/crm_connector/README.md) 和 [.env.example](../services/crm_connector/.env.example)。Hermes 不在本次维护范围。

## 真实上游契约

| del_type | 物业 | 交易 |
|---|---|---|
| 13 | 写字楼 | 出租 |
| 14 | 写字楼 | 出售 |
| 15 | 商铺 | 出租 |
| 16 | 商铺 | 出售 |

- 列表：GET /api/pc/kemis/pc/house/list，明确 city_id=510100、del_type[0]、page、page_count、status=1。已验证每页 50 条及第 51 页每页 20 条可正常返回，默认不套用住宅的 1,000 条硬顶。
- 详情：GET /api/pc/delegate/basic/info，使用可见列表返回的 housedel_code 与对应 del_type。
- 图片：GET /api/pc/prospect/detail/info?housedel_code=...；图片在 outer.data.data.image_list，使用 src 与 desc，desc 含“户型图”时进入户型图通道。
- 出租 total_price 为整套月租；month_price 为每平方米月租。出售 total_price 为整套总价，单位元。
- 身份接口的默认城市与页面城市存在差异；列表城市显式指定并核对实际行 city_id。
- dict/listForIndex 在直接请求和真实页面 XHR 中均曾返回北京区域。当前屏蔽错城区域选项，默认全城采集不依赖这份区域字典；保留已验证的非区域筛选。

取证资料：[字段与页面证据](commercial-archive-contract-evidence-2026-11-30.json)、[实施依据](commercial-archive-grounding-for-implementation-2026-11-30.md)。文件只保留结构、非敏感统计和静态资源来源。

## 自动化验证

| 批次 | 结果 |
|---|---|
| 商办与核心归档/视觉/会话等 19 个测试文件 | 308 passed |
| HTTP API、MCP 两个测试文件 | 44 passed |
| 住宅计划、脱敏、视觉 worker 等 7 个测试文件 | 84 passed |
| 最后图片下载修复后的受影响商办/视觉回归 | 119 passed，包含新增 4 项下载兼容检查 |

前三批共 436 项通过。最后 119 项与前三批有重叠，不能相加为独立测试总数。主审核另行运行的 7 项真实结构回归已包含在核心批次中。最终 git diff --check 通过。

## 主审核真实样本验收

最终结果为 passed，详见 [完整验收 JSON](commercial-archive-live-acceptance-2026-11-30.json)。

- 使用最终代码、服务器现有运行环境和现有凭证，在临时源目录运行；凭证读取后仅在内存刷新。凭证文件前后哈希一致。
- 四类真实请求各读取一页列表并选择一套详情，核对城市、类型、委托号、整套价格、详情及敏感字段剥离。
- 真实户型图与实勘图各抽取一个引用，使用正式默认下载函数成功下载 JPEG；未把图片内容或原始身份值写入报告。
- 将这四套真实归一化样本作为受控单页快照驱动归档 runner，在临时 SQLite 内归档：商办出租 2 套、商办出售 2 套，详情均完成。该验证不是全城完成量。
- 两条视觉任务各生成 commercial_rental=2、commercial_sale=2 的独立房源摘要；验证源数据路径和身份隔离。**模型与视觉任务的图片输入使用模拟值，未据此验收 AI 识别准确率或真实模型调用能力**；上述真实 CDN 下载是另行检查。
- 正式应用工厂创建的 status、listings、dashboard、vision/status 和 /archive 均通过 HTTP 验收。
- Headless Edge 检查商办租赁、商办买卖页签，均可选中，未发现 JavaScript 异常或 HTTP 错误。详见 [页面检查](commercial-archive-ui-smoke-2026-11-30.json)。

可复用验证脚本：
- [真实采集与隔离快照验收](../scripts/verify_commercial_archive_sample.py)：在有对应运行依赖、已授权现有凭证的隔离 Linux 源目录运行，--credential-store 明确指定已有存储；不写回凭证或生产归档库。
- [本机页面检查](../scripts/verify_commercial_archive_ui.py)：从仓库根目录使用项目 venv 执行，使用无凭证临时配置和随机回环端口。

## 启用配置

2026-12-01 已更新生产配置并重启 HTTP 与两条视觉服务，三者运行同一版代码。以下为当前商办启用配置。

服务器示例配置（现有 systemd 允许写入 /var/lib/crm-connector）：

```dotenv
CC_COMMERCIAL_RENTAL_ARCHIVE_DB_PATH=/var/lib/crm-connector/commercial_rental_archive.sqlite3
CC_COMMERCIAL_SALE_ARCHIVE_DB_PATH=/var/lib/crm-connector/commercial_sale_archive.sqlite3
CC_COMMERCIAL_RENTAL_ARCHIVE_ENABLED=1
CC_COMMERCIAL_SALE_ARCHIVE_ENABLED=1
```

两条视觉命令均支持：

```text
--commercial-rental-db /var/lib/crm-connector/commercial_rental_archive.sqlite3
--commercial-sale-db /var/lib/crm-connector/commercial_sale_archive.sqlite3
```

采用默认工作时段 09:00–21:00（Asia/Shanghai），默认每页 50 条、详情 TTL 14 天。请求计数延续归档动作粒度，单次详情动作包含基础详情与图片两次上游查询，不能将其当作账号所有 HTTP 报文的精确计数。

## 验收边界

- 已上线并启用商办后台任务；验收时处于工作时段之外，等待下一窗口。尚未完成一轮全城扫描或压测。
- 100302 失效恢复、限流与误下架场景通过自动化模拟测试，未为测试而使现有真实会话失效。
- 已验证真实跨过 1,000 条的分页请求，但尚未跑完一轮全城扫描。
- 2026-12-01 已补充隔离与生产各 4 次真实模型调用并验证写库；准确率和长期运行表现不由小样本推断。
