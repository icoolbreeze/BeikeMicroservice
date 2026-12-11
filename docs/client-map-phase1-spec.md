# 客户版地图找房工具（client_map_finder）第一期工程规格书

> 适用范围：第一期（空间底座固化 + 独立只读后端服务 + 增量脱敏 ETL + BD-09 免 Key 瓦片直连实测）。
> 业务覆盖：租房（普租 + 省心租）+ 二手房。
> 严禁事项：不使用任何个人高德/百度地图 Key；不落盘房源图片和地图瓦片；`client_map_finder` 严禁持有 CRM 凭证或导入 `crm_connector` 内部模块；严禁泄露任何 Cookie/Token/AK/UCID/手机号/员工姓名/跟进/底价/具体门牌楼层。

---

## 一、服务注册与隔离边界

1. **新微服务目录**：`services/client_map_finder/`
2. **注册登记**：
   - `services/catalog.yaml` 新增 `client_map_finder`（`config_prefix: CMF_`、`api_prefix: /api`、`health_path: /api/v1/health`、`maturity: development`、`owner: platform-team`）。
   - `docs/service-registry.md` 同步登记。
   - 同时将本规格书拷贝归档为 `docs/client-map-phase1-spec.md`。
3. **进程与数据隔离**：
   - 独立监听 `127.0.0.1:8030`（环境变量可配），零凭证、无内网能力。
   - 仅读两个本地 SQLite 数据库（由 `CMF_GEO_MASTER_DB_PATH` 与 `CMF_PUBLIC_INDEX_DB_PATH` 配置）：
     - `geo_master.sqlite3`（永久主数据，只增不覆盖，严禁随索引重建清空）。
     - `public_map_index.sqlite3`（只读派生索引库，通过 `.tmp` -> 原子替换更新）。
   - **不创建图片缓存目录、不创建瓦片缓存目录**。
   - **绝不触碰**工作区已有的其他未提交改动；对 `crm_connector` 和 `store_media` 本阶段保持 **零修改**（保持现有生产代码稳定）。

---

## 二、持久化数据模型

### 1. `geo_master.sqlite3`（永久主数据，BD-09 坐标系）

- `geo_districts`: `district_id TEXT PRIMARY KEY`, `name TEXT NOT NULL`, `center_lat REAL`, `center_lng REAL`, `border_text TEXT`, `updated_at TEXT NOT NULL`
- `geo_bizcircles`: `bizcircle_id TEXT PRIMARY KEY`, `district_id TEXT`, `name TEXT NOT NULL`, `center_lat REAL`, `center_lng REAL`, `border_text TEXT`, `updated_at TEXT NOT NULL`
- `geo_subway_lines`: `line_id TEXT PRIMARY KEY`, `name TEXT NOT NULL`, `sort_order INTEGER NOT NULL DEFAULT 0`, `updated_at TEXT NOT NULL`
- `geo_subway_stations`: `station_id TEXT PRIMARY KEY`, `line_id TEXT NOT NULL`, `name TEXT NOT NULL`, `lat REAL NOT NULL`, `lng REAL NOT NULL`, `seq INTEGER NOT NULL DEFAULT 0`, `updated_at TEXT NOT NULL`
- `geo_communities`: `community_key TEXT PRIMARY KEY`（优先 `resblock_id`）, `resblock_id TEXT`, `name TEXT NOT NULL`, `alias TEXT`, `district_id TEXT`, `district_name TEXT`, `biz_circle TEXT`, `lat REAL`, `lng REAL`, `source TEXT`, `updated_at TEXT NOT NULL`
- `community_profiles`: `community_key TEXT PRIMARY KEY`, `build_year INTEGER`, `build_type TEXT`, `build_struct TEXT`, `building_cnt INTEGER`, `tenement_fee TEXT`, `green_rate REAL`, `cubage_rate REAL`, `car_ratio TEXT`, `has_lift TEXT`, `lift_house_ratio TEXT`, `water_type TEXT`, `electric_type TEXT`, `gas TEXT`, `school_info TEXT`, `source TEXT`, `updated_at TEXT NOT NULL`
- `community_subway_edges`: `community_key TEXT NOT NULL`, `station_id TEXT NOT NULL`, `line_id TEXT NOT NULL`, `line_name TEXT NOT NULL`, `station_name TEXT NOT NULL`, `distance_m INTEGER NOT NULL`, `walk_minutes INTEGER NOT NULL`, `PRIMARY KEY (community_key, station_id)`（本地离线预计算，仅存 1500m 内最近 3 站）
- `poi_geo_cache`: `query_norm TEXT PRIMARY KEY`, `raw_query TEXT NOT NULL`, `is_negative INTEGER NOT NULL DEFAULT 0`, `results_json TEXT NOT NULL`, `hit_count INTEGER NOT NULL DEFAULT 0`, `created_at TEXT NOT NULL`, `expires_at TEXT`（正缓存 `expires_at=NULL` 永久有效；负缓存 `is_negative=1`，TTL 7 天）
- `public_code_map`: `public_code TEXT PRIMARY KEY`（如 `CD-R-XXXXXXXX` / `CD-S-XXXXXXXX`）, `biz_type TEXT NOT NULL`, `raw_listing_id TEXT NOT NULL`, `created_at TEXT NOT NULL`, `UNIQUE(biz_type, raw_listing_id)`（永久稳定映射，防跳单且保障已发短链永不失效）
- `share_collections`: `short_id TEXT PRIMARY KEY`, `kind TEXT NOT NULL`（`agent_custom` | `client_wishlist`）, `title TEXT`, `subtitle TEXT`, `default_biz TEXT NOT NULL DEFAULT 'rental'`, `config_json TEXT NOT NULL`, `pinned_codes_json TEXT NOT NULL DEFAULT '[]'`, `view_count INTEGER NOT NULL DEFAULT 0`, `is_active INTEGER NOT NULL DEFAULT 1`, `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`
- `geo_meta`: `key TEXT PRIMARY KEY`, `value TEXT NOT NULL`

