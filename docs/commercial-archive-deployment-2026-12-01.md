# 商办归档上线验收（2026-12-01）

> 后续采集时段复核发现并修复 1,000 条重复页与新增商办视觉停扫问题，已发布 commercial-live-20261202T072548Z-53506046ef。当前验收以 [运行期复核](commercial-runtime-window-2026-12-01.md) 为准，本文保留首次发布记录。

商办出租、商办出售已上线启用，与住宅租赁、买卖共同运行。发布版本为 commercial-20261201T141406Z-4cd62fdb62。HTTP、户型图视觉、实勘图视觉三个服务均实际运行于该版本并已设置开机启动。62 个应用和静态文件与本地源码哈希一致。

## 运行与数据

| 归档源 | 总记录 | 详情完成 | 状态 |
|---|---:|---:|---|
| 住宅租赁 | 195535 | 194813 | 原有数据保留，已启用 |
| 住宅买卖 | 226643 | 226628 | 原有数据保留，已启用 |
| 商办出租 | 100 | 4 | 写字楼 50、商铺 50，已启用 |
| 商办出售 | 100 | 4 | 写字楼 50、商铺 50，已启用 |

四类归档均 enabled=true、running=true。商办数量来自真实有界种子采集，不代表全城完成量。每种交易、物业组合各读取一页 50 条、完成两套详情。种子运行标记 partial，未执行下架，游标已重置供正式全城扫描从第一页开始。

全部保持 Asia/Shanghai 09:00–21:00。验收时已过 21:00，within_window=false 为预期等待，持续任务在下一窗口自动推进。

current、vision-current 均指向同一发布目录。两条视觉服务通过 70-commercial-archive.conf systemd drop-in 增加两个商办路径，保留原资源限制及 Moma provider。两条任务均配置四个归档源，跨批次保存轮转位置，避免商办等待住宅积压全部处理完。

## 验证

- 三服务 active/running，NRestarts=0；发布以来检查 343 条日志，服务错误及导入、权限、数据库故障匹配均为 0。
- 真实生产服务经临时 SSH 转发，由 Headless Edge 检查四页签，均可选中；四 dashboard 返回 200，JS 与 HTTP 错误均为 0。
- 隔离种子库和切换后生产库均使用正式下载器、真实 Moma 模型；每一环境在商办租售各执行户型图、实勘图通道各一次，共 8 次有效模型调用。响应记录模型为 doubao-seed-1.6-251015。
- 每一环境中，户型图通道两个样本为有效 miss，实勘图两个样本为 ok，无通道错误。miss 是有效分类结果，不是模型或下载失败；这些样本不证明户型 OCR 准确率。生产库已记录两个商办命名空间的真实模型观测及关联。
- 验证期间凭证文件哈希保持一致；CRM 会话状态 expiring，现有会话机制可用。
- 既有回归 436 项通过，最后图片修复的受影响回归 119 项通过，存在重叠，不相加。

## 备份与回滚

发布前通过 SQLite backup API 对住宅租赁、买卖和视觉三库创建一致性备份，三库 quick_check 均为 ok；旧代码、环境文件、单元配置一并保留。上线后磁盘可用约 6.14 GiB，高于配置的 2 GiB 门槛。

备份目录：/var/backups/crm-connector/commercial-20261201T141406Z-4cd62fdb62

旧 HTTP 代码：/opt/crm-connector/rollback/commercial-20261201T141406Z-4cd62fdb62/current-original

仓库根目录运行 scripts/deployment/deploy_commercial_release.py，action 为 status 或 rollback，显式传入 --tag commercial-20261201T141406Z-4cd62fdb62。回滚恢复代码、环境、视觉 drop-in 和原服务状态，不自动覆盖生产数据库，以保留新增数据。

## 验收证据

- [真实种子与模型验证](commercial-archive-stage-2026-12-01.json)
- [备份、切换和生产模型验证](commercial-archive-deploy-2026-12-01.json)
- [独立进程与日志检查](commercial-archive-production-check-2026-12-01.json)
- [生产四页签检查](commercial-archive-production-ui-2026-12-01.json)
- [源码哈希一致性检查](commercial-archive-source-check-2026-12-01.json)
- [实现及回归记录](commercial-archive-implementation-2026-11-30.md)

全城首轮扫描、后续窗口内的长期表现尚未完成，不据此宣称全城覆盖或模型准确率。
