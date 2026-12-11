"""ke.com 二期 CheckList 公共探针库（stdlib only）。

红线（与 CheckList 前置约束一致）：
- 证据仅记录 HTTP 状态码 / 业务码 / 字段名 / 长度 / SHA-256 / 响应头属性；
- 绝不落盘 Token、Cookie、apikey、签名值、手机号、证件、姓名、房源/客源原文；
- URL 只记录 path 与 query 参数名，query 值以长度+单次运行随机盐 HMAC 代替；
- 低熵/PII 字段（用户名、城市、手机号、邮箱等）只留类型与长度，不输出任何哈希；
- 写探针仅使用合成 canary，零匹配过滤条件，成功即清理。
"""
from __future__ import annotations

import base64
import hashlib
import hmac as _hmac
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SURFACE = ROOT / "outputs" / "moma-api-surface-2026-11-23"
COPY_BUNDLE = SURFACE / "moma-copy-index.js"
EVIDENCE_DIR = ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round2"

APP_ID = "60758c5d-5f65-47aa-8238-645d8caaffb1"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")
APP_MOMA = "https://app-moma.ke.com"
MOMA_BACKEND = "https://prd-assistant-backend.ke.com"
WANDOU = "https://wandou.ke.com"

# 响应头白名单：只记录这些安全/缓存相关属性，其余头不落盘
HEADER_ALLOWLIST = {
    "content-type", "content-length", "cache-control", "vary", "age", "x-cache",
    "x-cache-status", "access-control-allow-origin", "access-control-allow-credentials",
    "access-control-allow-methods", "access-control-allow-headers",
    "content-disposition", "x-content-type-options", "content-security-policy",
    "strict-transport-security", "x-frame-options", "referrer-policy",
    "www-authenticate", "server", "content-range", "location",
}
SENSITIVE_HEADER_NAMES = {"authorization", "cookie", "set-cookie", "apikey",
                          "x-signature", "x-envelope-key", "proxy-authorization"}
BUSINESS_CODE_KEYS = ("code", "errno", "success", "status", "errcode")

# Location 跳转头的 query/fragment 中，这些参数名携带一次性票据或令牌，
# 必须在落盘前替换为形状占位（保留参数名与 URL 结构，值只留长度+盐化 HMAC 前 16 位）
LOCATION_SENSITIVE_PARAMS = frozenset(
    {"ticket", "code", "access_token", "refresh_token", "token"})
_LOCATION_PARAM_RE = re.compile(
    r"(?i)(?<=[?#&])(ticket|code|access_token|refresh_token|token)=([^&#]*)")

# ---------------------------------------------------------------- 盐化指纹
# 单次运行随机盐：仅存在于进程内存，不落盘、不跨运行复用。所有值指纹统一改为
# 盐化 HMAC-SHA256 前 16 位（hmac16），杜绝无盐 SHA-256 截断被离线字典还原。
_RUN_SALT = secrets.token_bytes(16)

# 低熵/小值域/PII 字段名（小写匹配）：字典空间极小，任何哈希都等同未脱敏，
# 形状取证时只保留类型与长度，不输出任何指纹。
LOW_ENTROPY_SHAPE_KEYS = frozenset({
    "username", "full_name", "name", "user_name", "display_name", "account",
    "platform", "prompt_type", "prompt_template_name", "source", "city",
    "title", "property_title", "email", "user_email", "phone", "mobile",
    "ucid", "org_name", "org",
})
# 高熵随机标识/二次哈希字段：保留盐化 HMAC 指纹用于同运行内关联比对
_HIGH_ENTROPY_SHAPE_KEYS = frozenset({"id", "user_id", "password_hash"})


def run_hmac16(value: str | bytes) -> str:
    """单次运行随机盐 HMAC-SHA256 前 16 位；盐不跨运行、不落盘。"""
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return _hmac.new(_RUN_SALT, raw, hashlib.sha256).hexdigest()[:16]


