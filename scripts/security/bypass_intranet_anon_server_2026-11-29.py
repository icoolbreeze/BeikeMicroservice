#!/usr/bin/env python3
"""W5/W6 企业生态旁路安全检测：服务器内网匿名视点（v2，2026-11-30，部署于 beike-server）。

v2 修复：统一走 bypass_http_lib.safe_request（部署时与本脚本同目录拷贝）：
禁自动重定向并逐跳审查、包装 TLS 异常正确分类、诊断重试显式计数、七分类与字段白名单。
与工作站视点 W 对照：在 beike-server（企业内网云主机）上以零 Cookie/零 Bearer 匿名上下文
发 GET，测量“仅拥有内网网络位置、不持员工凭据”时各后端的应答。

本脚本不读取 /var/lib/crm-connector/credential_store.bin，不访问任何凭证材料。
红线：纯 GET、不跟随 logout、不枚举真实 ID、不重放 POST；证据只留状态/类型/长度/
白名单业务码/信封形状，不保存原值、IP、Cookie 值、query。
"""
from __future__ import annotations

import argparse
import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bypass_http_lib as hlib  # noqa: E402

PROBE_ORIGIN = "https://audit-probe.invalid"

# W5：仅内网可达的共享后端（与工作站 W2 同路径，形成双视点差分）
W5_BACKENDS = [
    ("darius.api.ke.com", "/apollo/config", "新房共享配置网关（档案 POST 201）"),
    ("i-wp.ke.com", "/ljzc/xf/performance/server/perm/getPerm", "权限点查询"),
    ("i-wp.ke.com", "/ljzc/xf/performance/server/sysParameter/list", "系统参数列表"),
    ("oomp.ke.com", "/api/privilege/allRole", "全量角色枚举"),
    ("public-risk-control-home.ke.com", "/perm/isSuperAdmin", "超管判定"),
    ("ketest.api.ke.com", "/authagent-api/check/", "测试认证代理校验"),
    ("compass-server.ke.com", "/login/cas", "罗盘 CAS 入口"),
    ("secondx.data.lianjia.com", "/", "fast 数据宿主"),
    ("session-saas-a.ke.com", "/api/getRoleSwitchOptions", "A+ 角色切换选项"),
    ("session-saas-a.lianjia.com", "/api/getRoleSwitchOptions", "A+ 角色切换选项"),
    ("session-saas-a.lianjia.com", "/api/navigation", "A+ 导航"),
    ("session-saas-a.deyoulife.com", "/api/getRoleSwitchOptions", "德佑角色切换选项"),
    ("main.link.lianjia.com", "/broker/detail/", "经纪人详情（不带 ID 基线）"),
    ("main.deyoulife.com", "/broker/detail/", "经纪人详情（不带 ID 基线）"),
    ("is-prod.ke.com", "/admin/skill/queryMainPage", "公网技能接口内网视点对照"),
    ("xiaobei.ke.com", "/web/loginUser/checkUserLogin", "小贝登录检查内网对照"),
    ("smart-mo-api.ke.com", "/api/auth/me", "扩展网关身份接口内网对照"),
    ("prd-assistant-backend.ke.com", "/api/public/homepage/bootstrap", "Moma public 引导接口"),
]

# W5：省心租托管业务系统（sso=none，预置凭证下评级 A）的 9 个员工态 GET API
W5_TRUSTEESHIP = [
    "/api/appeal/queryAppealPermissionPoint",
    "/api/header/getWorkstationMenu",
    "/api/home/getNoticeConfig",
    "/api/home/getOrg",
    "/api/home/getStatisticsData",
    "/api/home/getTodoData",
    "/api/home/hasDataCenterPermission",
    "/api/permission/checkPermBatchByRole",
    "/api/saasSession/getRoleSwitchOptions",
]

