# 客户版地图找房工具（client_map_finder）第三期工程规格书

> 适用范围：第三期（前端 2–4 套房源同屏对比栏 + 完整心愿单管理 + `/archive#client-map` 看板页签与 8020 严格本地隔离 + 全链路自动化测试与 Playwright 验收）。
> 严禁事项：
> 1. 绝不使用任何个人百度/高德地图 Key；绝不落盘房源图片和地图瓦片；绝不调用外部第三方二维码生成接口（二维码必须纯本地生成内联 SVG）。
> 2. 绝不向 `services/store_media/app/main.py`（8080 公网入口）开放任何 `/api/v1/archive/client-map/*` 反代，确保定制管理、宽表触发与防跳单短码反查严格仅限 8020 本地隧道可见。
> 3. 严禁修改工作区其他无关未提交文件；`crm_connector` 不得直接 `import` `client_map_finder` 的内部 Python 模块（通过配置的 SQLite 路径和独立 CLI 子进程解耦）。
> 4. 严禁泄露任何真实 Cookie、Token、AK、UCID、手机号。

---

## 一、客户前端转化增强（`services/client_map_finder/app/static/`）

### 1. 2–4 套房源同屏对比栏（Compare Tray + Side-by-Side Comparison Modal）
- **状态持久化（`js/state.js`）**：
  - `compareList` 持久化至 `localStorage`（键名 `cmf_compare_v1`），上限 **4** 套；提供 `isCompared(code)`、`toggleCompareItem(summary)`、`removeCompareItem(code)`、`clearCompareList()`、`setCompareItems(items)`。
  - 超出 4 套时给出清晰提示「最多同时对比 4 套房源」。
- **对比加入入口**：
  - 列表房源卡片（`list_drawer.js`）：增加紧凑的「+ 对比 / ✓ 已对比」按钮（不触发打开详情）；
  - 房源详情抽屉底部（`detail_drawer.js`）：增加「+ 加入对比 / ✓ 已在对比」按钮；
  - 心愿单抽屉内：支持勾选 2–4 套一键「批量加入对比」。
- **悬浮对比栏（`#compare-tray`，新模块 `js/compare_ui.js`）**：
  - 当 `compareList.length >= 1` 时展示（PC 悬浮于地图区底部居中偏右，不遮挡缩放按钮；移动端悬浮于底部抽屉上方，兼容 390px 宽度、零横向溢出）；
  - 显示已选房源胶囊（`小区名 · 价格` + `×` 移除）、`清空` 按钮及主按钮 `开始对比 (N/4)`（`N < 2` 时点击提示「请至少选择 2 套房源开始对比」）。
- **同屏对比弹窗（`#compare-modal`）**：
  - 打开时并行调用 `GET /api/map/listings/{public_code}` 拉取 2–4 套完整详情（带内存缓存）；
  - 顶部固定对比列头：封面图（`referrerpolicy="no-referrer"`）、小区名、户型、价格（自动为**最低价**与**同小区性价比最优**加绿色徽章）、对外短码、移除列 `×` 及「看详情」跳转按钮；
  - 顶部提供 **「仅看差异项」** 开关（勾选后自动隐藏所有房源取值完全一致的行）；
  - 对比维度分组：
    1. **价格与性价比**：挂牌价、单价、同小区中位价对比（`price_vs_community_pct`）
    2. **户型与空间**：建筑面积、室厅卫、朝向、楼层位置（粗粒度/总层数）、装修/租住方式
    3. **交通与楼盘**：建成年份、电梯、最近地铁站与步行分钟、小区物业费、梯户比、绿化率、车位比
    4. **AI 实勘视觉拆解**：卫浴马桶（坐便/蹲便）、明卫、干湿分离、带阳台（含数量）、花园/露台、独立书房/衣帽间、落地窗、洗衣机/冰箱、客观亮点汇总、客观提醒汇总
  - 弹窗底部提供 **「一键生成对比清单短链」**（调用 `POST /api/map/collections` 写入当前对比的 2–4 套 `public_code` 并复制 `/s/{short_id}` 链接）。

