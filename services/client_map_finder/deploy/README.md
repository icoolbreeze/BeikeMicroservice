# 客户地图找房部署

客户站点经公网 IP 的 HTTPS 入口转发到回环 8030。8030 通过经过内部鉴权的回环 8020 查询 CRM。

## 构建

从同一个待发布 Git 提交构建两份服务包。构建器编入源代码和部署模板，并输出提交与 SHA-256 清单。需要先把本轮相关代码纳入待发布提交。

```bash
python services/client_map_finder/deploy/build_release.py --revision "$RELEASE_COMMIT" --output /tmp/beike-map-release
```

每个压缩包保留 `services/<服务>/` 前缀。校验 `release.json` 的哈希后，在生产主机各自的 `/opt/crm-connector/releases/$RELEASE_COMMIT` 和 `/opt/client-map-finder/releases/$RELEASE_COMMIT` 解包，用 `tar --strip-components=2` 去掉前缀。核对版本目录的应用入口及生产虚拟环境的依赖。把多版本共用的 SQLite 数据留在持久目录。

## 服务配置

| 路径 | 进程权限 |
|---|---|
| `/var/lib/client-map-finder/geo` | CRM 用户写，客户服务通过 `client-map-share` 组读。发布空间库后验收权限及初始化数据。 |
| `/var/lib/client-map-finder/share` | CRM 与客户服务共享读写。目录使用组继承和组默认 ACL，SQLite 主文件及日志文件采用同组权限。 |
| `/var/lib/client-map-finder/index` | 需要离线索引时由发布进程写，客户服务只读。 |
| `/var/lib/crm-connector` | CRM 使用，保留原始编号、归档及可选的发布清单。客户服务隔离。 |
| `/etc/client-map-finder` 和 `/etc/crm-connector` | 环境文件由系统管理员保存，限制为 root 可读写。 |

创建专用系统用户 `client-map-finder` 和共享组 `client-map-share`。在已有共享数据库上保留原归属并检查 SQLite 主文件与日志文件权限，再启动服务。

```bash
sudo install -d -o ubuntu -g client-map-share -m 2750 /var/lib/client-map-finder/geo
sudo install -d -o client-map-finder -g client-map-share -m 2770 /var/lib/client-map-finder/share
sudo setfacl -m d:u::rwx,d:g::rwx,d:o::--- /var/lib/client-map-finder/share
```

将 `client-map-finder.service` 安装到 `/etc/systemd/system/`，将 `crm-connector-client-map.conf` 安装为 `/etc/systemd/system/crm-connector.service.d/client-map.conf`。从客户环境模板配置 CRM 回环基址和已获准用于生产的底图接入。填写且校验共享内部令牌，以及独立的 CRM 管理授权。客户服务只持有桥接令牌。

CRM 生产环境需设置以下值。按下方清单初始化租房和二手房在架房源的默认公开策略后，再进行客户验收。

| 环境变量 | 值 |
|---|---|
| `CC_LIVE_MAP_ENABLED` | `true` |
| `CC_LIVE_MAP_INTERNAL_TOKEN` | 与客户环境的 `CMF_LIVE_CRM_INTERNAL_TOKEN` 相同 |
| `CC_CLIENT_MAP_ADMIN_TOKEN` | CRM 管理独立令牌 |
| `CC_CLIENT_MAP_PUBLIC_BASE_URL` | `https://119.29.187.184` |
| `CC_CLIENT_MAP_GEO_MASTER_DB_PATH` | `/var/lib/client-map-finder/geo/geo_master.sqlite3` |
| `CC_CLIENT_MAP_SHARE_DB_PATH` | `/var/lib/client-map-finder/share/share_collections.sqlite3` |
| `CC_CLIENT_MAP_INTERNAL_CODE_MAP_DB_PATH` | `/var/lib/crm-connector/internal_code_map.sqlite3` |
| `CC_CLIENT_MAP_PUBLICATION_FILE` | CRM 侧发布批准清单的绝对路径 |

## 房源默认公开与撤回清单

首次部署时使用下列 UTF-8 JSON 初始化清单。租房和二手房的在架房源默认进入现有公开地图发布流程。已有清单保留单套房源和图片的撤回、到期或限制记录。图片可以使用 `approved_urls` 将许可限定到指定文件。

```json
{
  "version": 1,
  "default_decision": "deny",
  "all_active_biz_types": ["rental", "sale"],
  "listings": {"rental": {}, "sale": {}},
  "revocations": {"rental": [], "sale": []}
}
```

看板「公开房源」支持单套撤回和恢复公开。手动更新清单时用同目录原子替换。撤回时将对应编号添加到 `revocations`，或将条目状态改为 `revoked`。实时结果和旧分享会按当前清单过滤。需提供离线索引时，用 CRM 管理重建或向离线任务传入同一份 `CMF_PUBLICATION_FILE`，发布经核验的快照。配置经认可的 `CMF_TILE_ATTRIBUTION` 地图署名。