# R06：相关业务候选入口策略差异对（HIP 拒绝侧 vs 入页侧），只取根路径匿名差分
W5_STRATEGY_PAIRS = [
    ("jianli.ke.com", "/", "HIP 拒绝侧（双网均拒）"),
    ("resume-agc.ke.com", "/", "入页侧（仅身份/灰度接口）"),
    ("homeworld-front.ke.com", "/", "HIP 拒绝侧"),
    ("homeworld.ke.com", "/", "入页侧 B"),
    ("lingjing.ke.com", "/", "HIP 拒绝侧"),
    ("limu.ke.com", "/", "入页侧 A"),
]

# W6：生产页面运行时外呼的测试/预发域
W6_TEST_DOMAINS = [
    ("rule-chat.ttb.test.ke.com", "/api/chat/fixed_script", "heimingdan 生产页外呼（档案 302）"),
    ("test-login.ke.com", "/authentication/sdk/init", "hrlearn 生产页外呼（档案 200）"),
]

# sso=none 中仅内网观测的三站
W5_SSO_NONE_INTRANET = [
    ("mobile.lianjia.com", "/", "sso=none 移动壳"),
    ("vprivacy.ke.com", "/", "sso=none 服务大厅壳"),
    ("trusteeship.link.lianjia.com", "/", "sso=none 托管系统入口"),
]


def anon_get(run_id: str, case_id: str, host: str, path: str,
             scheme: str = "https") -> dict:
    return hlib.safe_request(
        f"{scheme}://{host}{path}", run_id=run_id, attempt_id=case_id,
        headers={"Origin": PROBE_ORIGIN,
                 "Accept": "application/json,text/html;q=0.9,*/*;q=0.8"}).to_dict()


def run(run_id: str, label: str,
        targets: list[tuple[str, str, str]], scheme: str = "https") -> list[dict]:
    out = []
    for host, path, note in targets:
        cid = re.sub(r"[^a-zA-Z0-9]+", "-", f"{label}-{host}{path}").strip("-")[:80]
        res = anon_get(run_id, cid, host, path, scheme=scheme)
        out.append({"group": label, "host": host, "path": path, "note": note,
                    "result": res, "checked_at_utc": hlib.utc_now_iso()})
        print(f"[{label}] {host}{path} -> "
              f"{res.get('final_status') if res.get('ok') else 'ERR:' + str(res.get('error_class'))}",
              file=sys.stderr, flush=True)
        time.sleep(random.uniform(0.4, 1.0))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--groups", default="w5,w5t,w5p,w5s,w6")
    ap.add_argument("--run-id", default=None)
    args = ap.parse_args()
    run_id = args.run_id or hlib.new_run_id()
    groups = set(args.groups.split(","))
    records: list[dict] = []
    if "w5" in groups:
        records += run(run_id, "W5-intranet-backends", W5_BACKENDS)
    if "w5t" in groups:
        records += run(run_id, "W5-trusteeship-apis",
                       [("trusteeship.link.lianjia.com", p,
                         "托管系统员工态 API 匿名复测") for p in W5_TRUSTEESHIP])
    if "w5p" in groups:
        records += run(run_id, "W5-strategy-pairs", W5_STRATEGY_PAIRS)
    if "w5s" in groups:
        records += run(run_id, "W5-sso-none-intranet", W5_SSO_NONE_INTRANET)
    if "w6" in groups:
        records += run(run_id, "W6-test-domains", W6_TEST_DOMAINS)
    payload = {
        "probe": "bypass_intranet_anon_w5_w6",
        "schema_version": "2026-11-30-v2-safe-redirect",
        "run_id": run_id,
        "generated_at_utc": hlib.utc_now_iso(),
        "vantage": "beike_server_intranet_anonymous_no_cookies",
        "credential_store_accessed": False,
        "origin_header_sent": PROBE_ORIGIN,
        "record_count": len(records),
        "records": records,
    }
    if args.out:
        out = Path(args.out)
    else:
        out = Path(__file__).resolve().parents[2] / "docs" / \
            "ke-bypass-security-testing-2026-11-29" / "evidence" / run_id / \
            "w5_w6_intranet_anon.json"
    hlib.write_evidence(out, payload)
    print(f"wrote {out} ({len(records)} records, run_id={run_id})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