### 2. `public_map_index.sqlite3`（只读派生宽表，原子重建替换）

- `public_listings`:
  - 身份与分类：`public_code TEXT PRIMARY KEY`, `biz_type TEXT NOT NULL`（`rental` | `sale`）, `del_type INTEGER`, `rent_mode TEXT`（整租/合租）, `is_trusteeship INTEGER NOT NULL DEFAULT 0`
  - 空间归属：`community_key TEXT`, `community_name TEXT NOT NULL`, `district_id TEXT`, `district_name TEXT`, `biz_circle TEXT`, `lat REAL`, `lng REAL`, `nearest_subway_line TEXT`, `nearest_subway_station TEXT`, `nearest_subway_distance_m INTEGER`
  - 价格与物理属性：`price_num REAL NOT NULL`（租房为月租元，二手为总价万元）, `unit_price REAL`（二手元/平，租房元/平·月）, `area_sqm REAL`, `bedrooms INTEGER`, `halls INTEGER`, `bathrooms INTEGER`, `layout_text TEXT`, `orientation TEXT`, `floor_band TEXT`（仅低/中/高/地下/一层/顶层等粗粒度）, `total_floors INTEGER`, `fitment TEXT`, `has_elevator INTEGER`, `build_year INTEGER`, `listed_at TEXT`
  - 图片（纯规范化外链，不落盘）：`cover_thumb_url TEXT`, `cover_large_url TEXT`, `floor_plan_url TEXT`（若 `is_photo_not_plan=1` 必须置为 `NULL`）, `photos_json TEXT NOT NULL DEFAULT '[]'`（已分组的公开尺寸外链列表）
  - AI 视觉结构化列（来自 `archive_vision.sqlite3`）：`has_balcony INTEGER`, `balcony_count INTEGER`, `has_garden INTEGER`, `garden_position TEXT`, `has_terrace INTEGER`, `has_study INTEGER`, `has_walk_in_closet INTEGER`, `has_open_kitchen INTEGER`, `is_duplex INTEGER`, `is_photo_not_plan INTEGER`, `toilet_type TEXT`, `has_smart_toilet INTEGER`, `has_wet_dry_separation INTEGER`, `has_bright_bathroom INTEGER`, `has_bright_kitchen INTEGER`, `decoration_level TEXT`, `lighting TEXT`, `has_washing_machine INTEGER`, `has_fridge INTEGER`, `has_floor_to_ceiling_window INTEGER`, `vision_highlights_json TEXT NOT NULL DEFAULT '[]'`, `vision_notices_json TEXT NOT NULL DEFAULT '[]'`
  - 性价比辅助：`price_vs_community_pct REAL`（相对同小区同室数中位价的偏离百分比，负值表示更划算）
  - 必要复合索引：`(biz_type, district_id, price_num)`、`(biz_type, community_key, price_num)`、`(biz_type, bedrooms, price_num)`、`lat/lng` 及高频视觉列。
