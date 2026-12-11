# -*- coding: utf-8 -*-
"""拉取 Moma 网关能力目录（专家/应用可调用的底层 API）与连接器接口。

只保留功能元数据：名称、提供方、方法、路径、说明、schema 字段名、状态。
丢弃 token、authConfig、示例请求/响应、创建者 UCID、审批人等。
"""
from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, "/tmp")
sys.path.insert(0, "/opt/crm-connector/current")
import moma_readonly_probe as base  # noqa: E402

OUT = Path("/tmp/moma_gateway_abilities.json")


def clean_url(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        u = urllib.parse.urlsplit(value)
        if u.scheme and u.netloc:
            return f"{u.scheme}://{u.netloc}{u.path}"
        return u.path or None
    except Exception:
        return None


def schema_fields(value, depth=0):
    """从 JSON Schema 字符串/对象中提取字段名，不保留示例值。"""
    if value is None or depth > 3:
        return []
    obj = value
    if isinstance(value, str):
        try:
            obj = json.loads(value)
        except Exception:
            return []
    fields = []

    def walk(node, prefix, d):
        if d > 3 or not isinstance(node, dict):
            return
        props = node.get("properties")
        if isinstance(props, dict):
            for k, v in list(props.items())[:60]:
                name = f"{prefix}.{k}" if prefix else str(k)
                fields.append(name)
                if isinstance(v, dict):
                    walk(v, name, d + 1)
        items = node.get("items")
        if isinstance(items, dict):
            walk(items, prefix + "[]" if prefix else "[]", d + 1)

    walk(obj, "", 0)
    return sorted(set(fields))[:80]


def ability_row(item):
    if not isinstance(item, dict):
        return None
    return {
        "abilityCode": item.get("abilityCode"),
        "abilityName": item.get("abilityName"),
        "description": (item.get("description") or "")[:500] or None,
        "group": item.get("group"),
        "providerCode": item.get("providerCode"),
        "providerName": item.get("providerName"),
        "method": item.get("method"),
        "path": item.get("path"),
        "apiUrl": clean_url(item.get("apiUrl")),
        "authType": item.get("authType"),
        "securityLevel": item.get("securityLevel"),
        "state": item.get("state"),
        "submitStatus": item.get("submitStatus"),
        "userStatus": item.get("userStatus"),
        "rateLimitQps": item.get("rateLimitQps"),
        "boundToChat": item.get("boundToChat"),
        "hasTestEnv": item.get("hasTestEnv"),
        "input_fields": schema_fields(item.get("input")),
        "output_fields": schema_fields(item.get("output")),
    }


SENSITIVE_KEY = (
    "token", "secret", "password", "credential", "cookie", "authorization",
    "apikey", "api_key", "access_key", "authconfig", "signature", "private",
    "example", "user_config", "config_fields", "headers", "creator", "ucid",
    "approver", "owner", "phone", "mobile", "email",
)


def sanitize(obj, depth=0):
    """递归丢弃凭证/示例/个人字段；URL 去 query。只保留功能元数据。"""
    if depth > 6:
        return None
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = str(k).lower()
            if any(s in lk for s in SENSITIVE_KEY):
                continue
            out[str(k)] = sanitize(v, depth + 1)
        return out
    if isinstance(obj, list):
        return [sanitize(v, depth + 1) for v in obj[:100]]
    if isinstance(obj, str):
        if obj.startswith("http://") or obj.startswith("https://"):
            return clean_url(obj)
        return obj[:500]
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return None


def get_json(opener, url, jar):
    status, headers, body = base.call(opener, url, jar)
    try:
        return status, json.loads(body.decode("utf-8", "replace"))
    except Exception:
        return status, None


def main():
    cred = base.WindowsDpapiCredentialStore(base.STORE).load_active()
    refresh = json.loads((cred.refresh_material or b"{}").decode("utf-8", "replace"))
    jar = base.CookieJar()
    ok, detail = base.login(jar, refresh)
    if not ok:
        print(json.dumps({"login_ok": False, "login": detail}))
        return
    opener = base.build_opener(jar)

    result = {"login_ok": True, "abilities": [], "categories": None,
              "providers": None, "moma_api_interfaces": None,
              "expert_connectors": []}

    # 1) 能力目录分页
    page = 1
    total = None
    while page <= 8:
        url = f"{base.BACKEND}/api/gateway/ability/browse?page={page}&pageSize=100"
        status, j = get_json(opener, url, jar)
        if not j:
            print(f"abilities page {page}: http={status} non-json")
            break
        data = j.get("data") or {}
        items = data.get("items") or []
        total = data.get("total", total)
        rows = [r for r in (ability_row(x) for x in items) if r]
        result["abilities"].extend(rows)
        print(f"abilities page {page}: http={status} got={len(rows)} total={total}")
        if not items or len(result["abilities"]) >= (total or 0):
            break
        page += 1

    # 2) 分类树 / 提供方
    for key, path in (
        ("categories", "/api/gateway/ability/category/tree"),
        ("providers", "/api/gateway/ability/provider-list"),
    ):
        status, j = get_json(opener, base.BACKEND + path, jar)
        data = (j or {}).get("data")
        result[key] = {"http": status, "data": sanitize(data)}
        print(f"{key}: http={status} type={type(data).__name__}")

    # 3) MOMA 接口连接器目录
    status, j = get_json(opener, base.BACKEND + "/api/connector/moma-api/interfaces", jar)
    result["moma_api_interfaces"] = {"http": status, "data": sanitize((j or {}).get("data", j))}
    print(f"moma-api interfaces: http={status}")

    # 4) 前 3 个热门专家的连接器/API 服务绑定（只保留名称与路径）
    status, j = get_json(
        opener,
        base.BACKEND + "/api/experts/accessible?page=1&page_size=3&sort_by=hot", jar)
    experts = ((j or {}).get("data") or {}).get("experts") or []
    for exp in experts[:3]:
        eid = exp.get("id")
        entry = {"expert_name": exp.get("name"), "connectors": None, "api_services": None}
        if eid:
            st, jj = get_json(opener, base.BACKEND + f"/api/experts/{eid}/connectors", jar)
            data = (jj or {}).get("data")
            entry["connectors"] = {"http": st, "data": sanitize(data)}
            st2, jj2 = get_json(opener, base.BACKEND + f"/api/experts/{eid}/api-services", jar)
            entry["api_services"] = {"http": st2, "data": sanitize((jj2 or {}).get("data"))}
        result["expert_connectors"].append(entry)
        print(f"expert connectors: {exp.get('name')} done")

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"saved {OUT} bytes={OUT.stat().st_size}")


if __name__ == "__main__":
    main()
