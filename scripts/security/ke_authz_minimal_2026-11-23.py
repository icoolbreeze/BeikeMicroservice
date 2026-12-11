"""2026-11-23 当前授权账号的 Moma/豌豆最小只读鉴权矩阵。

在 beike-server 上运行。凭证仅从项目现有 credential_store 读入内存；
输出不包含凭证值、个人字段值、会话 ID、聊天内容或房源原文。
无重试、无翻页、无对象编号枚举；模型流入口仅对 RFC  nil UUID 发送空 JSON，
并主动丢弃响应体，不创建会话、不读取模型流。
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import Cookie, CookieJar
from typing import Any

STORE = "/var/lib/crm-connector/credential_store.bin"
BACKEND = "https://prd-assistant-backend.ke.com"
WANDOU = "https://wandou.ke.com"
LOGIN = "https://login.ke.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
NIL_UUID = "00000000-0000-0000-0000-000000000000"
EVIL_ORIGIN = "https://evil.example"
ALLOWED_REDIRECT_HOSTS = {"login.ke.com", "prd-assistant-backend.ke.com", "moma.ke.com"}
OUT: dict[str, Any] = {
    "meta": {
        "date": "2026-11-23",
        "mode": "single-authorized-account-minimal-read-only",
        "redaction": "status/business-codes/field-names/types/counts/hashes/booleans only",
        "retry_policy": "none",
        "model_generation": "not_requested",
        "cross_account_bola": "not_tested_requires_second_authorized_account",
    }
}
LEDGER: list[dict[str, str]] = []


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def seed(jar: CookieJar, name: str, value: str, domain: str = ".ke.com") -> None:
    jar.set_cookie(Cookie(0, name, value, None, False, domain, True,
                          domain.startswith("."), "/", True, True, None,
                          False, None, None, {}, False))


def cookie_attrs(raw: str) -> dict[str, Any]:
    parts = raw.split(";")
    result: dict[str, Any] = {"name": parts[0].split("=", 1)[0].strip(), "attrs": {}}
    for part in parts[1:]:
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            key, value = part.split("=", 1)
            key = key.strip().lower()
            if key in {"domain", "path", "samesite", "max-age"}:
                result["attrs"][key] = value.strip()[:48]
        elif part.lower() in {"secure", "httponly"}:
            result["attrs"][part.lower()] = True
    return result


def call(item: str, url: str, *, headers: dict[str, str] | None = None,
         data: bytes | None = None, jar: CookieJar | None = None,
         method: str = "GET", read_body: bool = True,
         max_body: int = 131072) -> tuple[int | None, dict[str, str], bytes, list[dict[str, Any]]]:
    parsed = urllib.parse.urlsplit(url)
    safe_path = re.sub(
        r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?=/|$)",
        "/{uuid}", parsed.path)
    LEDGER.append({"item": item, "method": method,
                   "target": f"{parsed.scheme}://{parsed.netloc}{safe_path}"})
    handlers: list[Any] = [NoRedirect()]
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    request = urllib.request.Request(url, method=method, data=data,
                                     headers=headers or {"User-Agent": UA})
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=15) as response:
            body = response.read(max_body) if read_body else b""
            attrs = [cookie_attrs(v) for v in (response.headers.get_all("Set-Cookie") or [])]
            return response.status, dict(response.headers), body, attrs
    except urllib.error.HTTPError as exc:
        body = exc.read(max_body) if read_body else b""
        attrs = [cookie_attrs(v) for v in ((exc.headers or {}).get_all("Set-Cookie") or [])]
        return exc.code, dict(exc.headers or {}), body, attrs
    except Exception as exc:  # noqa: BLE001
        return None, {"transport_error": type(exc).__name__}, b"", []


def decode(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None


def shape(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "depth_limit"
    if isinstance(value, dict):
        return {str(k): shape(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return {"list_len": len(value),
                "item_shape": shape(value[0], depth + 1) if value else None}
    return type(value).__name__


def summary(status: int | None, headers: dict[str, str], body: bytes,
            principal: str, *, include_shape: bool = True) -> dict[str, Any]:
    parsed = decode(body)
    result: dict[str, Any] = {
        "http": status,
        "content_type": headers.get("Content-Type"),
        "body_len": len(body),
        "body_sha256": hashlib.sha256(body).hexdigest(),
        "contains_self_principal": bool(principal) and principal.encode() in body,
    }
    if isinstance(parsed, dict):
        result.update({
            "code": parsed.get("code"),
            "errno": parsed.get("errno"),
            "success": parsed.get("success"),
            "top_keys": sorted(parsed.keys()),
        })
        if include_shape:
            result["data_shape"] = shape(parsed.get("data"))
    else:
        result["json"] = False
    return result


def moma_login(refresh: dict[str, str]) -> tuple[CookieJar, dict[str, Any]]:
    jar = CookieJar()
    for name in ("TGC", "TGC_Secure", "security_ticket", "login_ucid",
                 "lianjia_ssid", "lianjia_uuid"):
        if refresh.get(name):
            seed(jar, name, refresh[name])
    service = BACKEND + "/login"
    start = LOGIN + "/login?service=" + urllib.parse.quote(service, safe="")
    current = start
    hops: list[dict[str, Any]] = []
    cookies: dict[str, dict[str, Any]] = {}
    for index in range(6):
        status, headers, _body, attrs = call(f"moma-login-{index + 1}", current, jar=jar)
        host = urllib.parse.urlsplit(current).netloc
        if host not in ALLOWED_REDIRECT_HOSTS:
            return jar, {"ok": False, "reason": "redirect_host_outside_allowlist", "hops": hops}
        hops.append({"host": host, "http": status})
        for attr in attrs:
            cookies.setdefault(attr["name"], {}).update(attr["attrs"])
        location = headers.get("Location", "")
        if not location:
            break
        nxt = urllib.parse.urljoin(current, location)
        if urllib.parse.urlsplit(nxt).netloc not in ALLOWED_REDIRECT_HOSTS:
            return jar, {"ok": False, "reason": "next_host_outside_allowlist", "hops": hops}
        current = nxt
    authenticated_cookie = any(c.name == "prd-assistant-token-prod" for c in jar)
    return jar, {"ok": authenticated_cookie, "hops": hops, "cookie_attributes": cookies}


def first_chat_id(value: Any) -> str | None:
    if isinstance(value, dict):
        for key in ("chat_id", "chatId"):
            if isinstance(value.get(key), (str, int)):
                return str(value[key])
        if isinstance(value.get("id"), (str, int)) and any(
                key in value for key in ("title", "messages", "created_at", "updated_at")):
            return str(value["id"])
        for child in value.values():
            found = first_chat_id(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value[:1]:
            found = first_chat_id(child)
            if found:
                return found
    return None


def cors_summary(status: int | None, headers: dict[str, str]) -> dict[str, Any]:
    return {"http": status,
            "acao": headers.get("Access-Control-Allow-Origin", ""),
            "acac": headers.get("Access-Control-Allow-Credentials", ""),
            "vary": headers.get("Vary", ""),
            "body_discarded": True}


def main() -> None:
    with open(STORE, encoding="utf-8") as handle:
        stored = json.load(handle)
    material = json.loads(base64.b64decode(stored["credential_material_b64"]))
    refresh = json.loads(base64.b64decode(stored["refresh_material_b64"]))
    principal = str(stored["employee_principal"])
    puzu = material["puzu_lease_token"]
    OUT["meta"]["credential_shape"] = {
        "principal_present": bool(principal),
        "material_names": sorted(material),
        "refresh_names": sorted(refresh),
    }

    wandou_headers = {
        "User-Agent": UA, "Accept": "application/json, text/plain, */*",
        "X-Wandou-Client-Id": "wandou-pc", "Origin": WANDOU,
        "Referer": WANDOU + "/chat", "Authorization": "Bearer " + puzu,
    }
    wandou_anon = {k: v for k, v in wandou_headers.items() if k != "Authorization"}
    status, headers, body, _ = call("wandou-me-anon", WANDOU + "/api/v1/users/me",
                                    headers=wandou_anon)
    wandou: dict[str, Any] = {"anonymous_me": summary(status, headers, body, principal, include_shape=False)}
    status, headers, body, _ = call("wandou-me-auth", WANDOU + "/api/v1/users/me",
                                    headers=wandou_headers)
    wandou["authenticated_me"] = summary(status, headers, body, principal)
    parsed = decode(body)
    identity = parsed.get("data") if isinstance(parsed, dict) else None
    wandou["principal_match"] = (isinstance(identity, dict)
                                  and str(identity.get("ucid")) == principal)

    moma_jar, login_result = moma_login(refresh)
    moma: dict[str, Any] = {"login": login_result}
    user_info: dict[str, Any] = {}
    for tag, jar in (("anonymous", CookieJar()), ("authenticated", moma_jar)):
        status, headers, body, _ = call(f"moma-user-info-{tag}", BACKEND + "/api/user/info",
                                        jar=jar, headers={"User-Agent": UA, "Accept": "application/json"})
        moma[f"user_info_{tag}"] = summary(status, headers, body, principal)
        if tag == "authenticated":
            parsed = decode(body)
            user_info = (((parsed or {}).get("data") or {}).get("user_info") or {}) if isinstance(parsed, dict) else {}
    moma["principal_match"] = str(user_info.get("ucid")) == principal

    own_chat_id: str | None = None
    for tag, jar in (("anonymous", CookieJar()), ("authenticated", moma_jar)):
        status, headers, body, _ = call(f"moma-chats-{tag}",
                                        BACKEND + "/api/chats?page=1&page_size=1", jar=jar,
                                        headers={"User-Agent": UA, "Accept": "application/json"})
        moma[f"chats_{tag}"] = summary(status, headers, body, principal)
        if tag == "authenticated":
            own_chat_id = first_chat_id(decode(body))
    moma["own_chat_available_for_readback"] = own_chat_id is not None
    if own_chat_id:
        path = "/api/chats/" + urllib.parse.quote(own_chat_id, safe="")
        status, headers, body, _ = call("moma-own-chat-readback", BACKEND + path, jar=moma_jar,
                                        headers={"User-Agent": UA, "Accept": "application/json"})
        moma["own_chat_readback"] = summary(status, headers, body, principal)

    # The nil UUID is nonexistent; no model stream or chat is created. Do not read a stream.
    stream_path = BACKEND + "/api/chats/" + NIL_UUID + "/stream"
    for tag, jar in (("anonymous", CookieJar()), ("authenticated", moma_jar)):
        status, headers, _body, _ = call(f"moma-stream-gate-{tag}", stream_path, jar=jar,
                                         method="POST", data=b"{}", read_body=False,
                                         headers={"User-Agent": UA, "Accept": "application/json",
                                                  "Content-Type": "application/json"})
        moma[f"stream_gate_{tag}"] = {"http": status,
                                        "content_type": headers.get("Content-Type"),
                                        "response_body_discarded": True,
                                        "object": "nil_uuid_nonexistent"}
    for path in ("/api/chats/api-ratelimit", "/api/user/api-keys",
                 "/api/user-approval-requests/token-quota"):
        status, headers, body, _ = call("moma-read-" + path.rsplit("/", 1)[-1], BACKEND + path,
                                        jar=moma_jar, headers={"User-Agent": UA, "Accept": "application/json"})
        moma["read_" + path.rsplit("/", 1)[-1]] = summary(status, headers, body, principal)
    OUT["moma"] = moma

    targets = [
        ("search_for_type1", "GET", WANDOU + "/api/v2/house/resource/search_for_type1?query=&page=1&size=1", None),
        ("batch_for_type2", "POST", WANDOU + "/api/v2/house/resource/batch_for_type2",
         {"delCodeList": [], "delStatusList": [1]}),
        ("notes_houses_history", "POST", WANDOU + "/api/v2/notes/houses/history", {"noteId": None}),
    ]
    wandou_new: dict[str, Any] = {}
    for name, method, url, payload in targets:
        raw = json.dumps(payload).encode() if payload is not None else None
        for tag, base_headers in (("anonymous", wandou_anon), ("authenticated", wandou_headers)):
            request_headers = dict(base_headers)
            if raw is not None:
                request_headers["Content-Type"] = "application/json"
            status, headers, body, _ = call(f"wandou-{name}-{tag}", url, method=method,
                                            headers=request_headers, data=raw)
            wandou_new.setdefault(name, {})[tag] = summary(status, headers, body, principal)
    wandou["previously_untested_read_endpoints"] = wandou_new

    cors: dict[str, Any] = {}
    status, headers, _body, _ = call("cors-wandou", WANDOU + "/api/v1/users/me",
                                     headers={**wandou_headers, "Origin": EVIL_ORIGIN}, read_body=False)
    cors["wandou_me"] = cors_summary(status, headers)
    status, headers, _body, _ = call("cors-moma", BACKEND + "/api/user/info",
                                     headers={"User-Agent": UA, "Accept": "application/json",
                                              "Origin": EVIL_ORIGIN}, jar=moma_jar, read_body=False)
    cors["moma_user_info"] = cors_summary(status, headers)
    OUT["wandou"] = wandou
    OUT["cors"] = cors
    OUT["request_total"] = len(LEDGER)
    OUT["request_ledger"] = LEDGER
    print(json.dumps(OUT, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
