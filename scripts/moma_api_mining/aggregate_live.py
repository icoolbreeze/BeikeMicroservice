# -*- coding: utf-8 -*-
"""聚合当前线上 597 个 chunk 的业务 API 调用。

输出：
  live-endpoints.json  归一化端点 -> 方法/来源/上下文
  live-endpoints.md    按一级域分组的可读清单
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
ASSETS = ROOT / "outputs/moma-api-mining-2026-12-10/live-assets"
OUT = ROOT / "outputs/moma-api-mining-2026-12-10"

METHOD_RE = re.compile(r"""\.(get|post|put|delete|patch)\(\s*([`'"])([^`'"]{1,180})\2""", re.I)
CFG_RE = re.compile(r"""url:\s*([`'"])([^`'"]{1,180})\1""")
BASE_TPL_RE = re.compile(r"""\$\{([A-Za-z_$][\w$]*)\}(/[A-Za-z0-9_/\-{}$.]{1,160})`""")
BASE_DEF_RE = re.compile(
    r"""(?:const|let|var|,)\s*([A-Za-z_$][\w$]*)\s*=\s*(["'`])(/[A-Za-z0-9_/\-{}$.]{1,140})\2"""
)
BASE_PROP_RE = re.compile(
    r"""(?:this\.)?(?:baseUrl|baseURL|apiBase|prefix)\s*=\s*(["'`])(/[A-Za-z0-9_/\-{}$.]{1,140})\1"""
)
QUOTED_RE = re.compile(r"""[`'"](/[A-Za-z0-9_/\-{}$.]{2,160})[`'"]""")
TPL_VAR_RE = re.compile(r"\$\{[^}]{0,80}\}")
STATIC_RE = re.compile(r"\.(js|css|svg|png|jpe?g|gif|webp|ico|woff2?|ttf|mp4|webm|wasm|map|json|pdf|xlsx?)(\?|$)", re.I)
BAD_CHARS = re.compile(r"[,\(\)\[\];\s]|/(?:END|begin|contains|className|scope|illegal|relevance)")

# 业务 API 前缀（出现于主站 /api 之后，或 Falcon /falcon 之后）
API_PREFIXES = {
    "admin", "ai-analysis", "announcements", "api", "app", "aroute", "asset-market",
    "chat", "chats", "connector", "connectors", "data-security", "design", "expert",
    "experts", "gateway", "kebase", "knowledge-base", "knowledge_base", "messages",
    "moma", "moma_agent", "mspace", "my-memory", "offline", "platform-api", "public",
    "qywx", "recent-artifacts", "scheduled", "services-key", "skill-hub", "skills",
    "store-advisor", "studio", "tab-display", "user", "user-risk-consent", "v1",
    "wechat", "xiaomo-pet", "xiaomo-user", "deploy", "cron", "provider-manage",
    "token-quota-apply", "api-services", "agentic", "agents", "openapi", "config",
    "expert_agent", "cloud_vod", "stt", "house", "new_house", "city", "web_search",
    "ai_endpoints", "supabase-crypto", "supabase-volc", "magic_tool", "training",
    "proxy", "falcon", "auth", "rest", "functions", "storage",
}

# 明显的前端页面路由（即使同名也不作为 API 的弱证据；方法调用不受影响）
PAGE_ONLY = {
    "about", "app-library", "assistant", "case-plaza", "chat", "connectors", "expert",
    "experts", "import-project", "manage", "mobile", "my-processes", "my-usage",
    "nchat", "skills-hub", "space", "user-manual", "video-creation", "login",
    "deploy", "mspace", "scheduled", "my-memory", "asset-market", "security-notice",
}

CONTEXT_R = 110


def norm_path(p: str) -> str:
    p = p.split("?", 1)[0]
    p = TPL_VAR_RE.sub("{}", p)
    p = re.sub(r"/+", "/", p)
    return p


def plausible(p: str) -> bool:
    if not p.startswith("/") or p.startswith("//") or len(p) > 170:
        return False
    if STATIC_RE.search(p) or BAD_CHARS.search(p):
        return False
    if any(x in p for x in ("__", "node_modules", "src/", "assets/", "www.w3.org")):
        return False
    return True


def prefix_of(p: str) -> str:
    seg = [s for s in p.split("/") if s and s != "{}"]
    return seg[0] if seg else "/"


def context(text: str, i: int) -> str:
    s, e = max(0, i - CONTEXT_R), min(len(text), i + CONTEXT_R)
    return re.sub(r"\s+", " ", text[s:e]).strip()[:240]


def main() -> None:
    merged: dict[str, dict] = {}
    files = sorted(ASSETS.glob("*.js"))
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        found: list[tuple[str, str | None, str, str, str, list[str]]] = []
        for m in METHOD_RE.finditer(text):
            ctx = context(text, m.start())
            behind = text[max(0, m.start() - 260):m.start()]
            fn = ""
            fm = re.search(r"(?:async\s+)?([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{[^}]{0,240}$", behind)
            if fm:
                fn = fm.group(1)
            ahead = text[m.end():m.end() + 320]
            params: list[str] = []
            pm = re.search(r"params\s*:\s*\{([^}]{0,320})", ahead)
            if pm:
                params = re.findall(r"([A-Za-z_$][\w$]*)\s*:", pm.group(1))
            found.append((m.group(3), m.group(1).upper(), ctx, "method", fn, params))
        for m in CFG_RE.finditer(text):
            found.append((m.group(2), None, context(text, m.start()), "config", "", []))
        base_map: dict[str, str] = {}
        for bm in BASE_DEF_RE.finditer(text):
            base_map.setdefault(bm.group(1), bm.group(3).rstrip("/"))
        for bm in BASE_PROP_RE.finditer(text):
            base_map.setdefault("this", bm.group(2).rstrip("/"))
        for m in BASE_TPL_RE.finditer(text):
            var, suffix = m.group(1), m.group(2)
            base = base_map.get(var, "")
            raw = (base + suffix) if base else suffix
            found.append((raw, None, context(text, m.start()), "base-tpl", "", []))
        for m in QUOTED_RE.finditer(text):
            found.append((m.group(1), None, context(text, m.start()), "literal", "", []))

        for raw, method, ctx, kind, fn, params in found:
            if not plausible(raw):
                continue
            p = norm_path(raw)
            pref = prefix_of(p)
            strong = kind in {"method", "config", "base-tpl"}
            # 显式方法/配置/基址拼接：不受前缀白名单限制，避免漏掉新服务。
            # 裸字面量：仅保留已知 API 前缀，且丢弃纯页面路由。
            if not strong and pref not in API_PREFIXES:
                continue
            if kind == "literal" and pref in PAGE_ONLY and p.count("/") <= 2:
                continue
            key = p
            rec = merged.setdefault(key, {
                "path": p, "methods": set(), "sources": Counter(),
                "kinds": set(), "contexts": [], "hits": 0,
                "client_methods": Counter(), "query_params": Counter(),
            })
            rec["hits"] += 1
            rec["sources"][f.name] += 1
            rec["kinds"].add(kind)
            if method:
                rec["methods"].add(method)
            if fn:
                rec["client_methods"][fn] += 1
            for param in params:
                rec["query_params"][param] += 1
            if strong and len(rec["contexts"]) < 3:
                rec["contexts"].append({"file": f.name, "kind": kind, "text": ctx})

    out = []
    for rec in merged.values():
        rec["methods"] = sorted(rec["methods"])
        rec["kinds"] = sorted(rec["kinds"])
        total_sources = len(rec["sources"])
        rec["sources"] = [n for n, _ in rec["sources"].most_common(6)]
        rec["source_count"] = total_sources
        rec["client_methods"] = [n for n, _ in rec["client_methods"].most_common(5)]
        rec["query_params"] = [n for n, _ in rec["query_params"].most_common(12)]
        out.append(rec)
    out.sort(key=lambda r: (prefix_of(r["path"]), r["path"]))

    (OUT / "live-endpoints.json").write_text(
        json.dumps({"asset_files": len(files), "endpoint_count": len(out),
                    "endpoints": out}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    groups: dict[str, list[dict]] = defaultdict(list)
    for r in out:
        groups[prefix_of(r["path"])].append(r)
    lines = [
        "# Moma 当前线上前端 API 端点聚合（2026-12-10）", "",
        f"扫描 chunk：{len(files)}；候选端点：{len(out)}。",
        "`M`=显式方法调用；`C`=url 配置；`T`=基址模板拼接；`L`=普通字符串字面量（弱证据）。",
        "前端请求客户端通常统一加 `/api` 前缀；Falcon 应用统一加 `/falcon`。", "",
    ]
    for pref in sorted(groups):
        rows = groups[pref]
        lines.append(f"## /{pref}（{len(rows)}）")
        lines.append("")
        lines.append("| 方法 | 路径 | 客户端方法 | 主要 query 参数 | 证据 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for r in rows:
            methods = ",".join(r["methods"]) or "—"
            kinds = "".join({"method": "M", "config": "C", "base-tpl": "T", "literal": "L"}[k] for k in r["kinds"])
            fn = ", ".join(r["client_methods"][:2]) or "—"
            qp = ", ".join(r["query_params"][:8]) or "—"
            lines.append(f"| `{methods}` | `{r['path']}` | `{fn}` | {qp} | {kinds} |")
        lines.append("")
    (OUT / "live-endpoints.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"files={len(files)} endpoints={len(out)} groups={len(groups)}")
    for pref, rows in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        print(f"  /{pref:22s} {len(rows)}")


if __name__ == "__main__":
    main()
