#!/usr/bin/env python3
"""Generate the offline, zero-dependency BeikeMicroservice Architecture Dashboard.

Uses Python standard library AST parsing and strict repository verification to
build a developer-focused architecture workbench at:
    docs/architecture-dashboard.html

Security & Privacy:
- Never reads .env files, credential stores, private keys, or live SQLite DBs.
- Never embeds raw server IP addresses, tokens, cookies, PII, or OS user paths.
- Runs a built-in redaction and offline-only check before writing output HTML.
"""

from __future__ import annotations

import argparse
import ast
import copy
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
TEMPLATE_PATH = SCRIPT_DIR / "architecture_dashboard_template.html"
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "architecture-dashboard.html"
DEFAULT_SNAPSHOT_DOC = REPO_ROOT / "docs" / "commercial-cache-png-acceptance-2026-12-02.md"

try:
    from scripts import architecture_dashboard_data as dash_data
except ImportError:  # pragma: no cover - direct script execution from repo root
    if str(SCRIPT_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPT_DIR))
    import architecture_dashboard_data as dash_data  # type: ignore[no-redef]

IGNORE_DIR_PARTS = {
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".git",
    ".codex-roughcast-pytest-crm",
    ".codex-roughcast-pytest-media",
    ".codex-roughcast-pytest-media-full",
}

REDACTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}")),
    ("tgc", re.compile(r"TGT-[A-Za-z0-9-]{15,}")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----")),
    ("cn_mobile", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    (
        "non_loopback_ipv4",
        re.compile(
            r"(?<![\d.])(?!127\.0\.0\.1(?![\d.])|0\.0\.0\.0(?![\d.]))"
            r"(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
            r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\d.])"
        ),
    ),
    ("local_user_path", re.compile(r"[A-Za-z]:[\\/]Users[\\/]|/(?:Users|home)/[A-Za-z0-9._-]+/")),
    ("external_asset", re.compile(r"<(?:script|link|img)\b[^>]+\b(?:src|href)\s*=\s*[\"']https?://", re.I)),
]

HTTP_DECORATOR_METHODS = {"get", "post", "put", "delete", "patch", "options", "head"}


def _safe_rel(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT)).replace("\\", "/")


def resolve_href(rel_path: str, output_dir: Path) -> str:
    """Resolve a repo-relative path to a link href relative to `output_dir`."""
    clean = rel_path.replace("\\", "/").removeprefix("./")
    target = (REPO_ROOT / clean).resolve()
    try:
        target.relative_to(REPO_ROOT.resolve())
    except ValueError as exc:
        raise ValueError(f"Path escapes repository root: {rel_path}") from exc
    if not target.exists():
        raise FileNotFoundError(f"Referenced source/doc path does not exist: {clean}")

    # Keep generated links repo-relative even if output_dir is a temp folder in tests.
    resolved_out = output_dir.resolve()
    try:
        resolved_out.relative_to(REPO_ROOT.resolve())
        base_dir = resolved_out
    except ValueError:
        base_dir = DEFAULT_OUTPUT.parent.resolve()
    return os.path.relpath(target, base_dir).replace("\\", "/")


def make_link(rel_path: str, output_dir: Path) -> dict[str, str]:
    clean = rel_path.replace("\\", "/").removeprefix("./")
    return {"path": clean, "href": resolve_href(clean, output_dir)}


def count_code(rel_dir: str, exts: tuple[str, ...] = (".py",)) -> dict[str, int]:
    base = REPO_ROOT / rel_dir
    if not base.exists():
        return {"files": 0, "lines": 0}
    files = 0
    lines = 0
    for path in base.rglob("*"):
        if any(part in IGNORE_DIR_PARTS for part in path.parts):
            continue
        if path.is_file() and path.suffix in exts:
            files += 1
            try:
                with path.open("r", encoding="utf-8", errors="ignore") as fh:
                    lines += sum(1 for _ in fh)
            except OSError:
                pass
    return {"files": files, "lines": lines}


def parse_catalog_yaml() -> list[dict[str, Any]]:
    path = REPO_ROOT / "services" / "catalog.yaml"
    if not path.exists():
        return []
    items: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    active_list_key: str | None = None
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- name:"):
            if cur:
                items.append(cur)
            cur = {"name": stripped.split(":", 1)[1].strip(), "dependencies": []}
            active_list_key = None
        elif cur is not None and active_list_key and stripped.startswith("- "):
            cur.setdefault(active_list_key, []).append(stripped[2:].strip())
        elif cur is not None and ":" in stripped:
            active_list_key = None
            k, v = stripped.split(":", 1)
            key = k.strip()
            val = v.strip()
            if key == "dependencies":
                if val == "[]":
                    cur["dependencies"] = []
                elif val.startswith("[") and val.endswith("]"):
                    inner = val[1:-1].strip()
                    cur["dependencies"] = [x.strip().strip("'\"") for x in inner.split(",") if x.strip()]
                elif val == "":
                    cur["dependencies"] = []
                    active_list_key = "dependencies"
                else:
                    cur["dependencies"] = [val]
            else:
                cur[key] = val
    if cur:
        items.append(cur)
    return items


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _const_bool(node: ast.AST | None) -> bool | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    return None


def _join_url_paths(*parts: str) -> str:
    cleaned = [p.strip("/") for p in parts if p and p.strip("/")]
    if not cleaned:
        return "/"
    return "/" + "/".join(cleaned)


