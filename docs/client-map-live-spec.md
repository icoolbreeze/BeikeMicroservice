# 客户版地图找房：实时地图 + 点击详情读穿顺带归档（严格 09:00–21:00 北京时间）工程规格书

> 核心目标：
> 1. **地图气泡与房源列表 100% 实时请求 CRM**（租房 + 二手房），绝不展示离线归档中的过期/下架幽灵房源。
> 2. **点击房源详情采用「本地归档优先 → 未命中实时拉 CRM 并顺带归档」**（Read-Through & Lazy Archiving）：后续再次访问同一房源直接读归档（0 CRM 请求），新归档的房源自动进入现有双视觉识别管线队列。
> 3. **严格时间窗口护栏**：仅允许在 **09:00–21:00（`Asia/Shanghai` 北京时间，左闭右开 `09:00:00 <= t < 21:00:00`）** 期间向 CRM 发起任何实时请求；夜间 `21:00–09:00` 对 CRM 严格 **0 请求**，但已归档的房源详情与心愿单仍可只读查看。
> 4. **安全与隔离红线不变**：`8030`（`client_map_finder`）依然零 CRM 凭证、零接触 `internal_code_map.sqlite3` 与生产归档库；所有实时转发、转码、脱敏、视觉挂接与顺带归档全部收口在 `127.0.0.1:8020` 内部接口；`services/store_media/app/main.py`（8080 公网入口）严禁改动且严禁转发任何 `/api/v1/internal/live-map/*` 路由；零个人地图 Key，零图片与瓦片落盘。

---

## 一、CRM 端实时地图与按需归档服务（`services/crm_connector/`）

### 1. 配置扩展（`app/infrastructure/settings.py` & `.env.example`）
新增以下环境变量（默认值安全可用）：
- `CC_LIVE_MAP_ENABLED`（默认 `true`）
- `CC_LIVE_MAP_INTERNAL_TOKEN`（独立于 `CC_CLIENT_MAP_ADMIN_TOKEN`，用于 `8030 -> 8020` 内部鉴权）
- `CC_LIVE_MAP_WINDOW_START`（默认 `09:00`）
- `CC_LIVE_MAP_WINDOW_END`（默认 `21:00`）
- `CC_LIVE_MAP_UPSTREAM_MAP_RPM`（全局地图/列表上游 CRM 硬限流，默认 `30` 次/分）
- `CC_LIVE_MAP_UPSTREAM_DETAIL_RPM`（全局按需详情上游 CRM 硬限流，默认 `15` 次/分）
- `CC_LIVE_MAP_DISTRICT_CACHE_SECONDS`（区级气泡内存缓存 TTL，默认 `180` 秒）
- `CC_LIVE_MAP_BIZCIRCLE_CACHE_SECONDS`（商圈气泡内存缓存 TTL，默认 `120` 秒）
- `CC_LIVE_MAP_COMMUNITY_CACHE_SECONDS`（小区气泡内存缓存 TTL，默认 `60` 秒）
- `CC_LIVE_MAP_LISTINGS_CACHE_SECONDS`（房源列表内存缓存 TTL，默认 `60` 秒）

### 2. 暴露买卖地图气泡能力（`app/application/service.py`）
- 在 `ConnectorService` 补齐 `sale_map_bubbles(self, filters: SaleMapBubbleFilters) -> tuple[SaleMapBubble, ...]`（复用现有 `self._require_ready()` 与 `self._crm_client.sale_map_bubbles(filters)`）。

### 3. 安全按需写库方法（`rental_archive_store.py` & `sale_archive_store.py`）
为 `RentalArchiveStore` 与 `SaleArchiveStore` 各新增独立方法 `upsert_on_demand_row(row, *, now: datetime) -> UpsertOutcome`：
- **严禁干扰后台常驻归档线程的 `deactivate_unseen` 下架逻辑**：
  - 若 `listing_id` 已存在：仅合并 `payload_json`（保留既有字段与已有 `detail`）、更新 `content_hash` / `last_seen_at` / `is_active = 1` / 非空 `community` / 非空 `del_type`，**绝不覆盖原有的 `last_seen_run_id`、`district_id`（已有值时）与 `price_band`**；内容变更时追加一条 `listing_snapshot`（`captured_run_id=NULL`）。
  - 若 `listing_id` 不存在：插入新行，`last_seen_run_id = NULL`、`price_band = NULL`、`detail_status = 'none'`、`is_active = 1`，并写入首条 `listing_snapshot`。