## 公网 IP 和 HTTPS

项目登记的生产公网 IP 为 `119.29.187.184`。客户站点使用 443 的公网 IP TLS 虚拟主机，目标地址为 `https://119.29.187.184/map`。把 `nginx.conf.example` 中的示例地址 `203.0.113.10` 替换成实际公网 IP。CRM 的 `CC_CLIENT_MAP_PUBLIC_BASE_URL` 采用同一个 HTTPS 来源，路径留空。客户页、顾问短链接和二维码都使用同一入口。443 已承载域名站点时核对 SNI 路由及该站点原有的访问范围。

Let’s Encrypt 公网 IP 证书有效期为 160 小时。签发与续期使用 80 端口的 HTTP-01 校验，客户 HTTPS 服务使用 443。Certbot 的 IP webroot 模式需要 5.4 或更新版本。 [IP 证书说明](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability/) · [Certbot 签发步骤](https://letsencrypt.org/2026/03/11/shorter-certs-certbot/) · [HTTP-01 校验](https://letsencrypt.org/docs/challenge-types/#http-01-challenge)

1. 在现有 HTTP webroot（生产为 `/var/www/html`）创建 `.well-known/acme-challenge`。如需使用独立 webroot，可在 80 端口的公网 IP 虚拟主机中引入 `nginx-acme.conf.example`。该路径必须直接提供校验文件。如果该 server 有整站跳转，将跳转放到普通页面的 location 内。先验证该配置，再从外网检查 80 端口能取到校验文件。
2. 先试签，再申请受信任 IP 证书。443 TLS 模板引用 `/etc/letsencrypt/live/<公网IP>/` 下的证书文件，正式签发成功后再启用模板。
3. 启用 Certbot 安装方式附带的续期计划，验证该 IP 证书能续期。将下面的检查和重载命令作为续期成功时的 deploy hook，监控所提供证书的剩余有效期。 [Certbot 自动续期说明](https://eff-certbot.readthedocs.io/en/stable/using.html#renewing-certificates)

```bash
MAP_PUBLIC_IP=119.29.187.184
sudo certbot certonly --dry-run --webroot -w /var/www/html --ip-address "$MAP_PUBLIC_IP" --preferred-profile shortlived
sudo certbot certonly --webroot -w /var/www/html --ip-address "$MAP_PUBLIC_IP" --preferred-profile shortlived --cert-name "$MAP_PUBLIC_IP"
sudo certbot renew --dry-run --cert-name "$MAP_PUBLIC_IP"
```

续期钩子可安装到 `/etc/letsencrypt/renewal-hooks/deploy/`。钩子由 root 持有并设为可执行。脚本中的 IP 随目标更新。

```sh
#!/bin/sh
[ "${RENEWED_LINEAGE:-}" = "/etc/letsencrypt/live/119.29.187.184" ] || exit 0
nginx -t && systemctl reload nginx
```

## 启用与回滚

1. 保存两个 `current` 链接指向的版本、当前单元和站点配置。对持久 SQLite 数据做一致性备份。首次启用客户服务时记录它原先停用。版本目录与 `current` 必须使用同一文件系统，生产 CRM 的现有 `current` 若为实际目录，需要先单独安排迁移。
2. 暂停客户站点入口。为每个服务生成指向新版本的临时符号链接，用同目录原子重命名替换 `current`。执行 `systemctl daemon-reload`，先重启 CRM，再启动客户服务。检查 8020 和 8030 在回环监听，8020 操作仅由授权内部客户端发起。
3. 检查 `http://127.0.0.1:8030/api/v1/ready`。营业时段检查内部桥接和会话就绪。夜间休眠按预期通过就绪检查，实时查房返回休眠状态。用已获准的租售样本验证地图、详情、分享撤回和归档一致性。
4. 核对云防火墙或安全组的公网 TCP 443 入站规则，确认 IP 证书已签发。执行 `nginx -t` 后启用客户站点。用 `curl --fail https://119.29.187.184/api/v1/ready` 验证证书校验和入口就绪，核对分享地址中的公网 IP。用手机与微信实机验证页面、底图、短链接和二维码。留存两个版本与部署配置供回退。
5. 回滚时先关闭新客户入口。停止客户服务，将 8020 的 `current` 和相应配置恢复到记录的上一版，重启并验证 CRM。若此前已有客户服务，同样恢复 8030 和站点配置，健康检查通过后重开入口。首次上线的回滚保持客户服务停用。生产归档包含同时发生的作业写入，数据恢复需要根据单独的库变更证据决定。

同目录原子切换的命令示例。把目标目录换为此次部署版本，回退时使用记录的上一版绝对目录。

```bash
ln -s "$CRM_RELEASE_DIR" /opt/crm-connector/current.next
mv -Tf /opt/crm-connector/current.next /opt/crm-connector/current
ln -s "$MAP_RELEASE_DIR" /opt/client-map-finder/current.next
mv -Tf /opt/client-map-finder/current.next /opt/client-map-finder/current
```