### 2. 完整心愿单管理（升级 `detail_drawer.js` 中的 Wishlist Drawer）
- **业态筛选胶囊**：支持在心愿单内切换 `全部 / 租房 / 二手`。
- **多选与批量操作**：
  - 每条心愿单卡片带勾选框，顶部提供「全选 / 取消全选」；
  - 批量操作条：**「加入对比（2–4 套）」**、**「移除所选」**、**「清空心愿单」**。
- **看房清单生成与微信文本复制**：
  - 底部提供可选「清单备注/称呼」输入框（如“周末想看的 3 套房”）；
  - 点击 **「生成看房清单发给顾问」** 时，针对已勾选房源（默认全选）调用 `POST /api/map/collections`，返回并展示：
    1. 分享短链 `/s/{short_id}` + 复制链接按钮；
    2. **一键复制微信看房清单纯文本**（格式清爽，含清单标题、逐套小区/户型/价格/对外短码 `CD-R-XXXX` 及短链，客户可直接粘贴发微信给经纪人）。

### 3. 定制地图短链完整还原（升级 `app.js` `applyCollectionIfPresent`）
- 打开 `/s/{short_id}` 时，完整还原经纪人定制的 `config`：
  - `default_biz`（租房/二手）、`filters`（含 AI 视觉与负向楼层）、`district_id`（含自动匹配区名与聚焦中心）、`biz_circle`、`subway_line_id` + `subway_station_id` + `max_subway_distance_m`（自动打开地铁白幕并高亮）、`circle`、`community_key`、`center` + `zoom`；
- 当存在 `pinned_listings` 时，在列表顶部渲染带 **「顾问主推」** 标识的置顶推荐房源卡片，并保留定制横幅（展示客户称呼与欢迎语）和「退出定制视图」按钮。

---

## 二、`/archive` 看板新增 `#client-map` 客户找房页签（严格仅限 8020 本地可见）

### 1. 配置扩展（`services/crm_connector/app/infrastructure/settings.py` & `.env.example`）
- 新增 3 个环境变量（均为可选，未配置时采用同仓默认路径且只读探测不建空库）：
  - `CC_CLIENT_MAP_GEO_MASTER_DB_PATH`（默认同仓 `services/client_map_finder/run/geo_master.sqlite3`）
  - `CC_CLIENT_MAP_PUBLIC_INDEX_DB_PATH`（默认同仓 `services/client_map_finder/run/public_map_index.sqlite3`）
  - `CC_CLIENT_MAP_PUBLIC_BASE_URL`（默认本机 8030 回环地址，去除尾部 `/`；生产可配公网域名）

