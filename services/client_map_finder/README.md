# client_map_finder

客户版地图找房工具第一期独立只读微服务（租房普租/省心租 + 二手房，BD-09 坐标系）。

## 隔离原则

- 独立进程与存储边界，不持有 CRM 凭证，不导入 `crm_connector` 内部模块。
- 严禁使用任何个人高德/百度地图 Key；严禁落盘房源图片或地图瓦片。
- 仅读取本地永久空间主库 `geo_master.sqlite3` 与原子替换的只读派生检索库 `public_map_index.sqlite3`。
- 所有公网接口与派生库均经过正向白名单脱敏与红线守卫校验。

## 目录结构

- `app/domain/`: 领域模型、BD-09 空间数学（Haversine、多边形射线、缩放聚层级、地铁最近 3 站）、正向白名单脱敏器与图片 CDN 外链规范化
- `app/infrastructure/`: 配置、`geo_master` 永久主库 Store、`public_map_index` 派生索引 Store（R-Tree + FTS5）、内存滑动窗口限流器
- `app/application/`: 地图只读查询与选房短链服务编排
- `app/etl/`: 离线 ETL CLI（`seed_geo_static`、`sync_community_geo`、`build_public_map_index`）
- `app/api/`: FastAPI 路由、Pydantic 契约与依赖注入
- `app/main.py`: FastAPI 应用工厂

## 快速运行

```bash
cd services/client_map_finder
# 1. 导入静态空间骨架（24区、商圈、17条地铁线及站点）
python -m app.etl.seed_geo_static --from-capture-json <path_to_probe_json>

# 2. 导入抓包小区坐标并计算社区-地铁边
python -m app.etl.sync_community_geo --from-capture-json <path_to_probe_json>

# 3. 离线只读构建 public_map_index.sqlite3
python -m app.etl.build_public_map_index \
  --rental-db ../crm_connector/run/rental_archive.sqlite3 \
  --sale-db ../crm_connector/run/sale_archive.sqlite3 \
  --vision-db ../crm_connector/run/archive_vision.sqlite3

# 4. 启动服务
uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8030
```

## 核心接口

- `GET /api/v1/health`
- `GET /api/map/init`
- `POST /api/map/bubbles`
- `POST /api/map/listings`
- `GET /api/map/listings/{public_code}`
- `GET /api/map/suggest`
- `POST /api/map/collections` & `GET /api/map/collections/{short_id}`
