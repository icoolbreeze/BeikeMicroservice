#!/usr/bin/env python3
"""W2/W3/W4 企业生态旁路安全检测：共享后端匿名边界 + Falcon 路由预言机（v2，2026-11-30）。

v2 修复：统一走 bypass_http_lib.safe_request（禁自动重定向、包装 TLS 分类、诊断重试计数、
七分类、字段白名单）；不再保存任意响应前缀 snippet，仅留白名单业务码、JSON 形状、数量与
必要布尔值；参数/Origin 错误与无 ID 404 显式标注为“非鉴权通过证据”（authz_signal）。
目标与历史 v1 完全一致，便于同口径对照；证据写入新 run 目录，禁止覆盖。

红线：纯 GET、无凭据、不跟随到 logout、不枚举真实 ID（Falcon 仅 1 个已归档历史 App UUID）。
"""
from __future__ import annotations

import argparse
import datetime
import json
import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bypass_http_lib as hlib  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = ROOT / "docs" / "ke-bypass-security-testing-2026-11-29" / "evidence"
PROBE_ORIGIN = "https://audit-probe.invalid"

# 历史档案已归档的 Moma 轻应用 App UUID（cross_site_api_topology 实证路径）
ARCHIVED_FALCON_APP = "8badeffb-2bb8-4c8e-8c23-c7ca2350be6d"

W2_TARGETS = [
    ("is-prod.ke.com", "/admin/skill/queryMainPage", "5 内网页面跨站调用的公网技能接口"),
    ("xiaobei.ke.com", "/web/loginUser/checkUserLogin", "工作台跨站调用的登录态检查"),
    ("xiaobei.ke.com", "/web/fe/an/knowledge/knowledgeLabelServiceImpl/getKeyValueListFromConfig", "知识库配置读取"),
    ("smart-mo-api.ke.com", "/api/auth/me", "扩展网关身份接口（档案员工态 401）"),
    ("smart-mo-api.ke.com", "/api/browser-extensions/current", "浏览器扩展当前配置（档案 200）"),
    ("smart-mo-api.ke.com", "/api/xiaomo/pet/bootstrap", "档案观察 POST 200，GET 验匿名门"),
    ("smart-mo.ke.com", "/api/auth/callback", "认证回调面"),
    ("test-login.ke.com", "/authentication/sdk/init", "生产页面 hrlearn 运行时外呼的测试认证域"),
    ("ai-security-data.ke.com", "/api/v1/collect/report", "档案观察 POST 200 的遥测上报，GET 验门"),
    ("darius.api.ke.com", "/apollo/config", "新房共享配置网关（档案 POST 201）"),
    ("i-wp.ke.com", "/ljzc/xf/performance/server/perm/getPerm", "权限点查询"),
    ("i-wp.ke.com", "/ljzc/xf/performance/server/sysParameter/list", "系统参数列表"),
    ("oomp.ke.com", "/api/privilege/allRole", "自然商机展位全量角色枚举"),
    ("public-risk-control-home.ke.com", "/perm/isSuperAdmin", "风控超管判定"),
    ("ketest.api.ke.com", "/authagent-api/check/", "测试认证代理校验"),
    ("compass-server.ke.com", "/login/cas", "罗盘服务端 CAS 入口"),
    ("prd-assistant-backend.ke.com", "/api/public/homepage/bootstrap", "路径自称 public 的引导接口"),
    ("prd-assistant-backend.ke.com", "/api/user/info", "历史对照：匿名预期 401 框架门"),
    ("prd-assistant-backend.ke.com", "/api/messages/unread-summary", "消息未读聚合"),
    ("prd-assistant-backend.ke.com", "/api/chats/lite_app/mention/user_resource", "轻应用提及用户资源"),
    ("secondx.data.lianjia.com", "/", "fast.ke.com 重定向依赖的数据宿主"),
]

