# -*- coding: utf-8 -*-
"""
Moma 前端 bundle 底层 API 静态挖掘器。

输入：outputs/ 下已捕获的 Moma 系 JS bundle（主站 / 文案 App / 专家平台 / 视频生成 / 豌豆）。
输出：
  outputs/moma-api-mining-<date>/endpoints.json   全量端点（含方法、上下文、模板标记）
  outputs/moma-api-mining-<date>/hosts.json       主机名/基址清单
  outputs/moma-api-mining-<date>/summary.md       按文件汇总
只读分析，不发起任何网络请求，不解析凭证。
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
DATE = "2026-12-10"
OUT = ROOT / "outputs" / f"moma-api-mining-{DATE}"

BUNDLES = {
    # 11-23 捕获：Moma 主站 moma.ke.com
    "moma_main": ROOT / "outputs/moma-api-surface-2026-11-23/moma-main-index.js",
    # 11-23 捕获：app-moma 文案轻应用（视频号/小红书文案生成器）
    "moma_copy_app": ROOT / "outputs/moma-api-surface-2026-11-23/moma-copy-index.js",
    # 11-23 捕获：豌豆 wandou.ke.com
    "wandou": ROOT / "outputs/moma-api-surface-2026-11-23/wandou-index.js",
    # 11-24 捕获：Moma 专家平台 shell（s1.ljcdn.com/moma）
    "expert_index": ROOT / "outputs/moma-r3-surface-2026-11-24/expert-index-Cb136QvW.js",
    "expert_main": ROOT / "outputs/moma-r3-surface-2026-11-24/expert-main-D-ORC4OS.js",
    # 11-24 捕获：视频生成（shipinshengcheng）系
    "ship_index": ROOT / "outputs/moma-r3-surface-2026-11-24/ship-index-sC9Sp2aO.js",
    "ship_moma": ROOT / "outputs/moma-r3-surface-2026-11-24/ship-moma-Ba78WQDh.js",
    "ship_supabase": ROOT / "outputs/moma-r3-surface-2026-11-24/ship-moma-supabase-Di5YY3Tf.js",
    "ship_sdk": ROOT / "outputs/moma-r3-surface-2026-11-24/ship-moma-sdk-prod.min.9020871f.js",
    # 11-23 运行时块
    "runtime_moma": ROOT / "outputs/moma-app-runtime-2026-11-23/moma-Di4whr8o.js",
    "runtime_supabase": ROOT / "outputs/moma-app-runtime-2026-11-23/moma-supabase-amvMNND8.js",
}

STATIC_EXT = re.compile(
    r"\.(js|mjs|css|svg|png|jpe?g|gif|webp|ico|woff2?|ttf|eot|mp4|webm|mp3|wav|map|json|wasm|zip|pdf)(\?|$)",
    re.I,
)
# 明显不是 API 的路径前缀
NOISE_PREFIX = ("/src/", "/assets/", "/node_modules/", "/@", "/static/", "/img/", "/fonts/")

URL_RE = re.compile(r"https?://[a-zA-Z0-9._\-]+(?::\d+)?(?:/[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%\-]*)?")
# 引号或反引号包裹的、以 / 开头的路径
PATH_RE = re.compile(r"""[`'"]((?:/[A-Za-z0-9._~:/?#\[\]@!$&()*+,;=%\-{}]+)+)[`'"]""")
# .method("/path" 形式
METHOD_RE = re.compile(r"""\.(get|post|put|delete|patch)\(\s*[`'"]([^`'"]+)[`'"]""", re.I)
# axios 配置对象形式 url:"/x" ... method:"post"（窗口内双向匹配）
CFG_URL_RE = re.compile(r"""url:\s*[`'"]([^`'"]+)[`'"]""")
CFG_METHOD_RE = re.compile(r"""method:\s*[`'"]([A-Za-z]+)[`'"]""")
# 模板字面量里的 ${...}
TEMPLATE_VAR_RE = re.compile(r"\$\{[^}]+\}")

CONTEXT_RADIUS = 90


def is_api_path(p: str) -> bool:
    if not p.startswith("/") or p.startswith("//"):
        return False
    if STATIC_EXT.search(p):
        return False
    if any(p.startswith(n) for n in NOISE_PREFIX):
        return False
    # 纯路由（hash 前端路由）多为 /xxx/yyy 且无 api 字样，仍保留但后续可按段过滤
    return True


def context_of(text: str, idx: int) -> str:
    s = max(0, idx - CONTEXT_RADIUS)
    e = min(len(text), idx + CONTEXT_RADIUS)
    c = text[s:e].replace("\n", " ")
    return re.sub(r"\s+", " ", c).strip()


def extract_file(label: str, path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    endpoints: dict[str, dict] = {}
    hosts: Counter = Counter()
    base_urls: set[str] = set()

    def remember(path_key: str, method: str | None, ctx: str, template: bool | None = None):
        key = path_key.split("?")[0]
        rec = endpoints.setdefault(
            key,
            {
                "path": key,
                "methods": set(),
                "template": TEMPLATE_VAR_RE.search(path_key) is not None if template is None else template,
                "contexts": [],
                "count": 0,
            },
        )
        rec["count"] += 1
        if method:
            rec["methods"].add(method.upper())
        if len(rec["contexts"]) < 3 and ctx:
            rec["contexts"].append(ctx[:220])

    # 1) 全 URL：登记主机
    for m in URL_RE.finditer(text):
        u = m.group(0).rstrip(".,;')\"]")
        mm = re.match(r"https?://([^/]+)(/.*)?", u)
        if mm:
            host = mm.group(0).split("/")[2]
            hosts[host] += 1
            tail = mm.group(2) or "/"
            if is_api_path(tail):
                remember(tail, None, context_of(text, m.start()))
        if "baseURL" in context_of(text, m.start()):
            base_urls.add(u.split("?")[0])

    # 2) 方法直连
    for m in METHOD_RE.finditer(text):
        method, p = m.group(1), m.group(2)
        if is_api_path(p):
            remember(p, method, context_of(text, m.start()))

    # 3) 配置对象式：url 与邻近 method 配对（160 字符窗口）
    for m in CFG_URL_RE.finditer(text):
        p = m.group(1)
        if not is_api_path(p):
            continue
        win = text[max(0, m.start() - 160): m.end() + 160]
        mm = CFG_METHOD_RE.search(win)
        remember(p, mm.group(1) if mm else None, context_of(text, m.start()))

    # 4) 剩余裸路径字符串
    for m in PATH_RE.finditer(text):
        p = m.group(1)
        if is_api_path(p) and p.split("?")[0] not in endpoints:
            remember(p, None, context_of(text, m.start()))

    rec_list = []
    for rec in endpoints.values():
        rec["methods"] = sorted(rec["methods"])
        rec_list.append(rec)
    rec_list.sort(key=lambda r: (r["path"].count("/"), r["path"]))
    return {
        "label": label,
        "file": str(path.relative_to(ROOT)),
        "size": path.stat().st_size,
        "endpoint_count": len(rec_list),
        "endpoints": rec_list,
        "hosts": dict(hosts.most_common()),
        "base_url_literals": sorted(base_urls),
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    all_reports = {}
    for label, path in BUNDLES.items():
        if not path.exists():
            print(f"[skip] {label}: {path} missing")
            continue
        rep = extract_file(label, path)
        all_reports[label] = rep
        print(f"{label:16s} endpoints={rep['endpoint_count']:4d} hosts={len(rep['hosts']):3d}  {path.name}")

    (OUT / "endpoints.json").write_text(
        json.dumps(all_reports, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 主机汇总
    host_map: dict[str, Counter] = defaultdict(Counter)
    for label, rep in all_reports.items():
        for h, c in rep["hosts"].items():
            host_map[h][label] += c
    hosts_out = {h: dict(c) for h, c in sorted(host_map.items())}
    (OUT / "hosts.json").write_text(json.dumps(hosts_out, ensure_ascii=False, indent=2), encoding="utf-8")

    # markdown 摘要
    lines = [f"# Moma bundle API 静态挖掘摘要（{DATE}）", ""]
    for label, rep in all_reports.items():
        lines.append(f"## {label} — {Path(rep['file']).name}（{rep['endpoint_count']} 端点）")
        lines.append("")
        lines.append("主机：" + ", ".join(f"`{h}`" for h in rep["hosts"]))
        lines.append("")
    (OUT / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[+] 输出目录: {OUT}")


if __name__ == "__main__":
    main()
