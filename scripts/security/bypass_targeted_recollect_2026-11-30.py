#!/usr/bin/env python3
"""2026-11-30 定向只读补采（最小修正包 H 阶段）。

仅对已知范围/已知接口做低频匿名 GET，使用 v2 安全采集层（禁自动重定向、逐跳审查、
包装 TLS 分类与诊断重试、七分类、字段白名单）。不做全量重扫、不枚举他人对象、
不发送任何 Cookie/Bearer、不重放 POST。DoH 复用 2026-11-29 归档分类，不重发 DoH。

队列：
  t0  出口诊断：test-login 已知小页面；
  t1  测试域证据：rule-chat 证书失败与诊断重试、test-login 200；
  t2  重定向归属高价值入口样本（6 个 W1 可达主机）；
  t3  关键 W2 端点（含旧证据中 Content-Type 缺失/前置错误分支样本）；
  t4  185/173 差集 12 个 historical_unretested 主机根路径；
  t5  六站 none 已知路径（含 trusteeship 一个已知只读 API）。
语义已确认的只读 POST 因缺独立受控会话（B01/B02）不发送，登记为阻塞。
"""
from __future__ import annotations

import argparse
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bypass_http_lib as hlib  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = ROOT / "docs" / "ke-bypass-security-testing-2026-11-29" / "evidence"

COHORTS: dict[str, list[tuple[str, str, str]]] = {
    "t0": [
        ("test-login.ke.com", "/authentication/sdk/init", "出口诊断：已知 200 小页面"),
    ],
    "t1": [
        ("rule-chat.ttb.test.ke.com", "/api/chat/fixed_script",
         "KE-37 测试域：验证包装证书异常分类与诊断重试（REV-02）"),
        ("test-login.ke.com", "/authentication/sdk/init", "测试认证域 200 复测"),
    ],
    "t2": [
        ("jianli.ke.com", "/", "E 级登录页入口，重定向归属样本"),
        ("okr.ke.com", "/", "E 级登录页入口，重定向归属样本"),
        ("ones.ke.com", "/", "E 级其他 HTML 入口"),
        ("bella.ke.com", "/", "E 级其他 HTML 入口"),
        ("newcms.fang.lianjia.com", "/", "E 级登录页入口（跨后缀）"),
        ("pan.fang.lianjia.com", "/", "E 级其他 HTML 入口（跨后缀）"),
    ],
    "t3": [
        ("is-prod.ke.com", "/admin/skill/queryMainPage", "旧证据 Content-Type 为空的 errno 信封"),
        ("public-risk-control-home.ke.com", "/perm/isSuperAdmin", "旧证据 403 前置分支"),
        ("i-wp.ke.com", "/ljzc/xf/performance/server/perm/getPerm", "Origin 白名单对照"),
        ("smart-mo-api.ke.com", "/api/auth/me", "401 管理员门"),
        ("prd-assistant-backend.ke.com", "/api/user/info", "业务 401 信封 + CORS 反射宿主"),
        ("xiaobei.ke.com", "/web/loginUser/checkUserLogin", "登录态检查"),
    ],
    "t4": [
        (h, "/", "185/173 差集 historical_unretested 根路径匿名测量")
        for h in (
            "aplus-im.ke.com", "databoard.lianjia.com", "hestia.lianjia.com",
            "i.nts.jiaoyi.ke.com", "jiayou.lianjia.com", "lj.lianjia.com",
            "mail.homelink.com.cn", "reds.lianjia.com", "rfq.ke.com",
            "sm.lianjia.com", "te.lianjia.com", "xss.lianjia.com")
    ],
    "t5": [
        ("aiglasses.ke.com", "/", "none 站：公开宣传壳"),
        ("chat-excel.ke.com", "/", "none 站：旧证据传输失败"),
        ("speechhub.ke.com", "/playground", "none 站：旧证据传输失败"),
        ("speechhub.ke.com", "/docs", "none 站：旧证据传输失败"),
        ("mobile.lianjia.com", "/", "none 站：下载页"),
        ("vprivacy.ke.com", "/", "none 站：安全网关壳"),
        ("trusteeship.link.lianjia.com", "/", "none 站：托管入口"),
        ("trusteeship.link.lianjia.com", "/api/home/getStatisticsData",
         "none 站：已知只读 API 匿名复测（员工正对照见 07 文档）"),
    ],
}

BLOCKED_COHORTS = [
    {"cohort": "readonly_post_with_session",
     "targets": ["xiaobei /web/loginUser/info (POST 自信息查询)"],
     "blocker": "B01/B02：本机无独立受控员工会话来源；共享 CRM/归档会话不得注销或复用，"
                "按边界不发送，待独立会话窗口",
     "requests_sent": 0},
    {"cohort": "w5_w6_server_vantage",
     "targets": ["beike-server 内网视点 38 端点"],
     "blocker": "本机执行环境无法代表服务器内网视点；v2 脚本已就绪，待服务器侧运行窗口，"
                "不以此 workstation 结果冒充视点 S",
     "requests_sent": 0},
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cohorts", default="t0,t1,t2,t3,t4,t5")
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--jitter", type=float, default=1.2)
    args = ap.parse_args()
    run_id = args.run_id or hlib.new_run_id()
    selected = [c.strip() for c in args.cohorts.split(",") if c.strip()]
    records = []
    totals = {"planned": 0, "sent_urlopen_calls": 0, "ok": 0, "transport_error": 0}
    for cohort in selected:
        for host, path, note in COHORTS[cohort]:
            totals["planned"] += 1
            cid = f"{cohort}-{host.replace('.', '-')}-{path.replace('/', '-')[:40]}"
            res = hlib.safe_request(
                f"https://{host}{path}", run_id=run_id, attempt_id=cid,
                headers={"Accept": "application/json,text/html;q=0.9,*/*;q=0.8"})
            d = res.to_dict()
            totals["sent_urlopen_calls"] += d.get("urlopen_calls", 0)
            totals["ok" if d.get("ok") else "transport_error"] += 1
            records.append({"cohort": cohort, "host": host, "path": path,
                            "note": note, "result": d,
                            "checked_at_utc": hlib.utc_now_iso()})
            print(f"[{cohort}] {host}{path} -> "
                  f"{d.get('final_status') if d.get('ok') else 'ERR:' + str(d.get('error_class'))} "
                  f"({(d.get('classification') or {}).get('classification')})",
                  file=sys.stderr, flush=True)
            time.sleep(random.uniform(args.jitter * 0.6, args.jitter * 1.4))
    payload = {
        "probe": "bypass_targeted_recollect_2026-11-30",
        "schema_version": "2026-11-30-v2-safe-redirect",
        "run_id": run_id,
        "generated_at_utc": hlib.utc_now_iso(),
        "vantage": "workstation_egress_anonymous_no_cookies",
        "doh": "archived_2026-11-29_classifications_reused_no_new_doh_queries",
        "method": "anonymous GET only; no cookies/bearer; no POST; no enumeration",
        "cohorts_selected": selected,
        "totals": totals,
        "blocked_cohorts": BLOCKED_COHORTS,
        "records": records,
    }
    out = args.out or (EVIDENCE_DIR / run_id / "targeted_recollect.json")
    hlib.write_evidence(out, payload)
    print(f"wrote {out} (run_id={run_id}, planned={totals['planned']}, "
          f"urlopen_calls={totals['sent_urlopen_calls']})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
