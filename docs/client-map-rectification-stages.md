# 客户地图找房上线整改阶段记录

- 工作区：`BeikeMicroservice`
- 审核基线：`9fb64cc`（保留既有 172 项修改和未跟踪文件；`services/client_map_finder/deploy` 与发布说明由另一任务负责，本文件仅记录应用代码与测试整改阶段）
- 环境验证工具：`services/crm_connector/.venv/Scripts/python.exe`（`pytest`）

## 阶段总览

| 阶段 | 内容 | 状态 | 备注 |
| --- | --- | --- | --- |
| 0 | 基线核查与测试预跑 | 已完成 | `client_map_finder` 32 passed；`crm_connector` 定向 12 passed；`store_media` proxy 5 passed |
| 1 | 房源编号统一与双字母表/双表兼容 | 已完成 | 统一生成字母表为 `23456789ABCDEFGHJKLMNPQRSTUVWXYZ`，兼容 Crockford `0/1` 及 `code_map`/`public_code_map` 双表；新增合成普通列表卡片测试通过（34 + 13 passed） |
| 2 | 发布资格、独立图片授权与原子按需归档 | 进行中 | 独立批准清单（fail-closed）、热缓存/短链即时撤回、单事务按需补档 |
| 3 | 就绪检测与公网最小暴露 | 待开始 | `/api/v1/ready`、营业/休眠区分、脱敏公网健康响应 |
| 4 | 统一实时地图与列表 + 前端/生产设置 | 待开始 | 同源授权池聚合/跨页稳定排序、扫描范围标识、生产模式禁回环 |
| 5 | 全量回归与 E2E 验收 | 待开始 | 各服务 pytest + `verify_live_map_e2e.py`（临时目录 + 假 CRM） |

## 阶段 0：基线检查记录

- `AGENTS.md`：停止 Hermes 联动维护，继续维护 8020 / 8030 HTTP/MCP 接口。
- 基线测试结果（改动前）：
  - `services/client_map_finder`: `..\crm_connector\.venv\Scripts\python.exe -m pytest -q` -> `32 passed`
  - `services/crm_connector`: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_live_map_bridge.py tests/unit/test_client_map_admin.py -q` -> `12 passed`
  - `services/store_media`: `..\crm_connector\.venv\Scripts\python.exe -m pytest tests/unit/test_crm_archive_proxy.py -q` -> `5 passed`