### 2. 独立后端管理模块（`services/crm_connector/app/application/client_map_admin.py`）
- 严禁直接导入 `services/client_map_finder` 内部模块；全部通过 stdlib `sqlite3` 读取/写入指定的 `geo_master.sqlite3`、`public_map_index.sqlite3` 及 `crm_connector` 自身归档库，并封装纯本地 QR SVG 生成器（零外网请求、零外部依赖，支持标准 QR Code 扫码识别，若环境中无现成 QR 库则内置精简纯 Python QR Byte-mode SVG 生成器）。
- 核心函数：
  1. `client_map_status(geo_master_path, public_index_path, public_base_url)`：
     - 数据库不存在时返回 `available: false` 且不创建空库；
     - 存在时返回：`geo_master`（24区/商圈/17地铁线/站点/小区总数/有坐标小区数/坐标覆盖率/小区档案数/地铁边数/POI缓存条目数/POI总命中数/短码总数/有效短链数/静态与小区同步时间）、`public_index`（宽表更新时间/在架租房数/二手数/总数/假户型图过滤数/定位覆盖率）、以及供定制表单使用的 `districts`（id+name）和 `subway_lines`（id+name）。
  2. `rebuild_public_map_index(...)`：
     - 纯本地离线执行（**0 CRM 请求**），使用模块级互斥锁防止并发重建（运行中抛出并发冲突返回 HTTP 409）；
     - 以当前 Python 解释器通过 `subprocess.run` 调用 `services/client_map_finder/app/etl/build_public_map_index.py`（传入 `--rental-db`、`--sale-db`、`--vision-db`、`--geo-master`、`--output`），解析并返回最新统计与耗时。
  3. `list_collections(geo_master_path, public_base_url, *, kind=None, include_inactive=True)`：
     - 列出全部 `share_collections`（含 `short_id`、`kind`、`title`、`subtitle`、`default_biz`、`config`、`pinned_codes`、`view_count`、`is_active`、`created_at`、`updated_at`、`share_url`）。
  4. `create_custom_collection(...)` & `update_collection(...)`：
     - 校验 `pinned_inputs`（最多 20 条）：每项支持直接传 `CD-R-*`/`CD-S-*` 或原始 CRM `listing_id`（通过 `public_code_map` 自动解析为对外短码；若某项不存在则返回 400 并列出未找到的编号）；
     - 自动填充选中行政区/地铁线的默认 `center` 与 `zoom` 到 `config`，写入 `share_collections`（`kind="agent_custom"`），返回完整记录 + `share_url` + 内联 `qr_svg`；
     - `update_collection` 支持修改标题/副标题/配置/置顶房源或切换 `is_active` 启停。
  5. `resolve_codes(geo_master_path, public_index_path, rental_db_path, sale_db_path, text)`：
     - 从自由粘贴文本中自动识别：
       * 所有 `/s/([A-Z0-9]{6,16})` 或独立 8 位 `short_id`（查 `share_collections` 展开其 `pinned_codes`，保留清单标题/类型/创建时间）；
       * 所有直接出现的 `CD-[RS]-[A-Z0-9]{8}` 公开短码；
     - 去重后按序查 `public_code_map` 还原 `(biz_type, raw_listing_id)`；
     - 结合本地 `rental_archive.sqlite3` / `sale_archive.sqlite3` / `public_map_index.sqlite3` 补齐：小区名、商圈、户型、面积、挂牌价、在架状态（`is_active`）、`del_type`、AI 亮点标签、`workbench_open_supported`（租赁且 `del_type == 2` 时为 `true`，可直接点工作台打开按钮）；
     - 明确返回 `collections`（识别到的分享清单摘要）、`items`（还原成功的明细列表）与 `not_found_codes`（未命中的短码）。

### 3. 路由注册与 8020 绝对本地隔离（`services/crm_connector/app/api/archive_dashboard.py`）
- 新增 6 个端点（全部强制 `Cache-Control: no-store`）：
  - `GET /api/v1/archive/client-map/status`
  - `POST /api/v1/archive/client-map/rebuild-index`
  - `GET /api/v1/archive/client-map/collections`
  - `POST /api/v1/archive/client-map/collections`
  - `PATCH /api/v1/archive/client-map/collections/{short_id}`
  - `POST /api/v1/archive/client-map/resolve-codes`
- **8080 公网隔离红线**：
  - `services/store_media/app/main.py` **严禁**添加任何 `/api/v1/archive/client-map/*` 路由；
  - 在 `services/store_media/tests/unit/test_crm_archive_proxy.py` 新增显式安全断言：通过 8080 (`store_media`) 请求上述端点全部返回 404/405 且不向上游发出任何转发请求。

