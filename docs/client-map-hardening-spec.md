# 客户版地图找房工具（client_map_finder）上线前加固整改规格书

> 对标文档：审核报告 `BeikeMicroservice-地图找房审核报告.md` 中的全部 5 项 P1 与 4 项 P2 问题。
> 核心工程原则：
> 1. 绝不使用个人地图 Key；绝不落盘房源图片和地图瓦片；绝不改动 `services/store_media/app/main.py`；绝不让 `crm_connector` 直接 `import` `client_map_finder` 内部模块。
> 2. 严禁触碰工作区其他无关未提交文件；改动严格收敛在 `services/client_map_finder/`、`services/crm_connector/`（仅地图管理相关文件）、`services/store_media/tests/unit/test_crm_archive_proxy.py` 与 `docs/client-map-hardening-*`。
> 3. 所有安全与一致性修复必须附带显式的**证伪/对抗测试用例**，绝不只测正向路径。

---

## 一、存储与权限边界彻底拆分（修 P1-4）

### 1. 三库物理隔离（8030 严禁接触原始 CRM 编号映射表）
- **`geo_master.sqlite3`（8030 严格只读 `mode=ro`）**：
  - 仅保存公开空间主数据（`geo_districts`, `geo_bizcircles`, `geo_subway_lines`, `geo_subway_stations`, `geo_communities`, `community_profiles`, `community_subway_edges`, `geo_meta`）；
  - 8030 进程的 `GeoMasterStore` 对 `geo_master.sqlite3` 以严格只读模式访问，不写入、不持有 `public_code_map`、`share_collections`、`poi_geo_cache`。
- **`internal_code_map.sqlite3`（独立内部映射库，仅 ETL 与 8020 看板可见）**：
  - 新增 `services/client_map_finder/app/infrastructure/internal_code_store.py`（类 `InternalCodeMapStore`），独占 `public_code_map(public_code PRIMARY KEY, biz_type, raw_listing_id, created_at, UNIQUE(biz_type, raw_listing_id))`；
  - 环境变量配置：
    * `client_map_finder`（仅 ETL 使用，**8030 Web 运行时 `create_app` 不实例化、不读取该库**）：`CMF_INTERNAL_CODE_MAP_DB_PATH`（默认 `run/internal_code_map.sqlite3`）；
    * `crm_connector`（8020 看板使用）：`CC_CLIENT_MAP_INTERNAL_CODE_MAP_DB_PATH`（默认同仓 `services/client_map_finder/run/internal_code_map.sqlite3`）；
  - 幂等迁移工具函数：ETL / 初始化时若旧 `geo_master.sqlite3` 中仍存在 `public_code_map` 表，将其安全迁移进 `internal_code_map.sqlite3` 后从 `geo_master.sqlite3` 中 `DROP TABLE IF EXISTS public_code_map`，确保 `geo_master.sqlite3` 物理上**不再包含任何原始 CRM 编号**。
- **`share_collections.sqlite3`（独立运行态分享与 POI 缓存库，8030 唯一可写库）**：
  - 新增 `services/client_map_finder/app/infrastructure/share_store.py`（类 `ShareRuntimeStore`），独占 `share_collections`（含新增字段 `expires_at TEXT`）与 `poi_geo_cache` 两张表；
  - 环境变量配置：
    * `client_map_finder`：`CMF_SHARE_DB_PATH`（默认 `run/share_collections.sqlite3`）；
    * `crm_connector`：`CC_CLIENT_MAP_SHARE_DB_PATH`（默认同仓 `services/client_map_finder/run/share_collections.sqlite3`）；
  - 同样支持一次性幂等迁移旧 `geo_master.sqlite3` 中的 `share_collections` 与 `poi_geo_cache` 行到新库并从 `geo_master.sqlite3` 移除旧表。

