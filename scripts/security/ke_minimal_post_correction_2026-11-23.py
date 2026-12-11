"""2026-11-23 POST 修正轮（视点 A：beike-server，stdlib only，全只读）。

背景：minimal-round-2026-11-23.json 的 request_ledger 显示 G1 与 G5 两个 POST
端点被 urllib 以显式 GET 带 body 发出，命中豌豆网关 3006B HTML 错误页。
本修正轮对这 3 个契约上的 POST 端点各补发 1 次正确 POST；search_for_type1
契约为 GET，其 500 为真实服务端错误面，不在本修正轮内。

约束同主轮：单账号、每端点恰好 1 次、无重试、只留状态码/业务码/字段名/长度/
sha256/布尔标记，不保留任何响应体原值或个人数据。
"""
from __future__ import annotations

import base64
import hashlib
import json
import urllib.error
import urllib.request

STORE = "/var/lib/crm-connector/credential_store.bin"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
LEDGER: list[dict[str, str]] = []


def log(item_id: str, method: str, url: str) -> None:
    from urllib.parse import urlsplit
    sp = urlsplit(url)
    LEDGER.append({"item": item_id, "method": method,
                   "target": f"{sp.scheme}://{sp.netloc}{sp.path}"})


def post_once(item_id: str, url: str, headers: dict[str, str], payload: dict):
    log(item_id, "POST", url)
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            return r.status, r.read(65536)
    except urllib.error.HTTPError as e:
        return e.code, e.read(65536)
    except Exception as exc:  # noqa: BLE001
        return None, type(exc).__name__.encode()


def jload(body: bytes) -> dict:
    try:
        jj = json.loads(body.decode("utf-8"))
        return jj if isinstance(jj, dict) else {"_non_dict": type(jj).__name__}
    except Exception:  # noqa: BLE001
        return {"_non_json_len": len(body)}


def shape(obj):  # noqa: ANN001
    if isinstance(obj, dict):
        return {k: shape(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return {"list_len": len(obj),
                "item_shape": shape(obj[0]) if obj else None}
    return type(obj).__name__


d = json.load(open(STORE))
material = json.loads(base64.b64decode(d["credential_material_b64"]))
principal = str(d["employee_principal"])
puzu = material["puzu_lease_token"]
base_h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
          "X-Wandou-Client-Id": "wandou-pc", "Origin": "https://wandou.ke.com",
          "Referer": "https://wandou.ke.com/chat",
          "Authorization": "Bearer " + puzu,
          "Content-Type": "application/json"}

out: dict[str, object] = {
    "meta": {
        "date": "2026-11-23",
        "viewpoint": "beike-server (viewpoint A)",
        "mode": "post_correction_single_account_read_only",
        "supersedes": "minimal-round-2026-11-23.json G1 and G5 POST-as-GET attempts",
        "redaction": ("status/business-code/field-names/lengths/sha256/booleans only; "
                      "no token, cookie value, phone, id number, name, address, "
                      "listing text or raw body retained"),
        "retry_policy": "none; exactly one POST per endpoint",
        "principal_len": len(principal),
    },
}

TARGETS = [
    ("C1_own_customers_search",
     "https://wandou.ke.com/api/v2/notes/customers/search",
     {"pageNo": 1, "pageSize": 1}),
    ("C2_batch_for_type2",
     "https://wandou.ke.com/api/v2/house/resource/batch_for_type2",
     {"delCodeList": [], "delStatusList": [1]}),
    ("C3_notes_houses_history",
     "https://wandou.ke.com/api/v2/notes/houses/history",
     {"noteId": None}),
]
blocks: dict[str, object] = {}
for item, url, payload in TARGETS:
    st, body = post_once(item, url, base_h, payload)
    jj = jload(body)
    data = jj.get("data") if isinstance(jj, dict) else None
    text = body.decode("utf-8", "replace")
    rows = None
    row_keys = None
    if isinstance(data, dict):
        for k in ("customers", "list"):
            if isinstance(data.get(k), list):
                rows = data[k]
                row_keys = sorted(rows[0].keys()) if rows else []
                break
    blocks[item] = {
        "http": st,
        "business_code": jj.get("code") if isinstance(jj, dict) else None,
        "errno": jj.get("errno") if isinstance(jj, dict) else None,
        "success": jj.get("success") if isinstance(jj, dict) else None,
        "envelope_keys": sorted(jj.keys()) if isinstance(jj, dict) else None,
        "data_keys": sorted(data.keys()) if isinstance(data, dict) else None,
        "data_shape": shape(data),
        "row_count": len(rows) if isinstance(rows, list) else None,
        "row_keys": row_keys,
        "contains_self_principal": principal in text,
        "body_len": len(body),
        "body_sha256": hashlib.sha256(body).hexdigest(),
    }
out["corrections"] = blocks
out["request_ledger"] = LEDGER
out["request_total"] = len(LEDGER)
print(json.dumps(out, ensure_ascii=False, indent=1))