- `geo_communities_rtree`（`CREATE VIRTUAL TABLE geo_communities_rtree USING rtree(id, min_lng, max_lng, min_lat, max_lat)`）+ `community_index_map`（关联 `rtree id <-> community_key` 及租/买在架计数、中位价/均价、区、商圈、经纬度）。
- `public_listings_fts`（`CREATE VIRTUAL TABLE public_listings_fts USING fts5(...)`）：索引小区名、别名、行政区、商圈、地铁站名、地标缓存，用于 `< 20ms` 本地联想。
- `community_price_stats`：`(biz_type, community_key, bedrooms)` 的 `sample_count, p25, p50, p75`。
- `index_meta`：`built_at`, `rental_count`, `sale_count`, `filtered_fake_plan_count`, `geo_coverage_pct` 等。

---

## 三、强制正向白名单脱敏与图片 URL 规范化红线

1. **严禁进入 `public_map_index.sqlite3` 及任何公网响应的字段**：
   - 原始 CRM `listing_id` / `delCode` / `houseDelCode` / `house_id` / `cell_code`（公网仅暴露 `public_code`）
   - `follows` 跟进记录、维护备注 `remark`、维护人姓名/门店/UCID/电话、业主底价/预期价/原购价
   - 具体楼层（`signal_floor`）、详细门牌/单元/房号
   - 内部作业标签与字段：HQI 评分、房屋等级（`A/B/C`）、外网呈现（`外网已呈现/未呈现`）、点点通/聚焦盘/推广金悬赏、法拍/诉讼/机构合作、钥匙状态/门店、`external_url_ke` / `external_url_lianjia`
   - 任何手机号（`1[3-9]\d{9}`）、Cookie、Token、AK、seckey
2. **图片外链规范化规则（不落盘、客户端直连房源图 CDN）**：
   - 先剥离尾部已有残缺 `!m_...` 或尺寸后缀，修补协议头和路径双斜杠（保留协议后的单斜杠）。
   - 普租 / 二手房：卡片缩略图拼 `.450x.jpg`，详情大图与户型图拼 `.750x.jpg`。
   - 省心租 / 托管（`del_type == 5` 或路径含 `lease-image/house/`）：卡片拼 `.450x.jpg` 或 `!m_fill,h_450,w_600,l_fbk,ls_50,f_jpg`，大图拼 `.750x.jpg` 或 `!m_fit,h_630,w_516,l_bk,f_jpg`。
   - 若 `archive_vision` 标记 `is_photo_not_plan == 1`，详情与列表均**不返回**该假户型图（置 `null`）。

---

## 四、空间固化与离线 ETL 脚本

1. **静态空间骨架导入 (`seed_geo_static`)**：
   - 支持 `--from-capture-json <path>`（直接从 `C:\Users\shipi\AI-work\crm-map-research-20261205\02_rental_deep_probe.json` / `02b_rental_followup.json` 提取已抓包的 `map/initdata` 导入，**0 CRM 请求**）和 `--from-initdata-json <path>` / `--from-crm-url <url>` 入口。
   - 幂等写入 `geo_districts`（24 区含 `border`）、`geo_bizcircles`（含 `border`）、`geo_subway_lines`（17 条线）、`geo_subway_stations`（全量站点 BD-09 坐标）。
2. **小区坐标冷启动/增量同步器 (`sync_community_geo`)**：
   - 严格内置 `Asia/Shanghai` 09:00–21:00 工作窗口检查（窗口外默认拒绝外呼，0 请求；支持 `--dry-run` 与单测注入时钟）。
   - 8–25 秒随机抖动节奏，仅对 `geo_communities` 中缺失坐标的 `resblock_id` 发起受控补采（通过 HTTP 调用可配置的 `crm_connector` 已有地图联想/气泡接口，不直接触碰凭证），并支持 `--from-capture-json` 先批量导入已有抓包文件（如 `02_rental_deep_probe.json`、`03_sale_deep_probe.json`、`services/crm_connector/run/sale_map_community_bubble.json`）中的真实小区 BD-09 坐标。
   - 同步完成后本地离线重算 `community_subway_edges`（纯数学 Haversine，0 上游请求）。
3. **只读派生索引构建器 (`build_public_map_index`)**：
   - 纯本地只读读取 `rental_archive.sqlite3`、`sale_archive.sqlite3`、`archive_vision.sqlite3` 与 `geo_master.sqlite3`（0 CRM 请求）。
   - 自动从本地归档库离线聚合生成/更新 `community_profiles`（建成年份、建筑类型、物业费、绿化率、容积率、车位比、电梯、梯户比、水电气、学区），避免逐小区调 CRM。
   - 生成稳定的 `public_code_map`（格式 `CD-R-<8位Base32>` / `CD-S-<8位Base32>`，不混用易错字符 `0/O/1/I`）。
   - 写入 `public_map_index.sqlite3.tmp`，建完 R-Tree、FTS5 与复合索引后执行完整性校验并原子替换 `os.replace`。