### 2. 公网分享来源由服务端写死（修 P1-4）
- 8030 公网 `POST /api/map/collections`：
  - `CreateCollectionRequest` 不允许客户端创建 `kind="agent_custom"`（若客户端显式传 `kind` 且不是 `"client_wishlist"`，直接返回 HTTP 422 拒绝；省略 `kind` 时默认 `"client_wishlist"`）；
  - 服务端内部固定写入 `kind="client_wishlist"`，并自动设置默认过期时间 `expires_at`（默认 90 天，可配 `CMF_CLIENT_SHARE_TTL_DAYS`）；
  - 仅 8020 管理端 `POST /api/v1/archive/client-map/collections` 可创建 `kind="agent_custom"`（默认不过期 `expires_at=NULL`）。

### 3. 8020 地图管理路由应用层统一鉴权（修 P1-4，OWASP API5）
- 在 `services/crm_connector/app/infrastructure/settings.py` 新增 `CC_CLIENT_MAP_ADMIN_TOKEN`（可选字符串）与 `CC_CLIENT_MAP_REBUILD_SCRIPT`（可选路径，便于生产独立指向离线建表脚本）。
- 在 `services/crm_connector/app/api/archive_dashboard.py` 为全部 7 条 `/api/v1/archive/client-map/*` 路由（含新增的按需二维码路由）挂上统一 FastAPI 依赖 `_require_client_map_admin(request)`：
  1. **若已配置 `CC_CLIENT_MAP_ADMIN_TOKEN`**：强制校验请求头 `X-Admin-Token` 或 `Authorization: Bearer <token>`（使用 `hmac.compare_digest` 恒时比较），缺失返回 HTTP 401，错误返回 HTTP 403（默认拒绝）。
  2. **若未配置 `CC_CLIENT_MAP_ADMIN_TOKEN`**：仅允许直连本机回环来源（`request.client.host` 为本机回环地址或 `testclient`）、**且禁止存在代理转发头**（`X-Forwarded-For` / `X-Real-IP` / `Forwarded`）、**且若有 `Origin` 头必须为回环来源**；任何非回环或带反代头的请求一律返回 HTTP 403（默认拒绝，防止误暴露公网反代）。
- `services/crm_connector/app/static/archive.html` 的 `#client-map` 页签适配：
  - 请求 `/api/v1/archive/client-map/*` 时若 `sessionStorage.getItem("cmf_admin_token")` 非空则自动附带 `X-Admin-Token` 头；
  - 若收到 HTTP 401/403，展示简洁的管理令牌输入解锁条（仅存 `sessionStorage`，不写入代码或 `localStorage`）；收到 404 时继续提示仅限 8020 本地隧道访问。
- `services/store_media/tests/unit/test_crm_archive_proxy.py` 追加新端点 `/api/v1/archive/client-map/collections/TEST1234/qr` 的 8080 拒绝转发断言。

---

## 二、ETL 发布防呆、跨进程锁、唯一临时文件与健康状态诚实化（修 P1-2、P1-1 诊断、P2-1）

### 1. 输入校验与防空/防骤降门禁
- `build_public_map_index` 新增显式参数与 CLI 选项：
  - `required_businesses: tuple[str, ...] = ("rental",)`（CLI 支持 `--require-businesses rental` 或 `rental,sale`，环境变量 `CMF_REQUIRED_BUSINESSES` 默认 `rental`）；
  - `max_drop_ratio: float = 0.5`（若现有 `output_db_path` 中某必需业务记录数 `>= 10`，而本次构建数量跌破上一版的 `1 - max_drop_ratio` 或直接归 `0`，直接抛 `IndexPublishAbortedError` 中止发布，保留原有效索引不替换）；
  - `allow_drop_override: bool = False`（仅 CLI 显式 `--allow-drop-override` 时允许豁免骤降拦截）；
  - 对 `required_businesses` 中的每一个业务：源 SQLite 路径**必须存在、可只读打开、且包含 `listing_current` 表**；缺失或损坏直接抛 `IndexSourceError`，绝不静默返回空列表覆盖旧库！
  - 对非必需业务：若显式传入了路径但路径不存在/缺表，同样明确拒绝静默忽略并抛 `IndexSourceError`；若未配置路径（`None` / 空串），才视为该业务未启用。