- 确保按需落盘的房源被 `archive-vision` 与 `archive-photo-vision` 自动纳入后续视觉扫描。

### 4. 核心实时桥接与读穿归档模块（新增 `app/application/live_map_bridge.py`）
严格解耦，**绝不 `import` `services/client_map_finder` 内部 Python 模块**；仅通过 stdlib `sqlite3` 操作 `internal_code_map.sqlite3`、`geo_master.sqlite3` 与 `archive_vision.sqlite3`（只读），调用 `ConnectorService` 与 `RentalArchiveStore` / `SaleArchiveStore`。

#### (A) 严格时间窗口 + 并发保护 + 风控限流
- **09:00–21:00 北京时间门禁**：`is_within_live_window(now_dt, start, end)`（`09:00:00 <= local_time < 21:00:00`）。窗口外任何需要调 CRM 上游的请求立即抛出 `LiveMapWindowClosedError`（HTTP `503`，`code="OUTSIDE_CRM_WINDOW"`），确保 **0 上游请求**。
- **Singleflight 并发合并**：针对同一缓存键（气泡/列表）及同一 `(biz_type, raw_listing_id)`（按需详情），并发请求共享同一个底层上游调用，防止击穿。
- **全局上游滑动窗口限流**：地图/列表与按需详情分别受 `CC_LIVE_MAP_UPSTREAM_MAP_RPM`、`CC_LIVE_MAP_UPSTREAM_DETAIL_RPM` 保护，超限抛出 `LiveMapRateLimitedError`（HTTP `429`，`code="CRM_UPSTREAM_RATE_LIMITED"`）。
- **视口网格对齐与短时内存缓存**：
  - Z11–13（`district`）：按全城范围（成都固定外接框 `min_lat=30.05, max_lat=31.45, min_lng=102.95, max_lng=104.95`）+ 筛选条件缓存 `180s`；
  - Z14–15（`bizcircle`）：BBox 坐标按 `0.01°` 取整对齐，缓存 `120s`；
  - Z16+（`community`）：BBox 坐标按 `0.002°` 取整对齐，缓存 `60s`；
  - 房源列表：按规范化请求指纹缓存 `60s`。

#### (B) 实时地图气泡（`query_bubbles`）— 严禁读归档
- 根据 `zoom` 映射层级：`<=13 -> district`、`14..15 -> bizcircle`、`>=16 -> community`。
- **租房 (`biz_type="rental"`)**：
  - 将客户端基础筛选（`price_min/max`、`bedrooms`、`rent_mode`、`area_min/max`、`orientation`、`fitment`、`floor_band`/`exclude_floor_bands`、`is_trusteeship`）翻译为 CRM 租赁地图 `condition_tokens`；
  - 调 `svc.rental_map_bubbles(RentalMapBubbleFilters(...))`；
  - 若传了 `district_id` / `biz_circle` / `community_key` / `subway_line_id` / `subway_station_id` / `circle` / `polygon`，按 **AND 交集**对实时返回的气泡做精确空间过滤（地铁通过 `geo_master.sqlite3` 的 `community_subway_edges` 匹配小区或按站点坐标 Haversine 过滤，多边形用射线法，圆用 Haversine）。
- **二手 (`biz_type="sale"`)**：
  - 将基础筛选翻译为买卖地图 `filters` 字典，调 `svc.sale_map_bubbles(SaleMapBubbleFilters(...))`；
  - 同样支持 `district_id` / `subway` / `circle` / `polygon` 的 AND 交集过滤。
  - 注意：买卖气泡响应 JSON 中的 `bubble.count` 为真实数值，`bubble.unit_price` 为均价（元/平），前端卡片按统一口径呈现。
- **被动沉淀新小区坐标**：在 `community` 级气泡返回后，对具备有效 `(lat, lng)` 且尚未入库的小区，异步/非阻塞顺手写入 `geo_master.sqlite3`（`overwrite_coords=False`），0 额外上游请求。
- 返回结果带 `"source": "live_crm"`，并经脱敏清洗（绝不返回内部字段）。