W4_TARGETS = [
    ("aiglasses.ke.com", "/", "sso=none：未捕获任何后端 API"),
    ("chat-excel.ke.com", "/", "sso=none：未捕获任何后端 API"),
    ("speechhub.ke.com", "/playground", "sso=none：公开页面路径"),
    ("speechhub.ke.com", "/docs", "sso=none：文档路径"),
    ("mobile.lianjia.com", "/", "sso=none：移动壳入口（去 fragment）"),
    ("vprivacy.ke.com", "/", "sso=none：服务大厅壳（去 fragment）"),
    ("trusteeship.link.lianjia.com", "/", "sso=none：托管系统入口（对照服务器视点）"),
]


def anon_get(run_id: str, case_id: str, host: str, path: str) -> dict:
    return hlib.safe_request(
        f"https://{host}{path}", run_id=run_id, attempt_id=case_id,
        headers={"Origin": PROBE_ORIGIN,
                 "Accept": "application/json,text/html;q=0.9,*/*;q=0.8"}).to_dict()


def falcon_oracle(run_id: str) -> list[dict]:
    import uuid
    rnd = str(uuid.uuid4())
    cases = [
        ("known_archived_app", f"/falcon/supabase-volc/{ARCHIVED_FALCON_APP}/auth/v1/authorize"),
        ("random_app_uuid", f"/falcon/supabase-volc/{rnd}/auth/v1/authorize"),
        ("random_namespace", f"/falcon/ns-{rnd[:8]}/{rnd}/auth/v1/authorize"),
        ("random_app_deep_404", f"/falcon/supabase-volc/{rnd}/no-such-route"),
        ("host_baseline_404", f"/no-such-route-{rnd[:8]}"),
    ]
    out = []
    for label, path in cases:
        res = anon_get(run_id, f"w3-{label}", "app-moma.ke.com", path)
        safe_path = path if label == "known_archived_app" else re.sub(
            r"[0-9a-f]{8}-[0-9a-f-]{27}", "<uuid>", path)
        out.append({"case": label, "host": "app-moma.ke.com",
                    "path_kind": path.split("/")[2] if path.startswith("/falcon") else "root",
                    "path": safe_path, "result": res})
        time.sleep(random.uniform(0.5, 1.1))
    return out


def run_group(run_id: str, label: str,
              targets: list[tuple[str, str, str]]) -> list[dict]:
    out = []
    for host, path, note in targets:
        cid = re.sub(r"[^a-zA-Z0-9]+", "-", f"{label}-{host}{path}").strip("-")[:80]
        res = anon_get(run_id, cid, host, path)
        out.append({"group": label, "host": host, "path": path, "note": note,
                    "result": res, "checked_at_utc": hlib.utc_now_iso()})
        print(f"[{label}] {host}{path} -> "
              f"{res.get('final_status') if res.get('ok') else 'ERR:' + str(res.get('error_class'))}",
              file=sys.stderr, flush=True)
        time.sleep(random.uniform(0.5, 1.2))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--groups", default="w2,w3,w4")
    ap.add_argument("--run-id", default=None)
    args = ap.parse_args()
    run_id = args.run_id or hlib.new_run_id()
    groups = set(args.groups.split(","))
    records: list[dict] = []
    if "w2" in groups:
        records += run_group(run_id, "W2-shared-backend", W2_TARGETS)
    if "w4" in groups:
        records += run_group(run_id, "W4-sso-none", W4_TARGETS)
    if "w3" in groups:
        for c in falcon_oracle(run_id):
            c["group"] = "W3-falcon-oracle"
            c["checked_at_utc"] = hlib.utc_now_iso()
            records.append(c)
            r = c["result"]
            print(f"[W3] {c['case']} -> "
                  f"{r.get('final_status') if r.get('ok') else 'ERR:' + str(r.get('error_class'))}",
                  file=sys.stderr, flush=True)
    payload = {
        "probe": "bypass_backend_anon_w2_w3_w4",
        "schema_version": "2026-11-30-v2-safe-redirect",
        "run_id": run_id,
        "generated_at_utc": hlib.utc_now_iso(),
        "vantage": "workstation_egress_anonymous_no_cookies",
        "origin_header_sent": PROBE_ORIGIN,
        "record_count": len(records),
        "records": records,
    }
    out = args.out or (EVIDENCE_DIR / run_id / "w2_w3_w4_backend_anon.json")
    hlib.write_evidence(out, payload)
    print(f"wrote {out} ({len(records)} records, run_id={run_id})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
