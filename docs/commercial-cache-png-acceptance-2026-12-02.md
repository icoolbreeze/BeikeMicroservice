# 商办归档持续运行验收（2026-12-02）

最新生产版本：commercial-live-20261202T122009Z-91baa62f46。HTTP、户型视觉、实勘视觉三个服务均运行该版本，active/running、NRestarts=0。63 个应用及静态文件与本地源码哈希一致。

## 运行结果

北京时间 20:25 的最终快照：

| 来源 | 归档总数 | 详情完成 |
|---|---:|---:|
| 住宅租赁 | 197448 | 196702 |
| 住宅买卖 | 230632 | 230632 |
| 商办出租 | 4685 | 4669 |
| 商办出售 | 4557 | 4553 |

四类采集均有新的成功动作，两条视觉均继续处理商办及住宅数据，商办连续错误为 0。工作时段保持 Asia/Shanghai 09:00–21:00。已有多个叶分段完成；父分段、总量变化或重启续扫仍标为 partial 并禁止误下架，尚未完成全城首轮。

## 本轮修复

1. 统计冷查询：持续写入造成原 WAL 签名缓存频繁失效，四小时后仍有 20.267 秒请求。现采用稳定的数据库/来源/模型身份、15 秒聚合 TTL、过期异步刷新及并发单次聚合；保留原 computed_at，并附加 stale、refreshing、snapshot_age_seconds 等状态。心跳、运行态和心跳年龄每次实时读取。数据库更换、消失、截断或配置变化会隔离旧缓存。
2. PNG 输入：抽查 10 张原失败图均为有效 PNG。新增受限解码、透明底铺白并转为模型使用的 JPEG；JPEG 原路径保持不变。PNG 源文件和输出最多 5 MiB、解码最多 2500 万像素、最大边长 2048；损坏、超限及动画 PNG 拒绝。使用已有 Pillow 依赖。
3. 模型分类：剩余两张 JPEG 可以正常解码，模型 HTTP 200、JSON 完整，但分类值为英文 other。增加明确的 other→其他 映射；未知枚举继续拒绝，非户型图的设施保持 unknown。

## 验证

- 最终联合回归：281 passed，115 warnings in 40.20s。包含 HTTP/MCP、归档、视觉、PNG 及缓存并发/失效/恢复验证。
- 真实 PNG：两通道各转换 5 个原失败样本；正式户型和实勘模型各调用一次，均有效，记录模型 doubao-seed-1.6-251015。
- 存量修复：首批恢复户型 8 条、实勘 33 条格式错误观测；第二批恢复剩余 2 条分类异常。当前商办两通道错误统计为空。按观测记录计数，不等同唯一图片文件数量，也不证明识别准确率。
- 维护持有两条视觉锁，结束后自动恢复两服务；房源采集继续运行。没有遗留额外常驻视觉进程。
- 最终真实缓存验证：过期请求 4 毫秒，新鲜请求 3.9 毫秒，六路并发最大 19.8 毫秒；持续 WAL 写入、心跳实时更新、过期标记及刷新后新统计可见均通过。
- 首次完全没有缓存时仍同步聚合，本次启动健康检查约 10.625 秒；运行时已有快照的过期查询快速返回并后台更新。
- Headless Edge 检查四页签均通过，四 dashboard 均 200，JavaScript/HTTP 错误均为 0。

## 备份与回滚

最新一致性备份位于：
/var/backups/crm-connector/commercial-live-20261202T122009Z-91baa62f46

两套商办库和视觉库 quick_check 均通过，住宅数据库未替换。原代码及前轮备份保留；发布后空间约 3.41 GiB，高于配置的 2 GiB 门槛。

仓库根目录回滚命令：

    py -3 scripts/deployment/deploy_commercial_runtime_fix.py rollback --tag commercial-live-20261202T122009Z-91baa62f46

回滚恢复前一代码版本与商办游标，不整库覆盖住宅归档或删除新增数据。

## 验收证据

- [持续运行发现](commercial-runtime-before-cache-png-2026-12-02.json)
- [分段覆盖](commercial-runtime-partitions-2026-12-02.json)
- [PNG 真实验证](commercial-png-live-2026-12-02.json)
- [首次维护结果](commercial-image-repair-format-results-2026-12-02.json)
- [剩余记录修复](commercial-image-repair-status-2026-12-02.json)
- [最终回归](commercial-cache-png-category-regression-2026-12-02.json)
- [最新发布与备份](commercial-runtime-fix-deploy-2026-12-02.json)
- [真实缓存验证](commercial-vision-cache-live-2026-12-02.json)
- [最终运行快照](commercial-runtime-progress-final-2026-12-02.json)
- [生产页面](commercial-cache-png-ui-2026-12-02.json)
- [源码一致性](commercial-cache-png-source-2026-12-02.json)