#### (C) 实时房源列表（`query_listings`）— 严禁读归档、默认过滤车位/车库
- **空间与交集解析**：
  - 同步支持 `district_id`、`biz_circle`、`community_key`、`bounds`、`circle`、`polygon`、`subway_line_id`、`subway_station_id` 的 **AND 交集**：
    - 当存在 `circle` / `polygon` / `bounds(Z>=16)` / `subway` 且未指定单一 `community_key` 时，先通过实时 `community` 级气泡（命中 60s 缓存）取得范围内的实时小区 ID 集合，再与 `district_id` / 地铁小区集合求交集，截断至上限 100 个小区 ID（保留 `community_ids_truncated` 标记）传入 CRM 列表查询；
    - 指定 `community_key` 时直接用该小区 ID（去掉可能的 `name:` 前缀兜底关键词）查 CRM；
    - 仅指定 `district_id` 时直接传给 CRM 行政区参数（租房 `condition_filters=("districtId", district_id)`，二手 `district_id=district_id`）。
- **上游查询与过滤**：
  - **租房**：调 `svc.search_rental_listings(RentalListingFilters(scope="all", ...))`；
  - **二手**：调 `svc.search_sale_listings(SaleListingFilters(scope="all", ...))`；
  - **默认过滤车位/车库**：剔除 `stat_function` / `community` / 房源类型明确属于车库/车位，或 `archive_vision.sqlite3` 标记 `is_parking == 1` 的记录；
  - **AI 视觉左连接与精筛**：
    - 批量只读查询 `archive_vision.sqlite3`（`listing_vision` + `listing_photo_vision`），为每条实时房源挂上 `vision_highlights`、`vision_notices`，并对 `is_photo_not_plan == 1` 强制置空 `floor_plan_url`；
    - 若请求携带任意 AI 视觉筛选条件（如 `has_balcony`、`toilet_type`、`has_bright_bathroom`、`has_garden`、`exclude_fake_plan` 等），对实时拉回的房源执行二次交集过滤（最多向 CRM 顺序翻取 3 页以凑足单页，避免 QPS 放大），严格保证结果既「此刻真实在架」又「命中视觉条件」。
- **防跳单转码 + 列表元数据缓存**：
  - 通过 `internal_code_map.sqlite3` 将每条 `(biz_type, raw_listing_id)` 转为永久稳定的 `public_code`（`CD-R-XXXXXXXX` / `CD-S-XXXXXXXX`），对外绝不暴露原始 CRM 编号；
  - 将每条实时列表行的关键元数据（`raw_listing_id`、`del_type`、`price_num`、`community`、`district_id`、`biz_circle`、`title_image_url`、`floor_plan_image_url`、`area_sqm`、`layout` 等）写入 15 分钟 TTL 的内存字典 `_live_row_cache`，供点击详情时对比价格与顺带归档使用；
  - 图片 URL 强制走 `https://img.ljcdn.com` 白名单与尺寸后缀规范化，响应前执行脱敏门禁校验。

#### (D) 点击详情读穿归档 + 顺带归档（`get_listing_detail`）
1. 用 `public_code` 查 `internal_code_map.sqlite3` 拿到 `(biz_type, raw_listing_id)`，未找到返 `None`（404）。
2. 查本地生产归档库（`rental_archive_store.get_listing(raw_id)` 或 `sale_archive_store.get_listing(raw_id)`）及内存 `_live_row_cache`：
   - **新鲜归档命中**：若本地存在记录、且 `detail_status == 'complete'`、且 `detail_captured_at` 在 TTL（默认 14 天）内、且与 `_live_row_cache` 中最新实时价格无冲突 → **直接读本地归档组装脱敏详情返回，0 CRM 请求，`detail_source = "archive_hit"`**（全天 24 小时均可用！）。
   - **未归档 / 过期 / 价格已变**：
     - 先判断当前是否处于 **09:00–21:00（北京时间）**：
       - **窗口外**：若本地有历史已归档详情（即使略过期），返回该归档详情并标注 `detail_source = "archive_stale_outside_window"`（0 CRM 请求，保障夜间心愿单可看）；若本地完全没有归档详情，抛出 `LiveMapWindowClosedError`（HTTP `503`，0 CRM 请求）。
       - **窗口内**：走 per-listing Singleflight 锁 + 全局详情限流桶 → 实时拉取 CRM 详情 → 经现有 `sanitize_archive_payload` / `sanitize_sale_archive_payload` 清洗 → 调用 `upsert_on_demand_row` + `mark_detail(status="complete")` **顺带归档写入本地生产归档库** → 记入 `daily_counters` 与 `crawl_log(kind="on_demand_detail")` → 挂接 `archive_vision.sqlite3` 视觉标签与 `geo_master.sqlite3` 小区档案/最近地铁 → 返回正向白名单脱敏详情并标注 `detail_source = "live_archived"`。
