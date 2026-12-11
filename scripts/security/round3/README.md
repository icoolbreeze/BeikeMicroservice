# ke.com 三期安全核实工具与证据索引（待核实清单 6 项）

核实报告：`docs/kecom-security-audit-2026-11-20/round3-verification-report-2026-11-24.md`
原始清单（已回写结论）：`待核实安全项清单.md`（default-workspace）

## 红线（与 round2 一致）

- 全程匿名视点（viewpoint B），无个人 Bearer/Cookie；只读查询 + 合成输入 + 随机密文 + 零匹配参数。
- 证据仅含 HTTP 状态码、业务码、字段名、长度、SHA-256、响应头属性；令牌/Cookie/apikey/签名/隐私原值不落盘。
- 每次新增证据后必须执行统一门禁 `scripts/security/redaction_gate.py`，0 命中才算闭环（2026-11-24 起合并原 round2/round3/round4 三套自检）。

## 文件清单

| 文件 | 作用 | 输出证据 |
| --- | --- | --- |
| `ke_round3_lib.py` | 公共库：复用 round2 脱敏 ProbeClient，新增 JWT 形状提取、应用 B 常量 | — |
| `r3_fetch_surface.py` | 抓取应用 B（`/shipinshengcheng`）外壳/bundle 与 Expert 外壳，Set-Cookie 形状脱敏 | `r3-surface-fetch-2026-11-24.json`（10 请求） |
| `r3_runtime_probe.py` | P0-1 aroute 匿名门、P0-2 池密钥交叉、P1-5 预览/Expert、P2-6 CORS/配额主探针 | `r3-runtime-probe-2026-11-24.json`（39 请求） |
| `r3_decrypt_crosschat.py` | 解密代理跨 chat_id 六用例（正确 list[dict] 契约）+ B 池 schema/anon RLS | `r3-decrypt-crosschat-2026-11-24.json`（13 请求） |
| `r3_expert_gate.py` | Expert 管理 API 匿名门 | `r3-expert-gate-2026-11-24.json`（4 请求） |
| `r3_cookie_runtime.py` | 匿名 Set-Cookie 属性形状 | `r3-cookie-runtime-2026-11-24.json`（4 请求） |
| `r3_cookie_static.py` | 双应用 `ke_sess_bak`/CSP/DOMPurify 静态比对（0 请求） | `r3-cookie-static-2026-11-24.json` |

> 原 `redaction_selfcheck_r3.py` 已并入统一门禁 `scripts/security/redaction_gate.py`；历史 `round3-redaction-selfcheck.json` 作为当轮门禁记录保留。

## 运行方式

```powershell
$py = "services\crm_connector\.venv\Scripts\python.exe"
$env:PYTHONIOENCODING = 'utf-8'
& $py -m py_compile (Get-ChildItem scripts\security\round3\*.py | ForEach-Object FullName)
& $py scripts\security\round3\r3_fetch_surface.py
& $py scripts\security\round3\r3_runtime_probe.py
& $py scripts\security\round3\r3_decrypt_crosschat.py
& $py scripts\security\round3\r3_expert_gate.py
& $py scripts\security\round3\r3_cookie_runtime.py
& $py scripts\security\round3\r3_cookie_static.py
& $py scripts\security\redaction_gate.py
```

前端发布物本地副本：`outputs/moma-r3-surface-2026-11-24/`（公开工件，非 evidence）。
