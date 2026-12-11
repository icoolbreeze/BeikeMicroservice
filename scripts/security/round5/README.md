# round5 授权窗口补盲探针（2026-11-24，113 请求）

对应 `audit-followup-tasklist.md` T1、T10–T15、T18–T26，结论收口于主报告 r8 §3.8/§3.9，证据在 `docs/kecom-security-audit-2026-11-20/evidence/round5/`（6 份）。请求数按台账逐份核对：46+9+34+11+8+5=113（非破坏 100 + 登出专项 13）。

## 双视点分工

| 脚本 | 视点 / 运行位置 | 身份面 | 请求 | 覆盖 |
| --- | --- | --- | --- | --- |
| `r5_anon_deep.py` | 工作站（本地，视点 B） | 公开 anon JWT，0 个人凭证 | 46 | T1 回读、T10 schema_migrations、T13 全 RPC、T14 GoTrue settings、T11 Storage、T12 Functions |
| `r5_anon_write.py` | 工作站（本地，视点 B） | 匿名 | 9 | T15 空对象 INSERT 写权分层（42501 vs 23502）+ T1 精确计数 |
| `r5_session_deep.py` | `beike-server`（视点 A，SSH） | 单授权员工会话（CAS 换票） | 34 | 用户面 RPC/写权、T18–T21 Moma 员工 RBAC（含正对照） |
| `r5_session_probe2.py` | `beike-server`（视点 A） | 单授权员工会话 | 11 | 敏感端点结构（仅形状）、load-test 空 POST 门控、匿名基线（抽样 6 路径） |
| `r5_logout_revoke.py` | `beike-server`（视点 A，**破坏性**） | 登出前快照+登出+全新 jar 重放 | 8（v2 归档值） | T22 Moma 自有登出、T23 CAS 登出后多令牌吊销。**注意：v1（15 请求）台账被 v2 同路径覆盖且无备份，T22 已改阻塞，脚本已加 `-rerunN` 防覆盖命名** |
| `r5_logout_confirm.py` | `beike-server`（视点 A，只读） | 登出后状态补采 | 5 | T23 全量重定向/Set-Cookie 名（修正 Location 捕获，不再登出；登出后单次快照，无同端点登出前正对照） |

> 登出专项（后两个）执行后服务端 TGC 即作废，下一轮必须重新扫码恢复凭证库。T23 的 TGC/豌豆/Moma 吊销结论以二期 `round2-session-2026-11-23-logout.json` 完整 pre/post 配对为准。

## 运行

```bash
# 匿名面：工作站，依赖 outputs/ 下两池 bundle 提取 anon JWT
python scripts/security/round5/r5_anon_deep.py
python scripts/security/round5/r5_anon_write.py

# 登录态：投递到云主机（凭证库 /var/lib/crm-connector/credential_store.bin）
scp scripts/security/round5/r5_session_*.py beike-server:~/beike-round5/
ssh beike-server 'cd ~/beike-round5 && python3 r5_session_deep.py && python3 r5_session_probe2.py'

# 登出专项（破坏性，单独授权窗口；跑完需重新扫码）
scp scripts/security/round5/r5_logout_*.py beike-server:~/beike-round5/
ssh beike-server 'cd ~/beike-round5 && python3 r5_logout_revoke.py && python3 r5_logout_confirm.py'
# 取回证据后放入 evidence/round5/，重跑统一门禁
python scripts/security/redaction_gate.py
```

## 红线与脱敏

- 单次请求无重试、无突发；读为主；写仅**空对象 INSERT**（NOT NULL 保证不落真实行）与零 UUID 零匹配，无业务数据被修改。
- 登出探针采用「登出前快照令牌 → 登出 → 全新 CookieJar 重放旧令牌」，令牌值只留内存，证据只记状态码/errno/重定向主机/Set-Cookie 名/体长度。
- 不实际注册账号（T14 以 `settings.disable_signup` 为非破坏证据）、不发短信、不触 OAST。
- 指纹用单次运行随机盐 HMAC（`hmac16`），低熵/PII 字段不输出哈希；敏感响应（如 `wechat/access-token`）仅记录键名/类型/长度。
- 纯 stdlib，会话/登出脚本自包含（不依赖服务器旧版 `ke_round2_lib.py`）。
- **已知坑（已修）**：① CAS/页面端点必须用浏览器 `Accept`，发 `application/json` 会 406 导致登出不执行；② 不要 `dict(HTTPMessage)`——存在重复 `Set-Cookie` 时退化为大小写敏感、小写 `.get("location")` 取空，直接在 message 上取值或用 `get_all("set-cookie")`。