3. **强制对外脱敏门禁**：无论 `archive_hit` 还是 `live_archived`，组装完成后均强制过 `scan_sensitive_leaks`（确保 0 原始编号、0 手机号、0 `follows`、0 维护人/门店、0 业主底价、0 具体楼层、0 HQI/A-B-C 级/外网呈现、仅 `https://img.ljcdn.com` 图片域名）。

#### (E) 其他支撑方法
- `get_listings_by_codes(public_codes)`：为分享清单与心愿单回显房源卡片，优先从 `_live_row_cache` 或本地归档库投影脱敏卡片（0 CRM 请求），确保刚点击/收藏的新房源立刻可建分享短链。
- `suggest_live(query, biz_type)`：仅在 `09:00–21:00` 窗口内且受全局限流保护时，调用 `rental_map_suggest` / `sale_map_suggest` 解析冷门地标，脱敏后返回给 `8030` 写入 `poi_geo_cache` 永久复用。
- `health()`：返回 `within_window`、窗口时段、`crm_connection_state`、实时缓存统计与按需归档计数。

### 5. 内部路由与鉴权（新增 `app/api/live_map_router.py`，挂载于 `app/main.py`）
- 路由前缀 `/api/v1/internal/live-map`（全部 `Cache-Control: no-store`），挂统一内部鉴权依赖 `_require_live_map_internal`:
  - 若配置 `CC_LIVE_MAP_INTERNAL_TOKEN`：强制校验 `X-Internal-Token`（恒时比较），缺返 401、错返 403；
  - 未配置时仅允许本机回环直连且禁止存在 `X-Forwarded-For` / `X-Real-IP` / `Forwarded`。
- 6 条端点：
  - `GET /api/v1/internal/live-map/health`
  - `POST /api/v1/internal/live-map/bubbles`
  - `POST /api/v1/internal/live-map/listings`
  - `POST /api/v1/internal/live-map/detail`
  - `POST /api/v1/internal/live-map/listings-by-codes`
  - `GET /api/v1/internal/live-map/suggest`
- `services/store_media/app/main.py` **零改动**，并在 `services/store_media/tests/unit/test_crm_archive_proxy.py` 追加断言确保 8080 拒绝全部 `/api/v1/internal/live-map/*` 路由。

---

## 二、客户端服务与前端改造（`services/client_map_finder/`）

### 1. Live Mode 客户端与服务层接入
- 新增 `app/infrastructure/live_crm_client.py`（类 `LiveCrmMapClient`）：封装对 `CMF_LIVE_CRM_BASE_URL` 的只读 HTTP 调用（带 `X-Internal-Token`、超时控制与错误码透传 `OUTSIDE_CRM_WINDOW` / `CRM_AUTH_REQUIRED` / `CRM_UPSTREAM_RATE_LIMITED` / `CRM_UPSTREAM_UNAVAILABLE`）。
- `app/infrastructure/settings.py` 新增 `CMF_LIVE_CRM_BASE_URL`、`CMF_LIVE_CRM_INTERNAL_TOKEN`、`CMF_LIVE_CRM_TIMEOUT_SECONDS`。
- `app/application/map_service.py` 与 `app/api/router.py`：
  - 当 `live_crm_client` 已配置（Live Mode）：
    - `query_bubbles`、`query_listings` **100% 走 `live_crm_client`，绝不回退读 `public_index`**；
    - `get_listing_detail` 走 `live_crm_client.get_listing_detail`（由 `8020` 执行归档命中优先 → 窗内读穿实时拉取顺带归档 → 窗外已归档可读/未归档报 503）；
    - `suggest` 优先查本地 `geo_master` 静态空间名（区/商圈/地铁站/已知小区）+ `share_store` 正/负 POI 缓存；未命中且在 `09:00–21:00` 窗口内走 `live_crm_client.suggest` 并永久缓存；
    - `create_collection` / `get_collection` 通过 `live_crm_client.get_listings_by_codes` 校验与回显 `pinned_codes`，支持把任意实时浏览到的房源加入分享/心愿单；
    - `health()` 报告 `mode: "live_crm"`、`within_window`、实时桥接健康状态（Live Mode 下不强依赖 `public_map_index.sqlite3`）。
  - 当 `live_crm_client` 未配置（Offline Mode）：保持既有 `public_index` 逻辑 100% 兼容，所有 30 项既有测试不破坏。
  - `router.py` 将 `LiveMapUpstreamError` 精确映射为对应 HTTP 状态码（`503`/`429`/`502`）与结构化 `detail={"code": ..., "message": ...}`。