---

## 五、第一期核心只读 API 清单（`services/client_map_finder`）

| 端点 | 方法 | 职责与性能目标 |
| :--- | :--- | :--- |
| `/api/v1/health` | `GET` | 存活与库就绪状态（返回 `geo_master` / `public_map_index` 元数据与覆盖统计，无敏感路径） |
| `/api/map/init` | `GET` | 返回 24 区轮廓、商圈摘要、17 条地铁线与站点、租/买脱敏筛选字典（纯读 `geo_master`） |
| `/api/map/bubbles` | `POST` | 按 `biz_type` + `bounds` + `zoom`（Z11–13 区 / Z14–15 商圈 / Z16+ 小区）+ 筛选条件 + 可选多边形/圆心半径返回聚合气泡（< 40ms） |
| `/api/map/listings` | `POST` | 支持 BBox / 圆心半径 / 多边形画圈 / 地铁线与站点 / 指定小区 + 全维度基础与 AI 视觉筛选 + 排序（`value_asc` 性价比 / `price_asc` / `price_desc` / `area_desc` / `latest`）+ 分页（单页最大 30，深度受控防拖库，< 60ms） |
| `/api/map/listings/{public_code}` | `GET` | 单套脱敏详情：分组图集外链、真实户型图、AI 客观亮点与提醒清单、小区档案卡、同小区 P25/P50/P75 价格水位条、同小区可比房（Top 4） |
| `/api/map/suggest` | `GET` | `q` + `biz_type`：本地 FTS5 联想（小区/别名/商圈/地铁/POI 缓存，< 20ms）；仅本地未命中且在 09:00–21:00 窗口、未命中 7 天负缓存且配置了受控回调时才允许频控兜底并落库 |
| `/api/map/collections` & `/api/map/collections/{short_id}` | `POST` / `GET` | 创建与读取客户心愿单 / 定制选房地图短链（创建校验 `public_code` 存在性，限制单次最多 50 套） |

同时内置轻量内存级单 IP 滑动窗口限流中间件（可配置阈值，默认 `bubbles` 60/min、`listings` 60/min、`detail` 30/min、`collections POST` 15/min），防止外部拖库。

---

## 六、免 Key BD-09 瓦片直连实测验证

编写并运行只读 Playwright 验证脚本（产物不落盘瓦片文件，仅保存验证报告到 `docs/client-map-phase1-tile-check.json` 与 1 张截图到 `C:\Users\shipi\AI-work\crm-map-research-20261205\bd09_tile_verify.png`）：
- 使用开源 Leaflet + BD-09 CRS 投影配置，浏览器带 `referrerpolicy="no-referrer"` 直连免 AK 的 BD-09 栅格瓦片源（参照上轮抓包形态去掉 `ak` 参数实测验证可用性）；
- 在地图上标注已知 BD-09 地标（天府广场、万象城、春熙路、牛市口站），校验：
  1. 瓦片 HTTP 200 成功率与尺寸；
  2. 0 个人 AK / 0 控制台报错；
  3. 标注点与底图道路/地铁站视觉零偏移。

---

## 七、第一期验收门禁

1. **全量单元测试与集成测试 100% 通过**：
   - 脱敏红线门禁测试（脏数据注入测试：0 泄露原始编号、手机号、UCID、跟进、业主底价、具体楼层、A/B/C 级、外网呈现、Cookie/Token）。
   - 空间计算与聚合测试（R-Tree BBox、Haversine 半径、多边形射线判断、地铁距离、Z11–19 阈值）。
   - `public_code` 跨轮重建稳定性、图片 URL 规范化与 `is_photo_not_plan=1` 隐藏测试。
   - 窗口外 0 CRM 请求、POI 正/负缓存与单 IP 限流测试。
2. **本机真实样本构建与接口耗时实测**：
   - 用本机已有 `02_rental_deep_probe.json` 导入 `geo_master.sqlite3`（确认 24 区、商圈、17 条地铁线全量落库），并用本机 `services/crm_connector/run/` 样本归档 + 视觉库跑通 `build_public_map_index.py` 与全量 API 冒烟（落盘实测报告 `docs/client-map-phase1-acceptance.json`）。
3. **无回归影响**：不破坏工作区已有未提交改动；`services/client_map_finder` 测试集全绿。