def _extract_router_prefixes_ast(tree: ast.AST) -> dict[str, str]:
    prefixes: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            fn = node.value.func
            fn_name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if fn_name != "APIRouter":
                continue
            prefix = ""
            for kw in node.value.keywords:
                if kw.arg == "prefix":
                    prefix = _const_str(kw.value) or ""
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    prefixes[tgt.id] = prefix
    return prefixes


def _extract_literal_values(tree: ast.AST, alias_name: str) -> list[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == alias_name for t in node.targets):
                val = node.value
                if isinstance(val, ast.Subscript):
                    sl = val.slice
                    if isinstance(sl, ast.Tuple):
                        out = [_const_str(elt) for elt in sl.elts]
                        return [x for x in out if x is not None]
    return []


def _analyze_handler_body(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    called: set[str] = set()
    biz_allowlist: list[str] | None = None
    for sub in ast.walk(fn_node):
        if isinstance(sub, ast.Name):
            called.add(sub.id)
        elif isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Name):
                called.add(sub.func.id)
            elif isinstance(sub.func, ast.Attribute):
                called.add(sub.func.attr)
            for arg in sub.args:
                if isinstance(arg, ast.Name):
                    called.add(arg.id)
        elif isinstance(sub, ast.Compare):
            if (
                isinstance(sub.left, ast.Name)
                and sub.left.id == "biz"
                and any(isinstance(op, (ast.NotIn, ast.In)) for op in sub.ops)
                and sub.comparators
                and isinstance(sub.comparators[0], (ast.Tuple, ast.List, ast.Set))
            ):
                vals = [_const_str(elt) for elt in sub.comparators[0].elts]
                clean_vals = [v for v in vals if v is not None]
                if clean_vals:
                    biz_allowlist = clean_vals
    return {"called": called, "biz_allowlist": biz_allowlist}


def _scan_route_file_ast(
    rel_path: str,
    *,
    service: str,
    base_prefix: str = "",
    process: str = "main",
    default_kind: str = "native",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    path = REPO_ROOT / rel_path
    if not path.is_file():
        return [], []
    txt = path.read_text(encoding="utf-8", errors="ignore")
    tree = ast.parse(txt, filename=rel_path)
    router_prefixes = _extract_router_prefixes_ast(tree)
    biz_literals = _extract_literal_values(tree, "Business")

    routes: list[dict[str, Any]] = []
    mounts: list[dict[str, Any]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "mount":
            mount_path = _const_str(node.args[0]) if node.args else None
            mount_name = None
            for kw in node.keywords:
                if kw.arg == "name":
                    mount_name = _const_str(kw.value)
            if mount_path:
                mounts.append(
                    {
                        "service": service,
                        "path": mount_path,
                        "name": mount_name or "static",
                        "file": rel_path,
                        "line": node.lineno,
                    }
                )
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)):
                continue
            method_attr = dec.func.attr.lower()
            target_obj = dec.func.value.id if isinstance(dec.func.value, ast.Name) else ""
            methods: list[str] = []
            if method_attr in HTTP_DECORATOR_METHODS:
                methods = [method_attr.upper()]
            elif method_attr == "api_route":
                for kw in dec.keywords:
                    if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)):
                        methods = [
                            str(c).upper()
                            for c in (_const_str(e) for e in kw.value.elts)
                            if c
                        ]
                if not methods:
                    methods = ["GET"]
            else:
                continue

            sub_path = _const_str(dec.args[0]) if dec.args else ""
            if sub_path is None:
                continue

            if target_obj == "app":
                full_path = sub_path if sub_path.startswith("/") else "/" + sub_path
            else:
                local_prefix = router_prefixes.get(target_obj, "")
                full_path = _join_url_paths(base_prefix, local_prefix, sub_path)

            include_in_schema = True
            for kw in dec.keywords:
                if kw.arg == "include_in_schema":
                    b = _const_bool(kw.value)
                    if b is not None:
                        include_in_schema = b

            body_info = _analyze_handler_body(node)
            called = body_info["called"]
            kind = default_kind
            notes: list[str] = []

            if service == "store_media" and rel_path.endswith("app/main.py"):
                is_proxy_call = bool(called & {"_proxy_crm", "_archive_dashboard_proxy"})
                is_local_login = "store_media_login" in called
                if is_proxy_call and is_local_login:
                    kind = "hybrid"
                    notes.append(
                        "混合分发：带请求体或 Content-Type 时走本地登录，空请求体反代 crm_connector 扫码登录"
                    )
                elif is_proxy_call:
                    kind = "proxy"
                    notes.append("经 _proxy_crm 透传/反代至 crm_connector")
                if body_info["biz_allowlist"]:
                    allowed = ", ".join(body_info["biz_allowlist"])
                    notes.append(f"运行时白名单仅允许 biz ∈ {{{allowed}}}，其余返回 404")

            if "{biz}" in full_path and biz_literals and service == "crm_connector":
                notes.append("参数化路径：biz ∈ {" + ", ".join(biz_literals) + "}")
            if not include_in_schema:
                notes.append("include_in_schema=False")

            for meth in methods:
                routes.append(
                    {
                        "service": service,
                        "process": process,
                        "method": meth,
                        "path": full_path,
                        "file": rel_path,
                        "line": node.lineno,
                        "handler": node.name,
                        "kind": kind,
                        "include_in_schema": include_in_schema,
                        "runtime_note": "；".join(notes),
                    }
                )
    return routes, mounts


