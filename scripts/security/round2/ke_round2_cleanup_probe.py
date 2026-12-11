"""二期 write 轮残留处置探针（beike-server 视点 A，2026-11-23）。

背景：
    write 轮 4 类上传里 .html / .svg / 路径穿越名 .txt 被 create-image 以
    400 INVALID_PARAM「仅支持图片文件创建图片笔记」拒绝绑定，客户端 bundle
    全量契约中不存在 note-files 删除/回收站/列表端点，3 个对象成为孤儿
    （ods.lianjia.com 对象存储），且首轮 fileId 按脱敏设计仅留内存、进程退出即丢。

本脚本（红线不变：合成 canary、值只留内存、证据只存状态码/业务码/结构/头属性）：
    A. 只读清点：v3/notes/list、v2/notes/statistics，证明账号笔记面无 canary 残留；
    B. 零 ID 路由探测：不产生新对象，先判断删除类路由是否存在（404/405/400/401 语义）；
    C. 仅当 B 出现存活路由时，上传 1 个受控 canary 验证删除闭环；否则零新增对象；
    D. 输出 round2-cleanup-probe-2026-11-23[ -rerunN].json。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
from http.cookiejar import Cookie, CookieJar

from ke_round2_lib import (
    EVIDENCE_DIR, WANDOU, ProbeClient, env_flag, memory_handles,
)

VIEWPOINT = "beike-server (viewpoint A; write-round orphan cleanup probe)"
CANARY = "__round2_cleanup_canary_20261123__"
STORE_PATH = "/var/lib/crm-connector/credential_store.bin"


def seed(jar: CookieJar, name: str, value: str, domain: str) -> None:
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def evidence_path() -> "os.PathLike[str]":
    base = "round2-cleanup-probe-2026-11-23"
    candidate = EVIDENCE_DIR / f"{base}.json"
    serial = 2
    while candidate.exists():
        candidate = EVIDENCE_DIR / f"{base}-rerun{serial}.json"
        serial += 1
    return candidate


def main() -> int:
    import base64
    d = json.load(open(os.getenv("CREDENTIAL_STORE", STORE_PATH)))
    material = json.loads(base64.b64decode(d["credential_material_b64"]))
    puzu = material["puzu_lease_token"]

    link_jar = CookieJar()
    for name, value in material.items():
        seed(link_jar, name, value, ".link.lianjia.com")

    h = {"User-Agent": "Mozilla/5.0", "Accept": "application/json, text/plain, */*",
         "X-Wandou-Client-Id": "wandou-pc", "Origin": "https://wandou.ke.com",
         "Referer": "https://wandou.ke.com/chat",
         "Authorization": "Bearer " + puzu}
    hpost = {**h, "Content-Type": "application/json"}
    cli = ProbeClient(VIEWPOINT)
    findings: dict[str, object] = {"principal_len": len(str(d["employee_principal"]))}

    # ---------- A. 只读清点 ----------
    cli.post("CL-list-notes-default", f"{WANDOU}/api/v3/notes/list", b"{}", headers=hpost)
    cli.post("CL-list-notes-paged", f"{WANDOU}/api/v3/notes/list",
             json.dumps({"pageNo": 1, "pageSize": 10}).encode(), headers=hpost)
    cli.get("CL-notes-statistics", f"{WANDOU}/api/v2/notes/statistics", headers=h)

    # ---------- B. 零 ID 删除路由探测（不产生对象） ----------
    route_probes = [
        ("CL-route-delete-id", "DELETE", f"{WANDOU}/api/v2/note-files/0", None),
        ("CL-route-post-delete", "POST", f"{WANDOU}/api/v2/note-files/delete",
         json.dumps({"fileId": 0}).encode()),
        ("CL-route-delete-upload-query", "DELETE",
         f"{WANDOU}/api/v2/note-files/upload?fileId=0", None),
        ("CL-route-options-upload", "OPTIONS", f"{WANDOU}/api/v2/note-files/upload", None),
        ("CL-route-post-remove", "POST", f"{WANDOU}/api/v2/note-files/remove",
         json.dumps({"fileId": 0}).encode()),
    ]
    route_alive: list[str] = []
    for item, method, url, body in route_probes:
        rec = cli.request(item, method, url, headers=hpost if body else h, body=body)
        # 404/405 = 路由不存在或方法不允许；400/401/403/200 说明路由被业务接管
        if rec.get("http") in (400, 401, 403, 200, 204):
            route_alive.append(item)
    findings["delete_route_alive_items"] = route_alive

    # ---------- C. 受控上传 + 删除验证（仅在发现存活路由时） ----------
    cleanup_outcome = "not_attempted_no_live_route"
    if route_alive and env_flag("ROUND2_CLEANUP_UPLOAD", "1"):
        boundary = "----round2cl"
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                f"filename=\"{CANARY}.txt\"\r\nContent-Type: text/plain\r\n\r\n"
                ).encode() + b"round2 cleanup fixture" + f"\r\n--{boundary}--\r\n".encode()
        handles: dict[str, list[str]] = {}
        up = cli.post("CL-upload-canary", f"{WANDOU}/api/v2/note-files/upload", body,
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                               "X-Wandou-Client-Id": "wandou-pc",
                               "Authorization": "Bearer " + puzu},
                      handles=handles)
        file_ids = list(handles.get("file_ids") or [])
        findings["canary_upload_http"] = up.get("http")
        if file_ids:
            fid = file_ids[0]  # 内存 only，绝不落盘
            for item, method, url, payload in (
                ("CL-canary-delete-id", "DELETE", f"{WANDOU}/api/v2/note-files/{fid}", None),
                ("CL-canary-post-delete", "POST", f"{WANDOU}/api/v2/note-files/delete",
                 json.dumps({"fileId": int(fid) if fid.isdigit() else fid}).encode()),
            ):
                rec = cli.request(item, method, url, headers=hpost if payload else h, body=payload)
                if rec.get("http") in (200, 204):
                    cleanup_outcome = f"deleted_via_{item}"
                    break
            else:
                cleanup_outcome = "delete_routes_rejected_canary"
        else:
            cleanup_outcome = "upload_returned_no_file_id"
    findings["canary_cleanup_outcome"] = cleanup_outcome

    # ---------- D. 落盘 ----------
    out = evidence_path()
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    doc = {
        "meta": {
            "evidence_file": out.name,
            "module": "write-round-orphan-cleanup-probe",
            "viewpoint": VIEWPOINT,
            "redaction": ("status/business-code/field-names/lengths/sha256/header-attributes "
                          "only; fileIds/urls kept in memory only"),
            "request_total": len(cli.ledger),
            "new_objects_created": bool(route_alive and env_flag("ROUND2_CLEANUP_UPLOAD", "1")),
        },
        "request_ledger": cli.ledger,
        "findings": findings,
    }
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"evidence": str(out), "requests": len(cli.ledger),
                      "route_alive": route_alive, "cleanup": cleanup_outcome},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