def scalar_shape(value: object, key: str | None = None) -> object:
    """标量形状脱敏：低熵字段只留类型/长度；其余字符串留类型/长度+盐化 hmac16。"""
    if isinstance(value, str):
        lk = (key or "").lower()
        if lk in LOW_ENTROPY_SHAPE_KEYS:
            return {"t": "str", "len": len(value)}
        return {"t": "str", "len": len(value), "hmac16": run_hmac16(value)}
    if isinstance(value, bool):
        return {"t": "bool"}
    if isinstance(value, int):
        return {"t": "int", "digits": len(str(abs(value)))}
    if value is None:
        return {"t": "null"}
    return {"t": type(value).__name__}


def structure_only(obj: object, depth: int = 0, key: str | None = None) -> object:
    """递归结构：dict 保留键名+值结构；list 保留长度与首元素结构；标量只留形状。"""
    if depth >= 5:
        return {"t": type(obj).__name__, "truncated": True}
    if isinstance(obj, dict):
        return {k: structure_only(v, depth + 1, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return {"list_len": len(obj),
                "first_item": structure_only(obj[0], depth + 1, key) if obj else None}
    return scalar_shape(obj, key)


def _redacted_param_placeholder(name: str, raw_value: str) -> str:
    tag = re.sub(r"[^A-Za-z0-9]+", "_", name.upper()).strip("_") or "PARAM"
    return f"<REDACTED_{tag}_LEN_{len(raw_value)}_HMAC16_{run_hmac16(raw_value)}>"


def redact_location(value: str) -> str:
    """脱敏 Location 头 query/fragment 中的 ticket/code/*token 参数值。

    仅替换敏感参数的值，URL 其余字节（含其他参数与原始编码）保持不变；
    哈希取 URL 中实际出现的原始子串，不做百分号解码，避免编码歧义。
    """
    if "=" not in value:
        return value

    def _repl(m: re.Match[str]) -> str:
        name, raw_value = m.group(1), m.group(2)
        if name.lower() not in LOCATION_SENSITIVE_PARAMS or raw_value == "":
            return m.group(0)
        return f"{name}={_redacted_param_placeholder(name, raw_value)}"

    return _LOCATION_PARAM_RE.sub(_repl, value)


# ---------------------------------------------------------------- 配置提取
def load_bundle_text() -> str:
    return COPY_BUNDLE.read_text(encoding="utf-8", errors="replace")


def extract_hmac_secret(bundle_text: str | None = None) -> str:
    """从发布 bundle 运行时提取 HMAC 秘密（公开 JWT 头部常量），不硬编码进脚本。"""
    text = bundle_text or load_bundle_text()
    m = re.search(r'const bt="(eyJ[A-Za-z0-9_.-]+)"', text)
    if not m:
        raise RuntimeError("HMAC public constant not found in shipped bundle")
    return m.group(1)


def extract_anon_apikey(bundle_text: str | None = None) -> str:
    """从发布 bundle 运行时提取 Supabase anon JWT（role=anon，非 service_role）。"""
    text = bundle_text or load_bundle_text()
    m = re.search(r'Ha="(eyJ[A-Za-z0-9_.-]+)"', text)
    if not m:
        raise RuntimeError("anon apikey not found in shipped bundle")
    return m.group(1)


def anon_jwt_claims(apikey: str) -> dict[str, object]:
    payload = apikey.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    claims = json.loads(base64.urlsafe_b64decode(payload))
    return {k: claims.get(k) for k in ("iss", "role", "exp")}


# ---------------------------------------------------------------- 签名
def hmac_sign(method: str, pathname: str, timestamp: int, nonce: str, secret: str) -> str:
    msg = f"{method.upper()}{pathname}{timestamp}{nonce}".encode("utf-8")
    return _hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def signed_headers(method: str, url: str, secret: str, *,
                   timestamp: int | None = None, nonce: str | None = None,
                   include_app_id: bool = True) -> dict[str, str]:
    ts = timestamp if timestamp is not None else int(time.time())
    nc = nonce or secrets.token_hex(8)
    pathname = urllib.parse.urlsplit(url).path
    sig = hmac_sign(method, pathname, ts, nc, secret)
    h = {"X-Signature": sig, "X-Timestamp": str(ts), "X-Nonce": nc}
    if include_app_id:
        h["X-App-Id"] = APP_ID
    return h


# ---------------------------------------------------------------- 合成信封
def synth_envelope_rows() -> list[str]:
    """构造符合客户端 Qn 正则 ^\\x[0-9a-fA-F]+$ 的随机合成密文（12B nonce + 32B 随机）。"""
    nonce = secrets.token_bytes(12)
    ciphertext = secrets.token_bytes(32)
    return ["\\x" + (nonce + ciphertext).hex()]


def envelope_key(app_id: str = APP_ID) -> str:
    raw = app_id.encode("utf-8")
    return base64.b64encode(raw).decode("ascii")  # == bundle 中 Gn(r)=btoa(utf8(appid))


# ---------------------------------------------------------------- 脱敏 HTTP
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: ANN002, ANN003
        return None


def redact_url(url: str, *, hide_path: bool = False) -> dict[str, object]:
    p = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
    path: object = p.path
    if hide_path:
        path = {
            "len": len(p.path),
            "hmac16": run_hmac16(p.path),
        }
    return {
        "scheme": p.scheme, "host": p.netloc, "path": path,
        "query_param_names": sorted({k for k, _ in qs}),
        "query_value_shapes": [
            {"name": k, "len": len(v), "hmac16": run_hmac16(v)}
            for k, v in qs
        ],
    }


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in headers.items():
        lk = k.lower()
        if lk in SENSITIVE_HEADER_NAMES:
            continue
        if lk in HEADER_ALLOWLIST:
            # Location 可能在 query/fragment 携带 ST、OAuth code、隐式流 token，
            # 先做参数级脱敏再截断，从源头避免票据随跳转头落盘
            out[lk] = redact_location(v)[:200] if lk == "location" else v[:200]
    return out


def shape(obj: object, depth: int = 0, max_depth: int = 4) -> object:
    """只保留结构：键名、类型、列表长度，剔除标量原值。"""
    if depth >= max_depth:
        return type(obj).__name__
    if isinstance(obj, dict):
        return {k: shape(v, depth + 1, max_depth) for k, v in list(obj.items())[:40]}
    if isinstance(obj, list):
        return {"list_len": len(obj),
                "item_shape": shape(obj[0], depth + 1, max_depth) if obj else None}
    return type(obj).__name__


_NOTE_ID_KEYS = {"noteid", "note_id"}
_FILE_ID_KEYS = {"fileid", "file_id"}
_URL_KEYS = {"url", "downloadurl", "fileurl", "metadataurl", "accessurl"}


def memory_handles(body: bytes) -> dict[str, list[str]]:
    """从响应里取出清理/回读所需的 id 与 URL。只留在调用方内存，禁止写入台账。"""
    note_ids: list[str] = []
    file_ids: list[str] = []
    generic_ids: list[str] = []
    urls: list[str] = []

    def add(bucket: list[str], value: object) -> None:
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return
        text = str(value).strip()
        if text and text not in bucket:
            bucket.append(text)

    def walk(node: object, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                lk = str(key).lower()
                if lk in _NOTE_ID_KEYS:
                    add(note_ids, value)
                elif lk in _FILE_ID_KEYS:
                    add(file_ids, value)
                elif lk == "id":
                    add(generic_ids, value)
                elif lk in _URL_KEYS and isinstance(value, str) and value.startswith("https://"):
                    if value not in urls:
                        urls.append(value)
                else:
                    walk(value, depth + 1)
        elif isinstance(node, list):
            for item in node[:8]:
                walk(item, depth + 1)

    try:
        walk(json.loads(body.decode("utf-8")))
    except Exception:  # noqa: BLE001
        pass
    return {"note_ids": note_ids, "file_ids": file_ids,
            "generic_ids": generic_ids, "urls": urls}


def body_facts(body: bytes) -> dict[str, object]:
    facts: dict[str, object] = {
        "body_len": len(body),
        "body_sha256": hashlib.sha256(body).hexdigest(),
    }
    try:
        jj = json.loads(body.decode("utf-8"))
        facts["json"] = True
        if isinstance(jj, dict):
            facts["top_keys"] = sorted(jj.keys())[:30]
            for k in BUSINESS_CODE_KEYS:
                if k in jj and isinstance(jj[k], (str, int, bool)):
                    facts[f"biz_{k}"] = jj[k]
            # 仅保留错误语义的短文本，不保留业务数据
            for k in ("message", "errmsg", "detail", "hint", "error", "msg",
                      "fe_message", "show_type", "request_id"):
                if k in jj and isinstance(jj[k], str):
                    facts[f"text_{k}"] = jj[k][:160]
                elif k in jj and isinstance(jj[k], dict):
                    sub = jj[k]
                    facts[f"text_{k}_keys"] = sorted(sub.keys())[:10]
                    if isinstance(sub.get("message"), str):
                        facts[f"text_{k}_message"] = sub["message"][:160]
            facts["data_shape"] = shape(jj.get("data")) if "data" in jj else None
        else:
            facts["json_root_type"] = type(jj).__name__
    except Exception:  # noqa: BLE001
        facts["json"] = False
        facts["head_ascii"] = body[:120].decode("utf-8", "replace").encode("ascii", "replace").decode()
    return facts


class ProbeClient:
    """带台账的脱敏探针客户端；每次请求自动记账。"""

    def __init__(self, viewpoint: str, *, follow_redirects: bool = False, timeout: int = 20):
        self.viewpoint = viewpoint
        self.timeout = timeout
        self.ledger: list[dict[str, object]] = []
        handlers: list[object] = []
        if not follow_redirects:
            handlers.append(NoRedirect())
        self.opener = urllib.request.build_opener(*handlers)

    def request(self, item: str, method: str, url: str, *,
                headers: dict[str, str] | None = None, body: bytes | None = None,
                max_body: int = 65536, note: str = "",
                jar: object | None = None,
                handles: dict[str, list[str]] | None = None,
                hide_path: bool = False) -> dict[str, object]:
        sent_headers = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
        sent_headers.update(headers or {})
        req = urllib.request.Request(url, method=method, data=body, headers=sent_headers)
        if jar is not None:
            opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPCookieProcessor(jar))
        else:
            opener = self.opener
        started = time.time()
        try:
            with opener.open(req, timeout=self.timeout) as r:
                raw = r.read(max_body)
                status, resp_headers = r.status, dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read(max_body)
            status, resp_headers = e.code, dict(e.headers or {})
        except Exception as exc:  # noqa: BLE001
            elapsed = round(time.time() - started, 3)
            record = {
                "item": item, "method": method, "url": redact_url(url, hide_path=hide_path),
                "http": None, "transport_error": type(exc).__name__,
                "error_detail": (type(exc).__name__ if hide_path else str(exc)[:160]),
                "elapsed_s": elapsed, "note": note,
                "request_header_names": sorted(k for k in sent_headers),
            }
            self.ledger.append(record)
            return record
        if handles is not None:
            found = memory_handles(raw)
            for key, values in found.items():
                bucket = handles.setdefault(key, [])
                for value in values:
                    if value not in bucket:
                        bucket.append(value)
        elapsed = round(time.time() - started, 3)
        record = {
            "item": item, "method": method, "url": redact_url(url, hide_path=hide_path),
            "http": status, "elapsed_s": elapsed, "note": note,
            "request_header_names": sorted(k for k in sent_headers),
            "response_headers": redact_headers(resp_headers),
            **body_facts(raw),
        }
        self.ledger.append(record)
        return record

    def get(self, item: str, url: str, **kw) -> dict[str, object]:
        return self.request(item, "GET", url, **kw)

    def post(self, item: str, url: str, body: bytes, **kw) -> dict[str, object]:
        kw.setdefault("headers", {})
        kw["headers"].setdefault("Content-Type", "application/json")
        return self.request(item, "POST", url, body=body, **kw)

    def save(self, name: str, module: str, extra: dict[str, object] | None = None) -> Path:
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        out = {
            "meta": {
                "evidence_file": name,
                "module": module,
                "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "viewpoint": self.viewpoint,
                "redaction": ("status/business-code/field-names/lengths/sha256/header-attributes "
                              "only; per-run random-salt HMAC for string fingerprints, no hash "
                              "for low-entropy/PII fields; no token, cookie, apikey, signature, "
                              "PII or business raw value"),
                "request_total": len(self.ledger),
                "retry_policy": "single attempt per item unless explicitly stated",
            },
            "request_ledger": self.ledger,
        }
        if extra:
            out["findings"] = extra
        path = EVIDENCE_DIR / name
        path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path


def env_flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default) == "1"
