# ke.com 二期安全审计工具与证据索引（归档版）

唯一合并主报告：`docs/kecom-security-audit-2026-11-20/kecom-security-audit-report-2026-11-20.md`

## 红线（硬约束）

- 全程仅使用合成输入、随机 canary 与零匹配写探针；高风险开关默认全部关闭。
- 证据仅含 HTTP 状态码、业务码、字段名、长度、SHA-256、响应头属性与结构形状；令牌/Cookie/apikey/签名/ST/隐私/业务原值一律不落盘。
- 每次修改证据或主报告后必须执行统一门禁 `scripts/security/redaction_gate.py` 确认 0 命中（2026-11-24 起合并原 round2/round3/round4 三套自检）。

## 保留文件清单

| 文件 | 作用 | 状态 |
| --- | --- | --- |
| `ke_round2_lib.py` | 公共脱敏库与台账落盘（含 Location 票据/令牌自动形状脱敏） | 核心库 |
| `ke_round2_anon.py`、`ke_round2_anon_followup*.py`、`ke_round2_reflection_bool.py` | 视点 B 匿名/签名面核验套件（共 95 请求） | 已归档 |
| `verify_round2_static_2026-11-23.py` | 离线静态核查 28 项（0 请求） | 已归档 |
| `run_sink_browser_proof.py` + `sink_fixture.html` | 本机 Chrome headless CDP 本地 `file://` 水槽实证 | 已归档 |
| `local_hardening_regression.py` | 本机加固回归（0 请求） | 已归档 |
| `ke_round2_session.py` | 视点 A 分阶段会话态核验脚本（`read` / `write` / `burst` / `sms` / `logout`；按阶段独立落盘并防覆盖） | 已归档（待凭证恢复后按需复测阻塞项） |
| `ke_round2_browser_harness.py` | Playwright 浏览器跨站与 postMessage 核验脚本（已修复响应列表覆盖、同站返回码采集与目标页 origin 校验） | 已修复（待凭证恢复后复测） |
| `ke_round2_cleanup_probe.py` | write 轮残留清点与删除路由探针 | 已归档 |

> 原 `redaction_selfcheck.py` 已并入统一门禁 `scripts/security/redaction_gate.py`（递归扫描整个审计目录的 `*.md`/`*.json`/`*.txt`，规则含 JWT/Cookie/ST/手机号/邮箱/IPv4/本机路径/通用 64hex 等）。

## 离线脱敏自检与语法校验

```powershell
$py = "services\crm_connector\.venv\Scripts\python.exe"
& $py scripts\security\redaction_gate.py
& $py -m py_compile scripts\security\round2\ke_round2_lib.py scripts\security\round2\ke_round2_session.py scripts\security\round2\ke_round2_browser_harness.py
```

## 证据输出

统一归档于 `docs/kecom-security-audit-2026-11-20/evidence/round2/`（共 **16** 份脱敏 JSON）。原 `round2-local-hardening-2026-11-23.json` 含工作站 IP/端口/PID 与本机路径，属范围外本地加固产物，2026-11-24 起移至 gitignore 的 `outputs/security-local-workproduct/`，不计入可分发证据。详细结论、阻塞项清单与复测条件均已收口至唯一主报告。