- 输出详细的 `BuildIndexReport` 覆盖与丢弃统计（直接服务 P1-1 核对）：
  - 分业务记录 `active_source_count`（源库 `is_active=1` 总数）、`published_count`（最终入索引数）、`geo_located_count`、`geo_coverage_pct`、以及 `dropped_reasons` 字典（`invalid_json`、`invalid_price`、`ineligible_status`、`blocked_image_host_count`、`fake_plan_filtered` 等），并写入 `index_meta`。

### 2. 跨进程排他文件锁与唯一临时文件（修 P2-1）
- 新增跨进程文件锁上下文管理器（POSIX 用 `fcntl.flock(..., LOCK_EX | LOCK_NB)`，Windows 用 `msvcrt.locking(..., LK_NBLCK, 1)`），锁文件路径固定为 `<output_db_path>.build.lock`。
- 无论是 CLI 定时任务还是 8020 看板触发 `rebuild_public_map_index`，均须获取同一跨进程锁；获取失败立即抛出 `IndexBuildLockedError`（8020 路由返回 HTTP 409）。
- `write_public_map_index_atomic` 的临时文件名改为 `f"{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"`，确保多进程或异常残留绝不碰撞，异常退出时自动清理自身临时文件并保留既有正式索引。

### 3. 健康接口诚实化（修 P1-2）
- `Settings` 新增 `required_businesses: tuple[str, ...] = ("rental",)`（`CMF_REQUIRED_BUSINESSES`）和 `max_index_age_seconds: int = 86400`（`CMF_MAX_INDEX_AGE_SECONDS`）。
- `MapFinderService.health()` 必须校验：
  1. `geo_master_ready` 与 `public_index_ready`；
  2. 每个 `required_businesses` 的在架索引数必须 `> 0`（若为 0 则追加 `"empty_required_business:<biz>"`）；
  3. 索引 `built_at` 存在且距离当前时间未超过 `max_index_age_seconds`（超时则追加 `"stale_index"`）；
  4. 只要 `degraded_reasons` 非空，`status` 必须为 `"degraded"`（绝不对空索引或过期索引返回 `"ok"`）。

---

## 三、公网发布资格、图片域名白名单、分享配置白名单与阻断型脱敏门禁（修 P1-3）

### 1. 显式发布资格与 HTTPS 图片域名白名单
- 在 `services/client_map_finder/app/domain/sanitize.py` 新增：
  - `ALLOWED_IMAGE_HOSTS: frozenset[str] = frozenset({"img.ljcdn.com"})`
  - `normalize_cdn_base_url(raw_url)` 强制校验：解析后协议必须为 `https`（相对路径和 `//` 仅补全至允许的 CDN 主机；对显式 `http` 且主机在白名单内的可升级为 `https`；对任何**非白名单主机**或非法协议如 `javascript:` / `data:` 一律返回 `None` 拒绝外发！）。
  - 独立函数 `check_listing_publish_eligibility(biz_type, payload, lst, det, head, del_status_text) -> tuple[bool, str | None]`：
    * 明确拦截停售/失效/已成交/已租/暂不推荐/内部屏蔽等非可展示状态（如 `del_status_text` 命中 `失效|成交|已租|下架|撤销|无效|冻结` 或明确 `is_hidden`/`forbidden` 标记），返回 `(False, reason)` 记入 `dropped_reasons`。

### 2. 结构化分享配置白名单（替代自由字典黑名单）
- 在 `services/client_map_finder/app/api/schemas.py` 新增严格白名单模型 `CollectionConfigSchema(BaseModel)`（`model_config = ConfigDict(extra="forbid")`）：
  - 仅允许字段：`zoom: int | None`、`center: LatLngSchema | None`、`district_id: str | None`、`district_name: str | None`、`biz_circle: str | None`、`community_key: str | None`、`subway_line_id: str | None`、`subway_line_name: str | None`、`subway_station_id: str | None`、`subway_station_name: str | None`、`max_subway_distance_m: int | None`、`circle: ShareCircleSchema | None`、`polygon: list[LatLngSchema] | None`、`filters: ListingFiltersSchema | None`。