def _discover_pv_endpoint_files() -> list[str]:
    router_file = REPO_ROOT / "services" / "property_verification" / "app" / "api" / "router.py"
    if not router_file.is_file():
        return []
    tree = ast.parse(router_file.read_text(encoding="utf-8", errors="ignore"))
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "app.api.v1.endpoints":
            for alias in node.names:
                imported_modules.add(alias.name)
    included: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "include_router":
            if node.args and isinstance(node.args[0], ast.Attribute) and isinstance(node.args[0].value, ast.Name):
                mod = node.args[0].value.id
                if mod in imported_modules:
                    rel = f"services/property_verification/app/api/v1/endpoints/{mod}.py"
                    if (REPO_ROOT / rel).is_file():
                        included.append(rel)
    return sorted(set(included))


def extract_http_routes_ast(output_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    raw_routes: list[dict[str, Any]] = []
    mounts: list[dict[str, Any]] = []

    scan_targets = [
        ("services/crm_connector/app/main.py", "crm_connector", "", "http (:8020)", "native"),
        ("services/crm_connector/app/api/router.py", "crm_connector", "", "http (:8020)", "native"),
        ("services/crm_connector/app/api/archive_dashboard.py", "crm_connector", "", "http (:8020)", "native"),
        ("services/crm_connector/app/authd/server.py", "crm_connector", "", "crm-authd (:8021)", "authd_subservice"),
        ("services/store_media/app/main.py", "store_media", "", "http (:8010/:8080)", "native"),
        ("services/store_media/app/api/router.py", "store_media", "", "http (:8010/:8080)", "native"),
        ("services/property_verification/app/main.py", "property_verification", "", "http (:8000)", "native"),
    ]
    for pv_rel in _discover_pv_endpoint_files():
        scan_targets.append((pv_rel, "property_verification", "/api/v1", "http (:8000)", "native"))

    for rel_path, svc, base_prefix, process, default_kind in scan_targets:
        r_list, m_list = _scan_route_file_ast(
            rel_path,
            service=svc,
            base_prefix=base_prefix,
            process=process,
            default_kind=default_kind,
        )
        raw_routes.extend(r_list)
        mounts.extend(m_list)

    # Deduplicate by (service, process, method, path) in registration order; track shadowed decorators.
    seen: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    dedup_routes: list[dict[str, Any]] = []
    shadowed_routes: list[dict[str, Any]] = []

    for route in raw_routes:
        key = (route["service"], route["process"], route["method"], route["path"])
        if key in seen:
            winner = seen[key]
            shadowed_routes.append(
                {
                    "service": route["service"],
                    "method": route["method"],
                    "path": route["path"],
                    "shadowed_file": route["file"],
                    "shadowed_line": route["line"],
                    "shadowed_by_file": winner["file"],
                    "shadowed_by_line": winner["line"],
                }
            )
            extra_note = f"运行时遮蔽 {route['file']}:{route['line']}::{route['handler']}"
            if not winner["include_in_schema"] and route["include_in_schema"]:
                extra_note += "（前置设 include_in_schema=False 而被遮蔽路由未设，OpenAPI 仍描述被遮蔽端点，运行时双语义和 OpenAPI 契约不一致）"
            winner["runtime_note"] = (
                f"{winner['runtime_note']}；{extra_note}" if winner["runtime_note"] else extra_note
            )
            continue
        item = dict(route)
        item["file_href"] = resolve_href(item["file"], output_dir)
        seen[key] = item
        dedup_routes.append(item)

    static_dir_map = {
        "store_media": REPO_ROOT / "services" / "store_media" / "static",
        "property_verification": REPO_ROOT / "services" / "property_verification" / "static",
    }
    enriched_mounts: list[dict[str, Any]] = []
    for m in mounts:
        sdir = static_dir_map.get(m["service"])
        pages = sorted(f.name for f in sdir.glob("*.html") if f.is_file()) if sdir and sdir.exists() else []
        enriched_mounts.append(
            {
                **m,
                "file_href": resolve_href(m["file"], output_dir),
                "static_html_files": pages,
            }
        )

    by_kind: dict[str, int] = {}
    by_service: dict[str, int] = {}
    for r in dedup_routes:
        by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
        by_service[r["service"]] = by_service.get(r["service"], 0) + 1

    meta = {
        "scan_method": "Python AST 静态解析（装饰器、APIRouter prefix、include_router、StaticFiles 挂载）",
        "ast_decorator_count": len(raw_routes),
        "effective_route_count": len(dedup_routes),
        "shadowed_count": len(shadowed_routes),
        "shadowed_routes": shadowed_routes,
        "by_kind": by_kind,
        "by_service": by_service,
        "mounts": enriched_mounts,
        "framework_builtin": ["/docs", "/openapi.json", "/redoc"],
        "limitations": [
            "仓库静态 AST 扫描不启动 FastAPI 应用，不代表运行期完整 app.routes 与中间件行为（含 FastAPI 自带 /docs、/openapi.json、/redoc）。",
            "store_media/app/main.py 在 include_router 前注册了 12 个路由：其中 11 个为纯反代，POST /api/v1/auth/login 为混合分发（有请求体/Content-Type 走本地登录、空体反代 CRM 扫码）并在运行时遮蔽 router.py::login；因前置路由设 include_in_schema=False 而 router.py 未设，OpenAPI 仍描述后注册的本地密码登录，未表达前置双语义（运行时双语义和 OpenAPI 契约不一致）。",
            "store_media /api/v1/archive/{biz}/dashboard 与 /issues 运行时白名单仅允许 rental / sale（商办返回 404）；crm_connector 则展开支持 rental / sale / commercial_rental / commercial_sale 四域。",
            "crm_connector 中 crm-authd (:8021) 为独立本地认证子进程（4 个 /api/v1/auth/* 端点），与主服务 :8020 分离运行。",
            "crm_connector 商办接口仅存在 /listings/commercial/{context,filter-options} 与后台归档接口，尚未实现商办实时列表/详情 HTTP 查询接口。",
        ],
    }
    return dedup_routes, meta


def _parse_mcp_server_ast(rel_path: str) -> list[dict[str, Any]]:
    path = REPO_ROOT / rel_path
    if not path.is_file():
        return []
    tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=rel_path)
    tools: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr == "tool"):
                continue
            tool_name = None
            description = ""
            read_only: bool | None = None
            for kw in dec.keywords:
                if kw.arg == "name":
                    tool_name = _const_str(kw.value)
                elif kw.arg == "description":
                    description = _const_str(kw.value) or ""
                elif kw.arg == "annotations" and isinstance(kw.value, ast.Call):
                    for akw in kw.value.keywords:
                        if akw.arg == "read_only_hint":
                            read_only = _const_bool(akw.value)
            tools.append(
                {
                    "name": tool_name or node.name,
                    "description": description,
                    "read_only": read_only,
                    "line": node.lineno,
                }
            )
    return tools


