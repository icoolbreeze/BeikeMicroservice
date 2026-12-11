# Moma 员工目录归档生产上线记录（2026-12-06）

> 历史发布记录。生产的 Moma 员工目录归档已下线。当前状态见 [下线记录](contact-archive.md)。

## 结论

本次发布启用了 Moma 员工目录半月归档。源自安全检测 KE-01 的跨部门查询无法满足经纪人通讯录的业务范围。数据来源与最新复核见 [contact-archive.md](contact-archive.md)。

代码以**最小补丁 release** 发布：
以生产正在运行的版本为底，只合入通讯录相关改动；本机工作区里尚未发布的企业工作台
（`workbench_browser.py` / enterprise 路由与 CORS）没有被夹带上线。

## 真实上游验证（2026-12-05，服务器只读）

验证脚本：`scripts/verify_contact_archive_live.py`；远程通道：
`scripts/deployment/verify_contact_live_remote.py`。

- TGC → CAS 成功换到 `prd-assistant-token-prod`（另含 ssid/uuid）。
- `GET /api/aroute/users/page` 返回 `errno=0`、`data.list`、63 字段；20 行全部解析。
- 第 2 页 20 行中 16–17 行与上一页重复，验证了低新增率止损的必要性。
- 隔离临时 SQLite 快照：`COMPLETE`、20–23 名去重员工、40 条版本行、
  `inactive=0`、无禁词落盘；凭据文件前后 sha256 不变。

## 发布版本

| 服务 | 新 release | 旧 release（回滚目标） |
| --- | --- | --- |
| crm-connector | `/opt/crm-connector/releases/contact-20261205T160829Z-631499cbf5` | `/opt/crm-connector/releases/commercial-live-20261202T122009Z-91baa62f46` |
| store-media | `/opt/store-media/releases/contact-20261205T161249Z` | `/opt/store-media/releases/20260811180000` |

- crm-connector 的 `vision-current` 仍指向商办 release，两个视觉 worker 未重启、未改动。
- store-media 只替换了 `services/store_media/app/main.py`，新增 contacts 反代；
  其余旧版代码与数据目录不变。
- crm 发布状态、env 备份与真实冒烟报告：
  `/var/backups/crm-connector/contact-20261205T160829Z-631499cbf5/`
  （`crm-connector.env`、`live-smoke.json`，均 0600/0700）。

## 生产配置

`/etc/crm-connector/crm-connector.env` 新增：

```dotenv
CC_CONTACT_ARCHIVE_ENABLED=1
CC_CONTACT_ARCHIVE_DB_PATH=/var/lib/crm-connector/contact_archive.sqlite3
```

其余默认：15 天间隔、09:00–21:00 Asia/Shanghai、查询词
`a,e,i,o,u,zhang,wang,li,chen`、每词最多 20 页、新 id 占比 <0.25 换词、
`CC_CONTACT_ARCHIVE_DEACTIVATE_MISSING=0`。

上线时北京时间已过零点、处于窗口外，因此数据库尚未创建；首个快照在下一个
09:00–21:00 窗口由守护线程自动开始。状态入口：

- 直连 crm-connector（服务器本机）：`http://127.0.0.1:8020/api/v1/archive/contacts/status`
- 门店媒体公开入口：`http://<host>:8080/api/v1/archive/contacts/status`
- 看板：`http://<host>:8080/archive#contacts`

## 上线后检查

- `crm-connector.service`、`store-media.service` 均 `active/running`，`NRestarts=0`。
- 租赁、买卖、商办租赁、商办买卖、通讯录五个 runner 的 `enabled/running` 均为 true。
- 8080 反代的 contacts status / snapshots / list 与 `/archive` 通讯录页签均 200。
- 生产日志无 contact 异常或 traceback。
- 既有回归：本机 crm_connector 全量 612 passed；合并后的最小 release 树上
  通讯录 25 项 + 会话/房源/商办关键回归 213 项通过。

## 回滚

```bash
# crm-connector
sudo ln -sfn /opt/crm-connector/releases/commercial-live-20261202T122009Z-91baa62f46 \
  /opt/crm-connector/current
sudo systemctl restart crm-connector
# 如需同时还原 env：
sudo cp /var/backups/crm-connector/contact-20261205T160829Z-631499cbf5/crm-connector.env \
  /etc/crm-connector/crm-connector.env

# store-media
sudo ln -sfn /opt/store-media/releases/20260811180000 /opt/store-media/current
sudo systemctl restart store-media
```

回滚 crm 后，旧代码不读取新增的 `CC_CONTACT_ARCHIVE_*` 变量；已生成的
`contact_archive.sqlite3` 不会被旧代码访问，保留即可。

## 后续观察

1. 首个窗口后确认 `contact_snapshot` 出现 `COMPLETE`、`contact_current` 有数据，
   且 `/var/lib/crm-connector/contact_archive.sqlite3*` 权限为 0600。
2. 关注各查询词的 `new_ratio` 与请求量；若词表覆盖不足或重复率过高，再调整
   `CC_CONTACT_ARCHIVE_QUERY_TERMS` / `MAX_PAGES_PER_TERM`。
3. 当前快照是“查询词抽样覆盖”，不是全员枚举；保持
   `CC_CONTACT_ARCHIVE_DEACTIVATE_MISSING=0`，除非后续证明能完整覆盖。

## 首次真实快照（2026-12-06）

上线后用生产 venv 手动补跑一次完整快照（绕过时间窗、不影响守护线程）：

- `snapshot_status=COMPLETE`，18 页、1800 条采集行、18 次上游请求、无中止。
- 去重后 `contact_current`：**816 名员工、145 个部门、全部 active、inactive=0**。
- 各词在第 2 页即触发低新增率换词（如 `e/i/o/u` 新增 1/1/1/4），验证
  `TERM_MIN_NEW_RATIO=0.25` 的止损有效；最后一词 `chen` 完成快照。
- 下次自动快照到期：`2026-12-21`（15 天间隔）。

## 第二次发布：员工名录 + 隐私边界（2026-12-06）

| 服务 | release | 内容 |
| --- | --- | --- |
| store-media | `/opt/store-media/releases/contact-20261206T015310Z` | contacts 明细/tick 加 loopback 守卫 |
| crm-connector | `/opt/crm-connector/releases/contact-20261206T015415Z-5a3a5ff8bb` | 看板员工名录表、SQLite 0600 加固 |

隐私控制（8080 监听 `0.0.0.0`，不能裸露 PII）：

- 公网/非 loopback：`GET /contacts`（员工行）、`POST /contacts/tick` 返回 **403**。
- 公网仍可读：`/contacts/status`（聚合统计）、`/contacts/snapshots`（快照元数据）。
- 员工明细只允许 `127.0.0.1/::1` 或 SSH 隧道访问。
- 看板 `#contacts` 新增员工名录表（搜索/分页/部门/职位/UCID），403 时提示走隧道。
- `contact_archive.sqlite3*` 每次连接后强制 `chmod 0600`。

实测：外部 IP 访问 list=403、status=200、snapshots=200；本机 loopback list=200
（total 816）。隧道用法：

```bash
ssh -L 8080:127.0.0.1:8080 beike-server
# 本机浏览器打开 http://127.0.0.1:8080/archive#contacts
```

新增/更新的本地回归：store_media 代理 5 passed、crm 通讯录 25 passed、
合并树会话+通讯录 47 passed。