- 8030 `CreateCollectionRequest.config` 使用 `CollectionConfigSchema`（未知字段或敏感字段直接被 Pydantic 422 拒绝）；8020 管理端 `client_map_admin.py` 同样做同等严格字段白名单投影（仅保留上述允许键与子键）。

### 3. 阻断型脱敏门禁接入真实发布与分享写入路径
- 在 `write_public_map_index_atomic` 执行 `os.replace` 之前，强制对全部即将写入的 `listings`（逐条校验公开编码格式、图片域名白名单、无手机号/Cookie/Token/具体楼层/A-B-C级/外网呈现）、`community_rows` 与 `fts_rows` 运行发布前脱敏门禁 `assert_publish_payload_clean(...)`；
- 任何一条命中泄露，立即抛 `SanitizationGateError`（仅输出泄露类别与条数汇总，绝不打印敏感原文），删除临时文件、保留旧有效索引；
- 在 8030 `MapFinderService.create_collection` 与 8020 `create_custom_collection` / `update_collection` 落库前，强制运行 `scan_sensitive_leaks`，命中则拒绝写入返回 HTTP 400。

---

## 四、行政区 + 地铁 + 多条件统一交集语义（修 P1-5）

1. **后端 `/api/map/bubbles` 支持全量交集筛选**：
   - `BubblesRequest` 新增 `district_id: str | None = None`、`biz_circle: str | None = None`、`community_key: str | None = None`；
   - `MapFinderService.query_bubbles` 与 `PublicIndexStore.query_bubbles` 同时接收并按 **AND 交集** 施加 `district_id`、`biz_circle`、`community_key`、`subway_line_id`/`subway_station_id`、`circle`、`polygon`、`bounds` 与 `filters`；
   - `query_listings` 同样保持严格 AND 交集语义。
2. **前端唯一共用条件构建器（`services/client_map_finder/app/static/js/app.js`）**：
   - 抽离 `buildSharedFilterScope()`：一次性产出 `{ biz_type, filters, district_id, biz_circle, community_key, subway_line_id, subway_station_id, max_subway_distance_m, circle, polygon }`，不再使用 `if/else if` 互斥丢条件；
   - `buildBubblesPayload()` 与 `buildListingsPayload()` 共同展开 `buildSharedFilterScope()`；
   - `applyCollectionIfPresent()` 恢复同时含 `district_id` 和 `subway_line_id` 的定制短链时，地图气泡请求与房源列表请求发出完全一致的交集条件。

---

## 五、竞态修复、性能优化与底图可配置降级（修 P2-2、P2-3、P2-4）

1. **分页竞态与稳定排序（修 P2-2）**：
   - `api.js` 中 `fetchListings` 始终接入统一 `listings` 通道的 `AbortController`（新条件/视野变化会立刻中止正在翻页的旧请求）；
   - `app.js` 新增单调递增 `listingsQuerySeq`：每次触发新列表查询或翻页都绑定当前 `seq`，响应回来若 `seq !== listingsQuerySeq` 直接忽略；`onLoadMore()` 传 `nextPage = state.page + 1`，**仅在请求成功且 `seq` 匹配后**才把 `state.page = nextPage`（失败绝不提前推进页码）；
   - `public_index_store.py` 的 `order_map` 全部 5 条排序末尾追加 `, public_code ASC` 作为稳定末级排序键。