def _parse_crm_mcp_definitions_ast(rel_path: str) -> dict[str, dict[str, Any]]:
    path = REPO_ROOT / rel_path
    if not path.is_file():
        return {}
    tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"), filename=rel_path)
    defs: dict[str, dict[str, Any]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "McpToolDefinition":
            name = None
            module_id = "platform.connection"
            read_only = True
            for kw in node.keywords:
                if kw.arg == "name":
                    name = _const_str(kw.value)
                elif kw.arg == "module_id":
                    module_id = _const_str(kw.value) or module_id
                elif kw.arg == "read_only":
                    b = _const_bool(kw.value)
                    if b is not None:
                        read_only = b
            if name:
                defs[name] = {"module_id": module_id, "read_only": read_only, "line": node.lineno}
    return defs


def extract_mcp_tools_ast(output_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    crm_server_rel = "services/crm_connector/app/mcp/server.py"
    crm_tools_rel = "services/crm_connector/app/mcp/tools.py"
    pv_server_rel = "services/property_verification/app/mcp/server.py"

    crm_defs = _parse_crm_mcp_definitions_ast(crm_tools_rel)
    crm_registered = _parse_mcp_server_ast(crm_server_rel)
    pv_registered = _parse_mcp_server_ast(pv_server_rel)

    crm_names_server = [t["name"] for t in crm_registered]
    crm_names_defs = list(crm_defs.keys())
    crm_consistent = set(crm_names_server) == set(crm_names_defs) and len(crm_names_server) == len(crm_names_defs)

    tools: list[dict[str, Any]] = []
    for item in crm_registered:
        meta = crm_defs.get(item["name"], {})
        tools.append(
            {
                "service": "crm_connector",
                "name": item["name"],
                "module_id": meta.get("module_id", "未在 tools.py 声明"),
                "read_only": item["read_only"] if item["read_only"] is not None else meta.get("read_only", True),
                "source": crm_server_rel,
                "source_href": resolve_href(crm_server_rel, output_dir),
                "line": item["line"],
                "description": item["description"][:140] + ("…" if len(item["description"]) > 140 else ""),
            }
        )
    for item in pv_registered:
        tools.append(
            {
                "service": "property_verification",
                "name": item["name"],
                "module_id": "property_verification.mcp",
                "read_only": item["read_only"] if item["read_only"] is not None else False,
                "source": pv_server_rel,
                "source_href": resolve_href(pv_server_rel, output_dir),
                "line": item["line"],
                "description": item["description"][:140] + ("…" if len(item["description"]) > 140 else ""),
            }
        )

    by_service = {
        "crm_connector": len(crm_registered),
        "property_verification": len(pv_registered),
        "store_media": 0,
    }
    commercial_count = sum(1 for t in tools if "commercial" in t["name"].lower())
    scan_meta = {
        "scan_method": "AST 仅识别真实 @server.tool(...) / McpToolDefinition(...) 注册，不再按普通 name= 字符串计数",
        "total_count": len(tools),
        "by_service": by_service,
        "crm_registry_consistent": crm_consistent,
        "crm_tools_py_count": len(crm_defs),
        "commercial_tools_count": commercial_count,
        "limitations": [
            "仅枚举通过 MCPServer @server.tool 装饰器实际注册的 stdio 工具；store_media 未提供 MCP Server。",
            "CRM 已注册工具仅覆盖连接状态、当前主体、住宅租赁/地图、托管（省心租）与住宅买卖/地图，清单中不包含商办（商铺/写字楼）查询工具。",
            "pv-mcp 为指向已部署 property_verification HTTP 服务的 stdio 薄客户端，工具可执行性依赖目标 PV_BASE_URL 实例。",
        ],
    }
    return tools, scan_meta


def parse_latest_production_snapshot(
    output_dir: Path, snapshot_doc: Path | None = None
) -> dict[str, Any]:
    doc = snapshot_doc if snapshot_doc is not None else DEFAULT_SNAPSHOT_DOC
    try:
        doc_rel = _safe_rel(doc.resolve()) if doc.is_absolute() else str(doc).replace("\\", "/")
    except ValueError:
        doc_rel = doc.name

    source_exists = doc.is_file()
    source_href = resolve_href(doc_rel, output_dir) if source_exists and (REPO_ROOT / doc_rel).is_file() else None

    static_rows = []
    for p in dash_data.STATIC_ARCHIVE_PIPELINES:
        static_rows.append(
            {
                "key": p["key"],
                "label": p["label"],
                "db": p["db"],
                "upstream": p["upstream"],
                "default_flag": p["default_flag"],
                "window": p["window"],
                "strategy": p["strategy"],
                "source_path": p["source_path"],
                "source_href": resolve_href(p["source_path"], output_dir),
                "total": None,
                "detail_done": None,
                "detail_pct": None,
            }
        )

    snapshot: dict[str, Any] = {
        "available": False,
        "source_exists": source_exists,
        "parse_status": "missing_source" if not source_exists else "parse_failed",
        "source_doc": doc_rel if source_exists else None,
        "source_href": source_href,
        "expected_doc": doc_rel,
        "release": None,
        "snapshot_time": None,
        "pipelines": static_rows,
        "total_listings": None,
        "total_details": None,
        "matched_pipeline_count": 0,
        "expected_pipeline_count": len(static_rows),
    }
    if not source_exists:
        return snapshot

    txt = doc.read_text(encoding="utf-8", errors="ignore")
    m_rel = re.search(r"最新生产版本[：:]\s*([A-Za-z0-9._-]+)", txt)
    if m_rel:
        snapshot["release"] = m_rel.group(1)

    m_date = re.search(r"^#[^\n]*[（(](\d{4}-\d{2}-\d{2})[）)]", txt, re.M)
    if not m_date:
        m_date = re.search(r"(\d{4}-\d{2}-\d{2})", doc.name)
    m_time = re.search(r"北京时间\s*(\d{1,2}:\d{2})", txt)
    if m_date and m_time:
        snapshot["snapshot_time"] = f"{m_date.group(1)} {m_time.group(1)} CST"
    elif m_time:
        snapshot["snapshot_time"] = f"{m_time.group(1)} CST"

    row_pat = re.compile(r"^\|\s*(住宅租赁|住宅买卖|商办出租|商办出售)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|$", re.M)
    parsed_by_label: dict[str, tuple[int, int]] = {}
    for m in row_pat.finditer(txt):
        parsed_by_label[m.group(1)] = (int(m.group(2)), int(m.group(3)))

    matched = 0
    total_listings = 0
    total_details = 0
    for row in snapshot["pipelines"]:
        if row["label"] in parsed_by_label:
            total, detail = parsed_by_label[row["label"]]
            row["total"] = total
            row["detail_done"] = detail
            row["detail_pct"] = round(detail * 100.0 / total, 2) if total > 0 else (100.0 if detail > 0 else 0.0)
            if row["key"] in ("commercial_rental", "commercial_sale") and total > 0:
                row["default_flag"] = f"{row['default_flag']} · 历史验收曾启用"
            total_listings += total
            total_details += detail
            matched += 1

    snapshot["matched_pipeline_count"] = matched
    if matched == len(static_rows):
        snapshot["total_listings"] = total_listings
        snapshot["total_details"] = total_details

    has_any = bool(snapshot["release"] is not None or snapshot["snapshot_time"] is not None or matched > 0)
    snapshot["available"] = has_any
    if snapshot["release"] is not None and snapshot["snapshot_time"] is not None and matched == len(static_rows):
        snapshot["parse_status"] = "ok"
    elif has_any:
        snapshot["parse_status"] = "partial"
    else:
        snapshot["parse_status"] = "parse_failed"
    return snapshot


def read_git_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "available": False,
        "branch": None,
        "head": None,
        "dirty_count": None,
        "commits": [],
    }
    try:
        info["branch"] = subprocess.check_output(
            ["git", "branch", "--show-current"], cwd=REPO_ROOT, text=True, encoding="utf-8", errors="ignore"
        ).strip() or None
        info["head"] = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT, text=True, encoding="utf-8", errors="ignore"
        ).strip() or None
        status_out = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=REPO_ROOT, text=True, encoding="utf-8", errors="ignore"
        )
        info["dirty_count"] = len([ln for ln in status_out.splitlines() if ln.strip()])
        log_out = subprocess.check_output(
            ["git", "log", "-n", "12", "--pretty=format:%h|%ad|%s", "--date=short"],
            cwd=REPO_ROOT,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        for line in log_out.splitlines():
            parts = line.split("|", 2)
            if len(parts) == 3:
                info["commits"].append({"hash": parts[0], "date": parts[1], "subject": parts[2]})
        info["available"] = bool(info["branch"] or info["head"])
    except Exception:
        pass
    return info


def _enrich_links_list(paths: list[str], output_dir: Path) -> list[dict[str, str]]:
    return [make_link(p, output_dir) for p in paths]


def validate_cross_references(data: dict[str, Any]) -> None:
    node_ids = {n["id"] for n in data["nodes"]}
    cap_ids = {c["id"] for c in data["capabilities"]}
    imp_ids = {i["id"] for i in data["improvements"]}

    for edge in data["edges"]:
        if edge["from"] not in node_ids or edge["to"] not in node_ids:
            raise ValueError(f"Edge {edge['id']} references unknown node: {edge['from']} -> {edge['to']}")

    for node in data["nodes"]:
        for cid in node.get("capability_ids", []):
            if cid not in cap_ids:
                raise ValueError(f"Node {node['id']} references unknown capability: {cid}")
        for iid in node.get("improvement_ids", []):
            if iid not in imp_ids:
                raise ValueError(f"Node {node['id']} references unknown improvement: {iid}")

    for cap in data["capabilities"]:
        for nid in cap.get("node_ids", []):
            if nid not in node_ids:
                raise ValueError(f"Capability {cap['id']} references unknown node: {nid}")
        for iid in cap.get("improvement_ids", []):
            if iid not in imp_ids:
                raise ValueError(f"Capability {cap['id']} references unknown improvement: {iid}")

    for imp in data["improvements"]:
        for nid in imp.get("node_ids", []):
            if nid not in node_ids:
                raise ValueError(f"Improvement {imp['id']} references unknown node: {nid}")
        for cid in imp.get("capability_ids", []):
            if cid not in cap_ids:
                raise ValueError(f"Improvement {imp['id']} references unknown capability: {cid}")


def _dashboard_source(path: str) -> dict[str, Any]:
    try:
        data = json.loads((REPO_ROOT / path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _dashboard_count(data: Any, key: str) -> int | None:
    value = data.get(key) if isinstance(data, dict) else None
    return value if type(value) is int and value >= 0 else None


def _dashboard_date(value: Any) -> str | None:
    if not isinstance(value, str) or not re.match(r"^\d{4}-\d{2}-\d{2}(?:T|$)", value):
        return None
    try:
        return dt.date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return None


def collect_enterprise_views(output_dir: Path) -> dict[str, Any]:
    """Project reviewed entry points and counts into the local dashboard."""
    architecture_dir = "docs/ke-ecosystem-architecture-2026-11-27"
    security_dir = "docs/ke-bypass-security-testing-2026-11-29"

    def source_links(*paths: str) -> list[dict[str, str]]:
        return [make_link(path, output_dir) for path in paths if (REPO_ROOT / path).is_file()]

    ecosystem = _dashboard_source(f"{architecture_dir}/final_ecosystem_dataset.json")
    calibrated = ecosystem.get("calibrated_review_view")
    calibrated = calibrated if isinstance(calibrated, dict) else {}
    network = calibrated.get("network_observation_status_counts")
    profiles = ecosystem.get("deep_profiled_sites")
    audit = _dashboard_source(f"{security_dir}/CURRENT_STATUS.json")
    reconciliation = audit.get("baseline_reconciliation")
    regression = audit.get("offline_regression")
    api_followup = audit.get("six_none_followup_2026_11_30")
    located = _dashboard_count(api_followup, "hosts_with_located_real_api")
    unlocated = _dashboard_count(api_followup, "hosts_without_located_real_api")
    audit_date = _dashboard_date(audit.get("review_date"))

    return {
        "architecture": {
            "available": bool(calibrated) and isinstance(profiles, list),
            "date": _dashboard_date(ecosystem.get("generated_at_utc")),
            "observed": len(profiles) if isinstance(profiles, list) else None,
            "groups": _dashboard_count(calibrated, "candidate_entry_groups_after_redirect_dedup"),
            "public_ab": _dashboard_count(network, "public_direct_ab"),
            "intranet_only_ab": _dashboard_count(network, "intranet_ab_direct_untested"),
            "public_failed_ab": _dashboard_count(network, "dual_network_direct_failed_intranet_ab"),
            "crm_entry": dash_data.ENTERPRISE_CRM_URL,
            "local_connector_base": dash_data.ENTERPRISE_LOCAL_CONNECTOR_BASE,
            "local_connector_bases": list(dash_data.ENTERPRISE_LOCAL_CONNECTOR_BASES),
            "entry_groups": [
                {
                    "title": title,
                    "entries": [
                        {
                            "entry_id": dash_data.ENTERPRISE_SSO_ENTRY_IDS.get(name) if (url and name in dash_data.ENTERPRISE_SSO_ENTRY_IDS) else None,
                            "name": name,
                            "url": url,
                            "host": urlparse(url).hostname if url else None,
                            "network_code": network,
                            "network_tag": dash_data.ENTERPRISE_ENTRY_NETWORK_TAG.get(network, ""),
                            "network": dash_data.ENTERPRISE_ENTRY_NETWORK[network],
                            "login_kind": login,
                            "login": dash_data.ENTERPRISE_ENTRY_LOGIN.get(login),
                            "login_note": dash_data.ENTERPRISE_ENTRY_LOGIN_NOTES.get(login),
                            "runtime_note": dash_data.ENTERPRISE_ENTRY_RUNTIME_NOTES.get(name),
                            "uses_sso": bool(url and name in dash_data.ENTERPRISE_SSO_ENTRY_IDS),
                        }
                        for name, url, network, login in entries
                    ],
                }
                for title, entries in dash_data.ENTERPRISE_ENTRY_GROUPS
            ],
            "sources": source_links(
                f"{architecture_dir}/03-enterprise-system-architecture.md",
                "docs/crm-sso-entry-review-2026-11-26/README.md",
                "docs/ke-app-credential-reuse.md",
                f"{security_dir}/six-none-api-coverage-2026-11-30.md",
                f"{architecture_dir}/README.md",
            ),
        },
        "security": {
            "available": audit_date is not None and isinstance(reconciliation, dict),
            "date": audit_date,
            "ledger_hosts": _dashboard_count(reconciliation, "latest_ledger_hosts"),
            "regression_passed": _dashboard_count(regression, "passed"),
            "regression_total": _dashboard_count(regression, "total"),
            "api_located": located,
            "api_scope": located + unlocated if located is not None and unlocated is not None else None,
            "sources": source_links(f"{security_dir}/README.md"),
        },
    }


def collect_project_data(
    output_dir: Path | None = None,
    snapshot_doc: Path | None = None,
) -> dict[str, Any]:
    target_dir = (output_dir or DEFAULT_OUTPUT.parent).resolve()
    catalog = {c["name"]: c for c in parse_catalog_yaml()}
    routes, http_meta = extract_http_routes_ast(target_dir)
    mcp_tools, mcp_meta = extract_mcp_tools_ast(target_dir)
    production = parse_latest_production_snapshot(target_dir, snapshot_doc=snapshot_doc)

    nodes = copy.deepcopy(dash_data.NODES)
    for n in nodes:
        n["sources"] = _enrich_links_list(list(n.pop("source_paths", [])), target_dir)

    edges = copy.deepcopy(dash_data.EDGES)
    for e in edges:
        e["evidence"] = _enrich_links_list(list(e.pop("evidence_paths", [])), target_dir)

    capabilities = copy.deepcopy(dash_data.CAPABILITIES)
    for c in capabilities:
        c["sources"] = _enrich_links_list(list(c.pop("source_paths", [])), target_dir)

    improvements = copy.deepcopy(dash_data.IMPROVEMENTS)
    for imp in improvements:
        imp["evidence"] = _enrich_links_list(list(imp.pop("evidence_paths", [])), target_dir)

    deploy_units = copy.deepcopy(dash_data.DEPLOY_UNITS)
    for u in deploy_units:
        u["sources"] = _enrich_links_list(list(u.pop("source_paths", [])), target_dir)

    packages_meta = []
    for p in dash_data.PACKAGES_META:
        packages_meta.append(
            {
                "name": p["name"],
                "desc": p["desc"],
                "code": count_code(f"packages/{p['name']}"),
                "source": make_link(p["path"], target_dir),
            }
        )

    skeletons = []
    for s in dash_data.SKELETONS_META:
        exts = tuple(s["exts"].split(","))
        skeletons.append(
            {
                "name": s["name"],
                "status": s["status"],
                "code": count_code(s["name"].rstrip("/"), exts),
                "source": make_link(s["path"], target_dir),
            }
        )

    boundary_rules = [
        {**r, "source": make_link(r["path"], target_dir)}
        for r in dash_data.BOUNDARY_RULES
    ]
    research_hub = [
        {**item, "source": make_link(item["path"], target_dir)}
        for item in dash_data.RESEARCH_HUB
        if (REPO_ROOT / item["path"]).is_file()
    ]

    services_meta = [
        {
            "id": "store_media",
            "name": "store_media",
            "cn_name": "门店大屏媒体发布、清水房评分与代理入口",
            "port": "8010 (本地) / 8080 (systemd & Compose)",
            "deploy_mode": "systemd 模板 (:8080, 有历史记录) & Docker Compose",
            "catalog_maturity": catalog.get("store_media", {}).get("maturity", "未知"),
            "catalog_owner": catalog.get("store_media", {}).get("owner", "未知"),
            "catalog_dependencies": catalog.get("store_media", {}).get("dependencies", []),
            "observed_dependencies": ["crm_connector (HTTP 只读抓取 + 前置反代)"],
            "config_prefix": catalog.get("store_media", {}).get("config_prefix", "SM_"),
            "health_path": catalog.get("store_media", {}).get("health_path", "/api/v1/health"),
            "app_code": count_code("services/store_media/app"),
            "test_code": count_code("services/store_media/tests"),
            "static_pages": sorted(
                f.name for f in (REPO_ROOT / "services/store_media/static").glob("*.html") if f.is_file()
            ),
            "route_count": http_meta["by_service"].get("store_media", 0),
            "mcp_count": mcp_meta["by_service"].get("store_media", 0),
            "data_stores": ["store_media.sqlite3 (stores/users/media/roughcast_*)", "/var/lib/store-media"],
            "source": make_link("services/store_media/README.md", target_dir),
        },
        {
            "id": "crm_connector",
            "name": "crm_connector",
            "cn_name": "CRM 连接器、四源房源归档与双视觉中台",
            "port": "127.0.0.1:8020 (HTTP) / 127.0.0.1:8021 (crm-authd) / stdio (crm-mcp)",
            "deploy_mode": "systemd 模板 (loopback:8020 + 2 独立视觉 Worker, 有历史记录)",
            "catalog_maturity": catalog.get("crm_connector", {}).get("maturity", "未知"),
            "catalog_owner": catalog.get("crm_connector", {}).get("owner", "未知"),
            "catalog_dependencies": catalog.get("crm_connector", {}).get("dependencies", []),
            "observed_dependencies": ["上游 CAS/CRM 域名 (lease-pz, house.link, trusteeship, listing-de)"],
            "config_prefix": catalog.get("crm_connector", {}).get("config_prefix", "CC_"),
            "health_path": catalog.get("crm_connector", {}).get("health_path", "/api/v1/health"),
            "app_code": count_code("services/crm_connector/app"),
            "test_code": count_code("services/crm_connector/tests"),
            "static_pages": sorted(
                f.name for f in (REPO_ROOT / "services/crm_connector/app/static").glob("*.html") if f.is_file()
            ),
            "route_count": http_meta["by_service"].get("crm_connector", 0),
            "mcp_count": mcp_meta["by_service"].get("crm_connector", 0),
            "data_stores": [
                "rental_archive.sqlite3",
                "sale_archive.sqlite3",
                "commercial_rental_archive.sqlite3",
                "commercial_sale_archive.sqlite3",
                "archive_vision.sqlite3",
                "credential_store.bin",
            ],
            "source": make_link("services/crm_connector/README.md", target_dir),
        },
        {
            "id": "property_verification",
            "name": "property_verification",
            "cn_name": "不动产权证 OCR 与政务查档核验服务",
            "port": "8000 (HTTP/SSE) / stdio (pv-mcp)",
            "deploy_mode": "独立 Uvicorn / systemd 模板 / Dockerfile / pv-mcp 薄客户端",
            "catalog_maturity": catalog.get("property_verification", {}).get("maturity", "未知"),
            "catalog_owner": catalog.get("property_verification", {}).get("owner", "未知"),
            "catalog_dependencies": catalog.get("property_verification", {}).get("dependencies", []),
            "observed_dependencies": ["OpenRouter/NVIDIA 视觉模型 + Playwright 住建蓉e办"],
            "config_prefix": catalog.get("property_verification", {}).get("config_prefix", "PV_"),
            "health_path": catalog.get("property_verification", {}).get("health_path", "/api/v1/health"),
            "app_code": count_code("services/property_verification/app"),
            "test_code": count_code("services/property_verification/tests"),
            "static_pages": sorted(
                f.name for f in (REPO_ROOT / "services/property_verification/static").glob("*.html") if f.is_file()
            ),
            "route_count": http_meta["by_service"].get("property_verification", 0),
            "mcp_count": mcp_meta["by_service"].get("property_verification", 0),
            "data_stores": ["storage/verify_jobs/ (原件核验即删，截图留 7 天)"],
            "source": make_link("services/property_verification/README.md", target_dir),
        },
    ]

    payload = {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "repo_name": "BeikeMicroservice",
        "git": read_git_info(),
        "production": production,
        "domains": copy.deepcopy(dash_data.DOMAINS),
        "nodes": nodes,
        "edges": edges,
        "capabilities": capabilities,
        "improvements": improvements,
        "services": services_meta,
        "packages": packages_meta,
        "skeletons": skeletons,
        "deploy_units": deploy_units,
        "boundary_rules": boundary_rules,
        "research_hub": research_hub,
        "enterprise": collect_enterprise_views(target_dir),
        "workbench": copy.deepcopy(dash_data.WORKBENCH_CONFIG),
        "routes": routes,
        "mcp_tools": mcp_tools,
        "scan_meta": {"http": http_meta, "mcp": mcp_meta},
        "catalog_link": make_link("services/catalog.yaml", target_dir),
        "generator_link": make_link("scripts/generate_architecture_dashboard.py", target_dir),
        "summary": {
            "service_count": len(services_meta),
            "package_count": len(packages_meta),
            "capability_count": len(capabilities),
            "verified_improvement_count": sum(1 for i in improvements if i["kind"] == "verified_issue"),
            "adr_planned_count": sum(1 for i in improvements if i["kind"] == "adr_planned"),
            "route_count": len(routes),
            "mcp_tool_count": len(mcp_tools),
        },
    }
    validate_cross_references(payload)
    return payload


def run_redaction_check(rendered_html: str) -> list[str]:
    hits: list[str] = []
    for name, pattern in REDACTION_PATTERNS:
        if pattern.search(rendered_html):
            hits.append(name)
    return hits


def build_dashboard(
    output_path: Path,
    *,
    snapshot_doc: Path | None = None,
) -> dict[str, Any]:
    if not TEMPLATE_PATH.exists():
        raise FileNotFoundError(f"Template not found: {TEMPLATE_PATH}")
    data = collect_project_data(output_dir=output_path.parent, snapshot_doc=snapshot_doc)
    json_blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    if "__ARCH_DATA_JSON__" not in template:
        raise RuntimeError("Template placeholder __ARCH_DATA_JSON__ missing")
    rendered = template.replace("__ARCH_DATA_JSON__", json_blob)
    hits = run_redaction_check(rendered)
    if hits:
        raise RuntimeError(f"Redaction check failed on generated dashboard: {hits}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered, encoding="utf-8", newline="\n")
    return {
        "output": str(output_path),
        "bytes": len(rendered.encode("utf-8")),
        "redaction_passed": True,
        "summary": data["summary"],
        "production_available": data["production"]["available"],
        "production_parse_status": data["production"]["parse_status"],
        "production_total": data["production"]["total_listings"],
        "release": data["production"]["release"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate BeikeMicroservice interactive architecture dashboard.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Target HTML output path")
    parser.add_argument(
        "--snapshot-doc",
        type=Path,
        default=None,
        help="Optional historical production acceptance markdown path (for testing/override)",
    )
    args = parser.parse_args()
    result = build_dashboard(args.output, snapshot_doc=args.snapshot_doc)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