### 2. 前端优雅体验适配（`app/static/js/`）
- `api.js`：解析并保留 `err.code`（来自 `body.detail.code`）与可读 `err.message`。
- `app.js` / `list_drawer.js` / `detail_drawer.js`：
  - 当 `/api/map/bubbles` 或 `/api/map/listings` 返回 `OUTSIDE_CRM_WINDOW` 时，清空旧气泡，在列表区与地图顶部显示温和清晰的夜间休眠提示（`🌙 实时找房开放时间为每日 09:00–21:00（北京时间），当前处于夜间休眠时段；您仍可打开右上角「心愿单」查看已归档房源详情`），不弹报错堆栈；
  - 当返回 `CRM_AUTH_REQUIRED` / `CRM_UPSTREAM_RATE_LIMITED` / `CRM_UPSTREAM_UNAVAILABLE` 时给出友好提示与「重新加载」按钮；
  - 详情抽屉底部增加轻量状态提示（例如已核实实勘档案 vs 刚实时同步），不泄露任何内部术语。

---

## 三、全量验收与对抗测试门禁

1. **`services/crm_connector/tests/unit/test_live_map_bridge.py`**（必须覆盖）：
   - 窗口精确边界：`08:59:59`、`21:00:00`（`Asia/Shanghai`）拒绝气泡、列表与未归档详情并返回 `OUTSIDE_CRM_WINDOW`（0 CRM 调用）；`09:00:00`、`20:59:59` 放行；
   - 严禁归档回退：即使本地归档库有大量房源，窗口外或 CRM 鉴权失败时气泡/列表返回错误，绝不返回归档房源；
   - 普租（`del_type=2`）、托管（`del_type=5`）、二手（`del_type=1`）点击详情读穿与顺带归档：首次点击拉 CRM + 写入归档库（`detail_status='complete'`）+ **保留已有行的 `last_seen_run_id` 与 `price_band`** + 记入 `crawl_log(kind='on_demand_detail')`；二次点击（含窗口外 22:30！）直接返回 `archive_hit` 且 **0 CRM 调用**；
   - Singleflight 并发压测：5 线程同时点击同一套未归档房源仅发起 **1 次** 上游详情调用；
   - 默认过滤车位/车库、区+地铁交集语义、AI 视觉叠加与假户型图隐藏、全局限流 429、内部鉴权 401/403 与 0 敏感字段泄露。
2. **`services/client_map_finder/tests/unit/test_live_mode.py`**：
   - 验证 Live Mode 下 `8030` 零接触 `internal_code_map.sqlite3`、实时租/售气泡与列表透传、详情读穿与窗口外错误传播、实时心愿单分享创建与恢复、Live Health 输出。
3. **`services/store_media/tests/unit/test_crm_archive_proxy.py`**：
   - 追加全部 6 条 `/api/v1/internal/live-map/*` 路由经 8080 请求被拒绝且 0 上游转发的断言。
4. **Playwright 实机双端验收（`services/client_map_finder/scripts/verify_live_map_e2e.py`）**：
   - 启动带合成模拟上游 CRM 的本地 `crm_connector`（8020）+ Live Mode `client_map_finder`（8030），验证：
     - 日间窗口（14:00 CST）：全城多区实时租房 & 实时二手房气泡同时饱满展示（切换租/买均有真实数据）、无车位干扰、首次点击详情触发顺带归档（`live_archived`）、二次点击命中本地归档（`archive_hit`，上游详情计数不增加）；
     - 夜间窗口（22:30 CST）：打开 `/map` 友好展示夜间休眠提示且 0 CRM 调用，打开心愿单查看已归档房源详情正常展示（0 CRM 调用）；
     - 0 控制台/JS 报错、0 敏感泄露、0 AK/Referer；落盘脱敏验收报告 `docs/client-map-live-mode-acceptance.json`。