2. **画圈预裁剪、分享治理与管理端分页按需二维码（修 P2-3）**：
   - `query_bubbles` 与 `query_listings` 传入 `polygon` 时，先计算多边形外接矩形 `poly_bounds` 并结合 `rtree_community_keys_in_bounds(poly_bounds)` 预缩小候选集，再做精确射线判定；
   - `ShareRuntimeStore.get_share_collection` 跳过过期记录（`expires_at IS NOT NULL AND expires_at <= now`）；浏览计数改为**内存缓冲节流刷新**（默认每 30 秒或累积 10 次批量刷盘，不阻塞每次读请求同步锁写 SQLite；支持测试传入 `flush_interval_sec=0` 立即刷盘验证），同时提供 `purge_expired_collections()` 清理过期分享；
   - 8020 管理端 `GET /api/v1/archive/client-map/collections` 新增 `page`（默认 1）、`page_size`（默认 20，最大 100）、`include_qr`（默认 **`false`**）；新增按需二维码路由 `GET /api/v1/archive/client-map/collections/{short_id}/qr`；`archive.html` 列表刷新只拉轻量分页数据，用户点「查看二维码」时再按需请求 `/qr`。
3. **底图瓦片可配置 + 失败降级（修 P2-4）**：
   - `Settings` 新增 `tile_url_template`（`CMF_TILE_URL_TEMPLATE`，默认现有免 Key BD-09 模板）和 `tile_subdomains`（`CMF_TILE_SUBDOMAINS`，默认 `0123`），通过 `GET /api/map/init` 的 `tile_config` 下发给前端；
   - `bd09.js` 与 `map_engine.js` 使用 `initData.tile_config` 动态构造瓦片图层，并监听 `tileerror`：连续失败达到阈值（如 4 张）时在地图区显示友好降级提示横幅（「底图加载受限，可继续使用左侧房源列表与筛选」），恢复加载时自动隐藏，确保找房列表完全可用。

---

## 六、强制验证与对抗测试门禁

1. **必须新增并全部通过的对抗/边界回归测试**：
   - **P1-2 防空/防骤降 + 健康诚实化**：有效索引（20条）后传入缺失路径 / 缺表库 / 数量骤降（20→2）三次均中止发布且旧索引完好保留；必需业务为 0 或索引超期时 `/api/v1/health` 返回 `status="degraded"` 与具体 `degraded_reasons`。
   - **P1-3 发布门禁与白名单**：构造含脏手机号 / 非白名单图片域名 / 不可发布状态房源的源库，验证非白名单图片全部置空、不可发布房源被剔除并记入 `dropped_reasons`、注入泄露触发 `SanitizationGateError` 阻断发布；分享接口传入未白名单 `config` 字段返回 422。
   - **P1-4 三库隔离与权限对抗**：验证迁移后 `geo_master.sqlite3` 中不含 `public_code_map` 表且 8030 只读访问；匿名向 8030 `POST /api/map/collections` 传 `kind="agent_custom"` 被拒绝（422）；向 8020 全部 7 条 `/api/v1/archive/client-map/*` 路由发送带 `X-Forwarded-For` 或错误/缺失 `X-Admin-Token` 的请求全部返回 401/403，正确令牌返回 200；8080 (`store_media`) 对全部 7 条路由均拒绝转发。
   - **P1-5 交集语义 3 房对抗测试**：构造 3 套房（A 符合区+地铁、B 仅符合区、C 仅符合地铁），验证 `/api/map/bubbles`、`/api/map/listings` 与重新打开含区+地铁的定制短链三者完全一致，仅命中房源 A。
   - **P2-1 / P2-2 / P2-3 / P2-4 测试**：跨进程锁占用返回 409、唯一临时文件名清理、多边形 R-Tree 预裁剪命中一致、排序稳定键 `public_code ASC`、分享过期与节流刷盘、8020 列表默认不返回 `qr_svg` 且 `/qr` 按需返回 SVG、`/api/map/init` 下发 `tile_config`。
2. **本机真实样本迁移与重跑验收**：
   - 将本机 `services/client_map_finder/run/` 迁移为三库（`geo_master.sqlite3`、`internal_code_map.sqlite3`、`share_collections.sqlite3`）并重跑 `build_public_map_index.py`（核实 `geo_master.sqlite3` 中已无 `public_code_map`），全量复跑三处 `pytest` 与 Playwright 端到端验收（涵盖交集定制短链、快速切筛选不串分页、8020 按需二维码与鉴权拦截），落盘脱敏验收报告 `docs/client-map-hardening-acceptance.json`。