### 4. `/archive` 看板前端接入 `#client-map`（`services/crm_connector/app/static/archive.html`）
- 顶部页签栏新增按钮：`<button class="tab" role="tab" id="tab-client-map" data-tab="client-map" type="button">客户找房</button>`，支持 `#client-map` 哈希直达与键盘左右方向键切换。
- 保持原有 6 个页签（总览 / 租赁 / 买卖 / 商办租赁 / 商办买卖 / 视觉识别）零视觉回归、零接口变动；定时 15s 自动刷新仅刷统计状态，**绝不清空用户在定制表单或反查输入框中正在输入的内容**。
- 页签内包含 3 个清晰区块：
  1. **空间底座与只读宽表状态**：核心指标卡（行政区/商圈/地铁线/小区坐标覆盖/POI 缓存/在架租售套数/已拦截假户型图数/最近同步时间）+「立即同步宽表（纯本地 0 CRM 请求）」按钮 + 「预览客户找房页」外链。
  2. **经纪人定制选房地图生成器 & 历史管理表**：
     - 表单：客户称呼与标题、欢迎语副标题、默认业态（租房/二手）、目标行政区、目标地铁线、价格区间、面积区间、室数复选、AI 视觉特色勾选（坐便器/明卫/干湿分离/带阳台/带花园/带露台/独立书房/不看一层/不看顶层/过滤假户型图）、主推房源编号输入（支持填原始 CRM 房源号或对外短码，逗号/换行分隔）；
     - 提交后展示生成结果卡：完整公网短链 + 「复制短链」按钮 + **纯本地内联 SVG 二维码**；
     - 历史短链管理表格：列出定制链接与客户心愿单（短码、类型、标题、默认业态、置顶数、访问次数、状态、操作：复制链接 / 查看二维码 / 停用或启用 / 一键反查清单内房源）。
  3. **防跳单短码批量反查工具**：
     - 多行输入框（提示：可直接粘贴客户发回的单个 `CD-R-XXXX` 短码、多个短码、`/s/XXXX` 短链或整段微信看房清单文本）+「立即反查」按钮；
     - 表格展示每条还原结果：对外短码、**原始 CRM 房源编号（一键复制）**、业态、小区/商圈、户型面积、挂牌价、在架状态、AI 亮点，以及租赁房源专属的「打开工作台」按钮（调用现有 `POST /api/v1/workbench/rental/{listing_id}/open`）。

---

## 三、测试与端到端验收门禁

1. **三处 `pytest` 全量通过（0 failed）**：
   - `services/client_map_finder`（既有 16 项 + 新增对比/心愿单/定制地图静态与契约检查）；
   - `services/crm_connector/tests/unit/test_client_map_admin.py`（覆盖 status/无库不建空库、纯本地 QR SVG 生成、定制地图创建/CRM 编号转短码/编辑/启停、单号+微信整段文本+短链批量反查、离线重建索引及 409 锁保护）+ 既有 `test_archive_dashboard.py` 全绿；
   - `services/store_media/tests/unit/test_crm_archive_proxy.py`（含新增的 **8080 禁止反代 `/api/v1/archive/client-map/*`** 安全回归测试）。
2. **Playwright 第三期全链路实机验收（`services/client_map_finder/scripts/verify_phase3_ui.py`）**：
   - 同时拉起临时本地 `client_map_finder`（使用 `run/` 真实样本库）与本地 `crm_connector`（8020 模式，指向同一套样本库，全程 0 CRM 上游请求）：
   - **客户前端 PC（`1440×900`）+ 移动端（`390×844` 触控）验收**：
     1. 列表卡片与详情抽屉加入 3 套房源至对比栏 → 校验悬浮对比栏与 `开始对比 (3/4)` → 打开同屏对比弹窗 → 校验最低价高亮、AI 视觉拆解行、「仅看差异项」开关生效、点击「一键生成对比清单短链」成功；
     2. 心愿单多选、业态筛选、批量加入对比、输入备注并生成微信纯文本看房清单与 `/s/{short_id}` 短链；
     3. 移动端 390×844 对比栏与对比弹窗、心愿单管理均零横向溢出、0 控制台/JS 报错、0 内部噪音泄露。
   - **看板 `/archive#client-map`（`1440×900`）验收**：
     1. 打开 `/archive#client-map` 正常展示底座状态（24 区 / 17 地铁线 / 1,941 套租房 / 89 假户型图拦截）；
     2. 在生成器填写客户定制方案（含 AI 视觉条件与 2 套原始 CRM 编号自动转短码）→ 点击生成 → 校验短链、内联 SVG 二维码渲染与历史表出现记录 → 点击停用/再启用；
     3. 把生成的 `/s/{short_id}` 直接在客户前端 `client_map_finder` 打开，验证「顾问主推」置顶卡片与预设筛选全部准确还原；
     4. 把客户心愿单短链 + 微信文本粘贴到看板反查框 → 一键批量还原出全部真实 CRM 房源编号、小区与挂牌价，0 控制台/JS 报错。
   - 落盘脱敏验收报告 `docs/client-map-phase3-acceptance.json` 及关键截图至 `C:\Users\shipi\AI-work\crm-map-research-20261205\phase3_screenshots\`。
