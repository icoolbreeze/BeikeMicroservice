# round4 深度核查探针包（2026-11-24）

四大核查域：短信验证码爆破面、数字 ID/分享码可猜测性、CAS 占位签名（KE-11）、限流产线生产生效性。

## 设计红线

- **默认 dry-run**：不设 `R4_RUN=1` 时零网络请求，只产出脱敏计划台账（`*-dryrun.json`）。
- **硬上限**：单端点突发 ≤12 次（`r4_lib.HARD_BURST_CAP`），禁止验证码空间遍历与编号 ±1 枚举。
- **脱敏**：证据只存 HTTP 状态/业务码/字段名/长度/SHA-256/响应头属性；手机号、验证码、Token、Cookie、签名不落盘；URL query 值只留长度+单次运行随机盐 HMAC 前 16 位（复用 round2 `ProbeClient`，2026-11-24 起低熵/PII 字段不输出任何哈希）。合成 canary 手机号只作为探针脚本的环境变量默认值，不写入证据或报告。
- **证据/产物分置（2026-11-24 整改）**：脱敏后的证据台账放 `docs/.../evidence/round4/`，过统一门禁 `scripts/security/redaction_gate.py`；含 628 段原始代码切片的 `r4-offline-extract.{json,txt}` 属工作产物，落 `outputs/security-round4-workproduct/`，不进 evidence/。

## 脚本清单

| 脚本 | 用途 | 实时执行解锁条件 |
| --- | --- | --- |
| `r4_offline_extract.py` | 离线 bundle 关键词邻域切片（6 族 628 切片），输出到 `outputs/security-round4-workproduct/` | 无需，纯离线 |
| `r4_evidence_stats.py` | 可解析台账子集的 429/限流头/请求量量化统计（255 条为子集口径，非全量） | 无需，纯离线 |
| `r4_sms_probe.py` | S1 schema / S2 状态机 oracle / S3 长度推断 / S4 发送频控双臂 / S5 错试上限 | `R4_RUN=1 R4_SMS_PHONE=<授权号> R4_SMS_LIVE_SEND=1` |
| `r4_idor_token_probe.py` | T1 房源数字 ID 门与突发覆盖 / T2 分享邀请匿名门与 accept 限流 / T3 豌豆 BOLA harness / T4 Token 熵与 TTL | `R4_RUN=1`；豌豆面加 `R4_WANDOU=1 R4_OWN_NOTE_ID=<自有noteId>` |
| `r4_cas_probe.py` | C1 契约 / C2 占位签名接受矩阵 / C3 认证流程可达性 / C4 锁定阶梯 / C5 XFF 旋转臂 | `R4_RUN=1`（可选 `R4_CAS_ATTEMPTS=6`） |
| `r4_ratelimit_coverage.py` | P1 `/falcon/*`、P2 Moma 匿名面、P3 CAS 的 9 单元直连/XFF 覆盖矩阵 | `R4_RUN=1`；AI 费用面另需 `R4_AI_BURST=1` |

## 执行步骤（授权窗口内）

```powershell
# 0) 离线复核（随时可跑，0 请求）
$env:PYTHONIOENCODING='utf-8'
python scripts/security/round4/r4_offline_extract.py
python scripts/security/round4/r4_evidence_stats.py

# 1) dry-run 审阅计划（默认，0 请求）
python scripts/security/round4/r4_sms_probe.py
python scripts/security/round4/r4_idor_token_probe.py
python scripts/security/round4/r4_cas_probe.py
python scripts/security/round4/r4_ratelimit_coverage.py

# 2) 授权窗口实时执行（以 CAS 为例，合成 canary 身份）
$env:R4_RUN='1'
python scripts/security/round4/r4_cas_probe.py
# 短信面需要授权手机号与显式发送许可
$env:R4_SMS_PHONE='1[3-9]xxxxxxxxx'; $env:R4_SMS_LIVE_SEND='1'
python scripts/security/round4/r4_sms_probe.py

# 3) 证据落盘后过统一脱敏门禁（原 r4_redaction_check.py 已并入）
python scripts/security/redaction_gate.py
```

## 判定口径

- 限流生效：突发中出现 HTTP 429 或 `Retry-After/X-RateLimit-*` 响应头；直连臂与 XFF 旋转臂同形态才算 IP 键可信。
- 短信防线：错试 3–5 次内验证码作废/身份锁定；发送端存在手机号维度间隔与日上限；XFF 臂不能获得比直连臂更宽的配额。
- Token 强度：实测熵 ≥128 bit、具备 TTL、过期/二次使用被拒、错误尝试有限流。
- 任何开关类结论区分「路由存在（401 门）」与「规则强制（enforce）」，audit/灰度态不计防线成立。
