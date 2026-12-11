# BeikeMicroservice

面向房产经纪公司内部工具的多服务 Monorepo。每个业务服务独立开发、测试、构建和部署，共享工程规范而不共享业务数据。

## 当前服务

| 服务 | 端口 | 状态 | 能力 |
| --- | --- | --- | --- |
| `property_verification` | 8000 | 开发中 | 房源证件字段提取与授权渠道核验 |
| `store_media` | 8010 | 可运行 | 门店图片/视频发布、房源轮播、区域与门店级 RBAC |
| `crm_connector` | 8020 | 开发中 | 员工专属 CRM MCP Connector，封装 ke.com SSO 认证与租赁房源查询；另附 `crm-authd` CLI 于本地 `8021` 端口管理认证 |

`store_media` 的管理页面位于 `/`，门店展示页面位于 `/display.html?store_id=<门店标识>`。详见 [服务说明](services/store_media/README.md)。
`crm_connector` 的认证链路、`crm-authd` CLI 与端点契约详见 [服务说明](services/crm_connector/README.md)。

## BeikeMicroservice 管理工作台（本机单一入口）

日常使用通过以下任一方式打开本机管理工作台（仅限本机回环使用）：

```powershell
# 1. 刷新工作台并打开（复用或按需建立 :8020/:18020 与 :18080 隧道；:18025 冲突自动使用 :18026）
powershell -ExecutionPolicy Bypass -File scripts\open_architecture_dashboard.ps1
# 或双击桌面「BeikeMicroservice 管理工作台」快捷方式（指向 scripts\open_architecture_dashboard.vbs）

# 2. 房源归档入口（确保 :8020/:18020 隧道，默认打开同一工作台 #archive；-NoBrowser 仅输出 /archive URL）
powershell -ExecutionPolicy Bypass -File scripts\open_archive_dashboard.ps1
```

工作台整合房源归档监控（`/archive`）、客户地图管理（`/archive#client-map`，严格仅限 `:8020/:18020` 隧道与管理员令牌，不经 `:8080/:18080` 代理）、CRM 扫码登录（`/login`）、门店管理（`/`）与项目架构/企业直达（支持 `-NoBrowser`、`-NoLauncher`、`-NoTunnels`）；访客预览链接与原模块历史页面保持隔离。

## 仓库结构

| 目录 | 说明 |
| --- | --- |
| `services/` | 独立业务微服务及机器可读的 `catalog.yaml` |
| `packages/` | 无业务含义的公共 Python 包 |
| `gateway/` | 统一入口骨架，投入生产前需要补齐反向代理与统一令牌校验 |
| `workers/` | 通用后台任务消费者骨架 |
| `infrastructure/` | 部署与基础设施说明 |
| `docs/` | 架构、API、安全、隐私和演进决策 |
| `scripts/` | 工程脚本 |
| `tests/` | 跨服务契约和端到端测试 |

## 快速启动门店媒体服务

```powershell
cd services/store_media
$env:SM_BOOTSTRAP_ADMIN_USERNAME="admin"
$env:SM_BOOTSTRAP_ADMIN_PASSWORD="请设置至少8位的随机密码"
python -m uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8010
```

也可通过 Docker Compose 启动：

```powershell
$env:SM_BOOTSTRAP_ADMIN_USERNAME="admin"
$env:SM_BOOTSTRAP_ADMIN_PASSWORD="请设置至少8位的随机密码"
docker compose up --build store-media
```

Docker Compose 启动后访问 `http://localhost:8080/`；直接运行 Uvicorn 时仍使用 `8010`。

## 服务器连接

生产服务器的 SSH 入口、首次配置、连接验证和维护命令见 [服务器连接说明](docs/deployment-servers.md)。密钥和生产凭据不存放在本仓库中。

架构扩展原则与分阶段改造计划见 [架构说明](docs/architecture.md) 和 [ADR-0001](docs/adr/0001-evolutionary-platform-architecture.md)。

## CRM 周边应用接入研究

[凭证复用与只读接口研究总览](docs/ke-app-credential-reuse.md) 汇总 Moma 主站、豌豆与文案 App 的实测认证方式、业务能力及归档边界，供后续 Agent 优先查阅。详细记录见 [豌豆业务接口](services/crm_connector/docs/wandou-api-probe-2026-11-20.md) 和 [Moma 文案 App](services/crm_connector/docs/moma-app-access-probe-2026-11-20.md)。这些是研究结果，尚未接入生产 HTTP/MCP 工具。全量 173 站旁路测绘与目标企业系统架构全景归档见 [目标企业全生态架构研究](docs/ke-ecosystem-architecture-2026-11-27/README.md)。

## 维护范围

Hermes 侧接口适配、技能、脚本及渠道流程已停止维护，不属于本项目后续开发、测试或验收范围。项目自身的 HTTP/MCP 接口继续维护，接口变更无需同步 Hermes。

归档视觉识别按项目自身的独立命令、视觉结果库、历史归档补全和本地筛选能力验收。具体约定见 [项目规则](AGENTS.md)。

[Hermes 微信渠道回复策略（历史资料，已停止维护）](docs/hermes-weixin-response-policy.md) 仅作为历史参考资料保留，不再作为当前实现或验收依据。

## License

内部使用，详见 [LICENSE](LICENSE)。
