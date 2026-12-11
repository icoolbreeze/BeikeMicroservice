# -*- coding: utf-8 -*-
"""把 catalog-data.json 写成可筛选的多 Sheet Excel。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs/moma-api-catalog-2026-12-10"
MINING = ROOT / "outputs/moma-api-mining-2026-12-10"
data = json.loads((DOCS / "catalog-data.json").read_text(encoding="utf-8"))
rows = data["endpoints"]
abilities = data["abilities"]

HEADER_FILL = PatternFill("solid", fgColor="1F4E78")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=10)
BODY_FONT = Font(size=10)
WRAP = Alignment(vertical="top", wrap_text=True)
TOP = Alignment(vertical="top")

wb = Workbook()
ws = wb.active
ws.title = "说明"

info = [
    ("项目", "Moma 主站 / 专家 / 应用底层 API 功能梳理"),
    ("日期", "2026-12-10"),
    ("目标", "https://moma.ke.com/ ; https://app-moma.ke.com/ ; wandou.ke.com"),
    ("当前前端入口", "main-CiYy2b4u.js；441 个当前线上 chunk"),
    ("端点记录", f"{len(rows)} 条（含历史端点、相对路径与待解析基址项）"),
    ("底层能力", f"{len(abilities)} 条当前账号可见的网关能力"),
    ("提供方", f"{len({a.get('providerCode') for a in abilities})} 个 providerCode"),
    ("证据口径", "静态-显式调用 > 静态-基址拼接 > 静态-字面量；带实测状态的为 2026-12-10 只读 GET 抽验"),
    ("鉴权", "主后端 CAS TGC → prd-assistant-token-prod；Falcon 使用应用级签名/匿名或用户 Supabase JWT；豌豆使用 puzu_lease_token Bearer"),
    ("使用边界", "路径和参数来自前端静态分析与小样本实测，不是正式 OpenAPI 契约；写操作、SSE 完整流程、跨账号权限未测试"),
    ("参数说明", "主要参数为调用点邻近静态提取，可能混入相邻方法；以服务端校验或单能力 input schema 为准"),
    ("详细报告", "同目录 README.md；全量机器数据 catalog-data.json"),
]
ws.append(["项", "内容"])
for r in info:
    ws.append(list(r))
ws.column_dimensions["A"].width = 18
ws.column_dimensions["B"].width = 110
for c in ws[1]:
    c.fill = HEADER_FILL
    c.font = HEADER_FONT
for row in ws.iter_rows(min_row=2):
    row[0].font = Font(bold=True, size=10)
    row[1].alignment = WRAP
ws.freeze_panes = "A2"

EP_COLS = [
    ("功能域", "domain", 30),
    ("方法", "methods", 14),
    ("路径", "path", 68),
    ("功能说明", "desc", 42),
    ("主要参数", "params", 30),
    ("客户端方法", "client_methods", 28),
    ("推测基址", "base", 44),
    ("实测状态", "status", 34),
    ("证据级别", "evidence", 24),
    ("来源", "sources", 34),
]


def excel_value(v):
    """避免把上游文本中的 =... 当成公式。"""
    if isinstance(v, list):
        v = ", ".join(str(x) for x in v)
    if isinstance(v, str) and v.startswith("="):
        return "'" + v
    return v


def add_endpoint_sheet(title: str, selected: list[dict]):
    sh = wb.create_sheet(title[:31])
    sh.append([h for h, _, _ in EP_COLS])
    for r in selected:
        sh.append([excel_value(r.get(k, "")) for _, k, _ in EP_COLS])
    style_sheet(sh, [w for _, _, w in EP_COLS])
    return sh


def style_sheet(sh, widths):
    for c in sh[1]:
        c.fill = HEADER_FILL
        c.font = HEADER_FONT
        c.alignment = Alignment(vertical="center")
    sh.row_dimensions[1].height = 24
    sh.freeze_panes = "A2"
    sh.auto_filter.ref = sh.dimensions
    for i, w in enumerate(widths, 1):
        sh.column_dimensions[get_column_letter(i)].width = w
    for row in sh.iter_rows(min_row=2):
        for c in row:
            c.font = BODY_FONT
            c.alignment = WRAP if c.column in (1, 4, 5, 6, 7, 8, 9, 10) else TOP


add_endpoint_sheet("专家", [r for r in rows if r["domain"] == "专家全生命周期"])
add_endpoint_sheet("会话Agent", [r for r in rows if r["domain"] in {
    "会话 / Agent 运行 / 消息公告", "会话产物 / 版本 / 分享", "Agent 产物 / 文件上传"}])
add_endpoint_sheet("连接器与开放平台", [r for r in rows if r["domain"] in {
    "连接器 / MCP", "能力网关 / 开放平台 / 密钥", "权限 / 协作 / 授权（相对路径，基址待解析）"}])
add_endpoint_sheet("技能知识存储", [r for r in rows if r["domain"] in {
    "技能广场与 Skill 管理", "知识库 / Wiki / 文件存储"}])
add_endpoint_sheet("数据与应用生成", [r for r in rows if r["domain"] in {
    "数据 Agent / ChatBI / 资产分析", "应用生成 / BTG 沙箱与发布", "应用部署与回滚"}])
add_endpoint_sheet("设计视频数字人", [r for r in rows if r["domain"] == "设计 / 视频 / 数字人 / 创作工具"])
add_endpoint_sheet("用户门户管理", [r for r in rows if r["domain"] in {
    "用户 / 组织 / 模型与配额", "门户 / 首页 / 应用订阅 / 定时任务",
    "管理后台 / 权限与治理", "离线集群迁移与运维", "数据安全扫描",
    "Phoenix / 模型网关运维", "模型执行指标", "个人待办 / 计划",
    "用户功能开关与设置", "C 端客户认证辅助", "门店顾问工具",
    "企业微信 / 微信 / 移动集成", "模型平台 / 其他 v1 接口"}])
add_endpoint_sheet("Falcon轻应用", [r for r in rows if r["domain"] in {
    "Falcon 轻应用 BFF / 视频与文案", "Falcon 轻应用 BFF", "Supabase / BaaS"}])
add_endpoint_sheet("豌豆", [r for r in rows if r["domain"] == "豌豆独立应用 / 房源笔记知识库"])
add_endpoint_sheet("全部端点", rows)

# 底层能力
ab_cols = [
    ("providerCode", "providerCode", 28),
    ("分组", "group", 38),
    ("能力名称", "abilityName", 42),
    ("功能说明", "description", 60),
    ("方法", "method", 10),
    ("网关执行路径", "path", 52),
    ("上游 URL（去 query）", "apiUrl", 70),
    ("鉴权类型", "authType", 14),
    ("安全等级", "securityLevel", 12),
    ("QPS", "rateLimitQps", 10),
    ("状态", "state", 8),
    ("输入字段", "input_fields", 55),
    ("输出字段", "output_fields", 55),
]
sh = wb.create_sheet("底层能力273")
sh.append([h for h, _, _ in ab_cols])
for a in abilities:
    vals = []
    for _, k, _ in ab_cols:
        v = a.get(k, "")
        if isinstance(v, list):
            v = ", ".join(str(x) for x in v)
        vals.append(v)
    sh.append(vals)
style_sheet(sh, [w for _, _, w in ab_cols])

# 实测记录
probe_cols = [("来源", "source", 18), ("主机", "host", 30), ("路径", "path", 68),
              ("HTTP", "http", 10), ("errno", "errno", 10), ("响应字节", "body_len", 12)]
sh = wb.create_sheet("实测状态")
sh.append([h for h, _, _ in probe_cols])
for fname, label in (("live-readonly-probe.json", "主轮"),
                     ("live-readonly-probe-extra.json", "补充前缀"),
                     ("live-readonly-probe-hosts.json", "同源网关")):
    p = MINING / fname
    if not p.exists():
        continue
    d = json.loads(p.read_text(encoding="utf-8"))
    for t in d.get("targets", []):
        sh.append([label, t.get("url_host", "prd-assistant-backend.ke.com"),
                   t.get("path"), t.get("http"), t.get("errno", ""), t.get("body_len")])
style_sheet(sh, [w for _, _, w in probe_cols])

out = DOCS / "moma-api-catalog.xlsx"
wb.save(out)

# 回读校验
check = load_workbook(out, read_only=True, data_only=False)
print(f"saved {out} bytes={out.stat().st_size}")
print("sheets:", check.sheetnames)
for name in check.sheetnames:
    s = check[name]
    print(f"  {name:22s} rows={s.max_row} cols={s.max_column}")
assert check["底层能力273"].max_row == len(abilities) + 1
assert check["全部端点"].max_row == len(rows) + 1
assert check["专家"].max_row >= 40
print("verification OK")
