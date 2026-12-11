#!/usr/bin/env python3
"""旁路安全检测统一采集层（2026-11-30 最小修正包，回应 09 复核 REV-01/02/06/10）。

设计红线：
  1. 默认禁用 urllib 自动重定向（NoRedirectHandler），每个 3xx 先落证据再人工审查；
     逐跳记录 scheme/host/path/方法/状态/Location（去 query），拦截 logout、跨企业后缀、
     循环和超跳，最终响应的头/Cookie/分类只归属于实际终态主机，不回挂入口。
  2. TLS 默认严格校验；仅当严格校验确实失败（含被 URLError.reason 包装的证书异常）时，
     显式做最多一次“诊断重试”（不校验证书），单独计数并落 tls_diagnostic_retry=true；
     绝不默认关闭校验；SSLEOF 等非证书类 TLS 异常不触发重试。
  3. 响应七分类：login_page / risk_control_challenge / public_html / app_shell_html /
     api_json / error_envelope / transport_error（无法判定时 unknown，不硬猜）。
     JSON 解析不依赖 Content-Type（无 CT 或 CT 异常同样尝试解析）；业务码走字段白名单，
     形状只保留键名/值类型/列表长度，不保存任意响应前缀、凭证值或 PII。
  4. 每次采集带 run_id 与 attempt_id；调用方负责写入不可覆盖的新证据文件。

仅依赖 Python 标准库。纯函数/注入 opener 的设计使全部逻辑可离线合成回归。
"""
from __future__ import annotations

import datetime
import http.cookies
import json
import re
import secrets
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
DEFAULT_CORP_SUFFIXES = (".ke.com", ".lianjia.com", ".deyoulife.com",
                         ".homelink.com.cn", ".dooioo.com")
DEFAULT_TIMEOUT = 12
DEFAULT_MAX_HOPS = 8
MAX_BODY_BYTES = 400_000

LOGOUT_RE = re.compile(r"(^|/)(logout|signout|logoff)(/|$)", re.I)
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
DIGIT11_RE = re.compile(r"(?<!\d)1\d{10}(?!\d)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
HEX64_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")

# 风控挑战页标记（仅用于分类判定，不保存正文）
RISK_MARKERS = ("风控", "安全验证", "滑块", "captcha", "sec-check", "risk-control",
                "访问验证", "人机验证", "wsc")
# 业务壳（SPA）标记
SHELL_MARKERS = ('id="app"', "id='app'", 'id="root"', 'id="root"',
                 "data-spa", "__INITIAL_STATE__", "window.__")
# 业务码白名单：只保留这些键的标量值（int/bool/短枚举字符串），其余一律只存类型
BUSINESS_CODE_KEYS = ("errno", "errcode", "code", "status", "success", "ok",
                      "ret", "rc", "result_code")
# 消息类键只存长度与脱敏后哈希分类，不存原文
MESSAGE_KEYS = ("errmsg", "msg", "message", "error_message", "errorMsg")
# 鉴权语义信号（REV-06：前置错误分支不得计为鉴权通过）
AUTHZ_NOT_LOGIN_RE = re.compile(r"not\s*login|未登录|登录已?过期|unauthor", re.I)
AUTHZ_ORIGIN_RE = re.compile(r"origin.{0,20}(white|allow)|not\s*in\s*white", re.I)
AUTHZ_PARAM_RE = re.compile(r"param|参数|invalid|validation", re.I)


def new_run_id() -> str:
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"run-{ts}-{secrets.token_hex(3)}"


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def write_evidence(path: Path, payload: dict) -> Path:
    """证据落盘：禁止覆盖已有文件（REV-01 修复包证据保全要求）。"""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"evidence file already exists, refusing to overwrite: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                    encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# 脱敏工具
# --------------------------------------------------------------------------- #
def scrub_text(raw: str, limit: int = 120) -> str:
    """标题/短文本清洗：邮箱、11 位手机号、64hex 全部替换后截断。"""
    t = re.sub(r"\s+", " ", raw).strip()
    t = EMAIL_RE.sub("[REDACTED_EMAIL]", t)
    t = DIGIT11_RE.sub("[REDACTED_PHONE]", t)
    t = HEX64_RE.sub("[REDACTED_HEX64]", t)
    return t[:limit]


def safe_location(loc: str) -> dict:
    """Location 只留 scheme/host/path，去 query/fragment。"""
    p = urllib.parse.urlsplit(loc)
    return {"scheme": p.scheme, "host": p.hostname or "", "path": p.path or "/"}


def header_meta(headers) -> dict:
    csp = headers.get("Content-Security-Policy", "")
    return {
        "server": (headers.get("Server") or "")[:60] or None,
        "content_type": (headers.get("Content-Type") or "")[:80] or None,
        "hsts_present": bool(headers.get("Strict-Transport-Security")),
        "csp_present": bool(csp),
        "frame_ancestors": bool(re.search(r"frame-ancestors", csp, re.I)),
        "x_frame_options": (headers.get("X-Frame-Options") or "")[:60] or None,
        "nosniff": bool(re.search(r"nosniff",
                                  headers.get("X-Content-Type-Options", ""), re.I)),
        "referrer_policy": (headers.get("Referrer-Policy") or "")[:80] or None,
        "acao": (headers.get("Access-Control-Allow-Origin") or "")[:120] or None,
        "acac": (headers.get("Access-Control-Allow-Credentials") or "")[:30] or None,
    }


def cookie_meta(headers) -> list[dict]:
    """只记录 Cookie 名称与属性，绝不记录值。"""
    out: list[dict] = []
    for line in headers.get_all("Set-Cookie", []) or []:
        try:
            c = http.cookies.SimpleCookie()
            c.load(line)
            for n, m in c.items():
                out.append({"name": n, "secure": bool(m["secure"]),
                            "httponly": bool(m["httponly"]),
                            "samesite": m["samesite"] or "unspecified",
                            "domain": m["domain"] or "(host-only)",
                            "has_value": bool(m.value),
                            "path_attr": m["path"] or None})
        except Exception:  # noqa: BLE001 - 畸形 Cookie 头不影响主流程
            out.append({"name": "unparsable_set_cookie", "has_value": True})
    return out


# --------------------------------------------------------------------------- #
# JSON 形状与字段白名单
# --------------------------------------------------------------------------- #
def whitelisted_shape(value: Any, depth: int = 0,
                      parent_key: str | None = None) -> Any:
    """压成形状：键名 + 值类型 + 列表长度；白名单标量保留业务码/布尔，不保留任意原值。"""
    if depth >= 3:
        return type(value).__name__
    if isinstance(value, dict):
        return {k: whitelisted_shape(v, depth + 1, k) for k, v in list(value.items())[:30]}
    if isinstance(value, list):
        return {"_list_len": len(value),
                "_item_shape": whitelisted_shape(value[0], depth + 1, parent_key)
                if value else None}
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        # 仅业务码白名单键下的整数保留原值（errno/code 等），其他整数只存类型
        return value if parent_key in BUSINESS_CODE_KEYS else type(value).__name__
    if isinstance(value, str):
        if parent_key in BUSINESS_CODE_KEYS and len(value) <= 24:
            return value  # 短枚举业务码（如 "ok"/"fail"）
        return type(value).__name__
    return type(value).__name__


def extract_business_codes(obj: Any, out: dict | None = None,
                           depth: int = 0) -> dict[str, Any]:
    """从解析后的 JSON 中抽取白名单业务码（int/bool/短枚举），消息键只记长度。"""
    if out is None:
        out = {}
    if depth > 4:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            lk = str(k).lower()
            if lk in BUSINESS_CODE_KEYS and isinstance(v, (int, bool)):
                out.setdefault(lk, v)
            elif lk in BUSINESS_CODE_KEYS and isinstance(v, str) and len(v) <= 24:
                out.setdefault(lk, v)
            elif lk in MESSAGE_KEYS and isinstance(v, str):
                out.setdefault(lk + "_len", len(v))
            elif isinstance(v, (dict, list)):
                extract_business_codes(v, out, depth + 1)
    elif isinstance(obj, list):
        for item in obj[:10]:
            extract_business_codes(item, out, depth + 1)
    return out


def try_parse_json(body: bytes, ctype: str) -> tuple[Any | None, bool]:
    """不依赖 Content-Type 解析 JSON；返回 (对象, 是否解析成功)。"""
    stripped = body.lstrip()[:1]
    ctype_l = (ctype or "").lower()
    looks_json = "json" in ctype_l or stripped in (b"{", b"[")
    if not looks_json:
        return None, False
    try:
        return json.loads(body.decode("utf-8", "replace")), True
    except (ValueError, UnicodeDecodeError):
        return None, False


# --------------------------------------------------------------------------- #
# 响应分类
# --------------------------------------------------------------------------- #
def _is_login(host: str, path: str, title: str) -> tuple[bool, str | None]:
    if host in ("login.ke.com", "login.lianjia.com"):
        return True, "login_host"
    if re.search(r"/(login|signin|caslogin|sso)(/|$)", path or "/", re.I):
        return True, "login_path"
    if re.search(r"登录|登陆|sign.?in|log.?in", title or "", re.I):
        return True, "login_title"
    return False, None


def classify_response(status: int, ctype: str, body: bytes,
                      host: str, path: str) -> dict:
    """七分类 + 鉴权语义信号。只返回安全字段，不返回正文片段。"""
    ctype_l = (ctype or "").lower()
    is_html = "html" in ctype_l
    title = ""
    if is_html:
        text = body.decode("utf-8", "replace")
        m = TITLE_RE.search(text)
        title = scrub_text(m.group(1)) if m else ""
    obj, parsed = try_parse_json(body, ctype)
    codes = extract_business_codes(obj) if parsed else {}
    shape = whitelisted_shape(obj) if parsed else None
    login, login_gate = _is_login(host, path, title)
    text_l = body.decode("utf-8", "replace").lower()[:20000] if is_html else ""

    classification = "unknown"
    confidence = "heuristic"
    markers: list[str] = []
    if parsed:
        classification = "api_json"
        confidence = "high"
        if isinstance(obj, dict):
            explicit_error = bool(obj.get("error"))
            bad_errno = (isinstance(obj.get("errno"), int)
                         and obj["errno"] not in (0, 200))
            if status >= 400 or explicit_error or bad_errno or obj.get("success") is False:
                classification = "error_envelope"
        if AUTHZ_NOT_LOGIN_RE.search(text_l) or (
                isinstance(codes.get("errno"), int) and codes["errno"] in (401, 402)):
            markers.append("auth_required_business_code")
    elif is_html:
        if login:
            classification = "login_page"
            confidence = "high"
        elif any(mk in text_l for mk in RISK_MARKERS):
            classification = "risk_control_challenge"
            markers.append("risk_marker")
        elif any(mk in text_l for mk in SHELL_MARKERS):
            classification = "app_shell_html"
        else:
            classification = "public_html" if title else "unknown"
    elif not body:
        classification = "empty_body"

    # 鉴权语义信号：前置错误分支不等于鉴权通过（REV-06）
    authz_signal = "none"
    if status in (401,):
        authz_signal = "http_401_auth_required"
    elif status == 403:
        authz_signal = "http_403_denied_edge_or_rbac_needs_context"
    elif status == 404:
        authz_signal = "http_404_not_authz_evidence"
    elif status in (400, 422):
        if AUTHZ_ORIGIN_RE.search(text_l):
            authz_signal = "precondition_origin_rejected_not_rbac"
        elif AUTHZ_PARAM_RE.search(text_l) or status == 422:
            authz_signal = "parameter_error_branch_not_authz_evidence"
        else:
            authz_signal = "http_4xx_precondition_not_authz_evidence"
    elif "auth_required_business_code" in markers:
        authz_signal = "business_code_auth_required"
    elif classification == "api_json" and status == 200:
        authz_signal = "http_200_json_semantics_unconfirmed"

    return {
        "classification": classification,
        "classification_confidence": confidence,
        "login_page": login,
        "login_gate": login_gate,
        "page_title": title or None,
        "markers": markers,
        "json_parsed_without_content_type": parsed and "json" not in ctype_l,
        "json_shape": shape,
        "business_codes": codes or None,
        "authz_signal": authz_signal,
    }


# --------------------------------------------------------------------------- #
# 禁用自动重定向的 opener
# --------------------------------------------------------------------------- #
class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """3xx 直接作为普通响应返回，绝不自动跟随（REV-01 核心修复）。"""

    def _intercept(self, req, fp, code, msg, headers):
        return urllib.response.addinfourl(fp, headers, req.full_url, code)

    http_error_301 = http_error_302 = http_error_303 = http_error_307 = \
        http_error_308 = _intercept


def build_opener(verify_tls: bool) -> urllib.request.OpenerDirector:
    ctx = ssl.create_default_context() if verify_tls else ssl._create_unverified_context()  # noqa: SLF001
    return urllib.request.build_opener(_NoRedirectHandler(),
                                       urllib.request.HTTPSHandler(context=ctx))


def unwrap_error(exc: BaseException) -> tuple[BaseException, list[str]]:
    """沿 URLError.reason 解包，返回最深异常与完整异常类名链。"""
    chain: list[str] = []
    cur = exc
    seen: set[int] = set()
    while id(cur) not in seen:
        seen.add(id(cur))
        chain.append(type(cur).__name__)
        reason = getattr(cur, "reason", None)
        if isinstance(reason, BaseException):
            cur = reason
            continue
        break
    return cur, chain


def is_cert_verify_error(exc: BaseException) -> bool:
    cur = exc
    seen: set[int] = set()
    while id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ssl.SSLCertVerificationError):
            return True
        reason = getattr(cur, "reason", None)
        if isinstance(reason, BaseException):
            cur = reason
            continue
        break
    # 兜底：某些封装只在消息里保留 verify failed 文本
    msg = str(exc).lower()
    return "certificate_verify_failed" in msg or "certificate verify failed" in msg


def scrub_error_text(exc: BaseException) -> str:
    txt = re.sub(r"[A-Za-z]:\\[^\s')]+|/home/[^\s')]+|/Users/[^\s')]+",
                 "<path>", str(exc))
    return txt[:160]


# --------------------------------------------------------------------------- #
# 主采集流程
# --------------------------------------------------------------------------- #
@dataclass
class FetchResult:
    ok: bool
    run_id: str
    entry_url_safe: dict
    chain: list[dict] = field(default_factory=list)
    final_status: int | None = None
    final_host: str | None = None
    final_path: str | None = None
    final_url_safe: dict | None = None
    host_changed: bool = False
    hop_count: int = 0
    blocked_reason: str | None = None
    tls_verify_failed: bool = False
    tls_diagnostic_retry: bool = False
    urlopen_calls: int = 0
    error_class: str | None = None
    error_chain: list[str] = field(default_factory=list)
    error_generic: str | None = None
    classification: dict | None = None
    headers: dict | None = None
    set_cookies: list[dict] = field(default_factory=list)
    body_bytes: int | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


def _normalize(url: str) -> str:
    # Request parameters stay in memory; safe_location/final_url_safe redact evidence.
    p = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path or "/", p.query, ""))


def _sensitive_header(name: str) -> bool:
    key = name.lower()
    return key in {"authorization", "cookie", "proxy-authorization", "x-api-key",
                   "api-key", "x-signature", "x-envelope-key"} or key.endswith("-token")


def safe_request(
    url: str,
    *,
    run_id: str,
    attempt_id: str,
    method: str = "GET",
    headers: dict | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_hops: int = DEFAULT_MAX_HOPS,
    corp_suffixes: tuple[str, ...] = DEFAULT_CORP_SUFFIXES,
    allow_tls_diagnostic: bool = False,
    opener_factory: Callable[[bool], urllib.request.OpenerDirector] | None = None,
    data: bytes | None = None,
) -> FetchResult:
    """人工逐跳的安全请求。opener_factory 可注入用于离线测试。"""
    opener_factory = opener_factory or build_opener
    p0 = urllib.parse.urlsplit(url)
    entry = {"scheme": p0.scheme, "host": p0.hostname or "", "path": p0.path or "/"}
    res = FetchResult(ok=False, run_id=run_id, entry_url_safe=entry)
    current = _normalize(url)
    visited: set[tuple] = set()
    req_headers = {"User-Agent": UA,
                   "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                   "Accept-Language": "zh-CN,zh;q=0.9"}
    if headers:
        req_headers.update(headers)

    for seq in range(max_hops + 1):
        part = urllib.parse.urlsplit(current)
        host, path = part.hostname or "", part.path or "/"
        visit_key = (method.upper(), part.scheme, host, part.port, path, part.query)
        if visit_key in visited:
            res.blocked_reason = "redirect_loop"
            res.chain.append({"seq": seq, "attempt_id": f"{attempt_id}-h{seq}",
                              "method": method.upper(), "scheme": part.scheme,
                              "host": host, "path": path,
                              "decision": "blocked_redirect_loop"})
            break
        visited.add(visit_key)
        hop: dict[str, Any] = {"seq": seq, "attempt_id": f"{attempt_id}-h{seq}",
                               "method": method.upper(), "scheme": part.scheme,
                               "host": host, "path": path}
        strict_opener = opener_factory(True)
        req = urllib.request.Request(current, method=method.upper(),
                                     headers=req_headers, data=data)
        try:
            try:
                r = strict_opener.open(req, timeout=timeout)
            except urllib.error.HTTPError as e:
                r = e  # 4xx/5xx 仍带头和体
            res.urlopen_calls += 1
        except (urllib.error.URLError, socket.timeout, TimeoutError,
                ConnectionError, OSError) as e:
            res.urlopen_calls += 1  # 严格校验尝试本身计入
            deepest, chain_names = unwrap_error(e)
            res.error_chain = chain_names
            res.error_class = type(deepest).__name__
            res.error_generic = scrub_error_text(deepest)
            cert_failure = is_cert_verify_error(e)
            if cert_failure:
                res.tls_verify_failed = True
            query_keys = {k.lower() for k, _ in urllib.parse.parse_qsl(part.query)}
            diagnostic_is_anonymous = (
                not any(_sensitive_header(k) for k in req_headers)
                and data is None
                and not query_keys.intersection({"token", "access_token", "refresh_token",
                                                 "ticket", "code", "password", "secret"}))
            if not (allow_tls_diagnostic and cert_failure and diagnostic_is_anonymous):
                # 非证书类异常（含 SSLEOF/RemoteDisconnected）：不做宽松重试
                hop["decision"] = "transport_error"
                hop["error_class"] = res.error_class
                res.chain.append(hop)
                res.hop_count = len(res.chain)
                res.classification = {
                    "classification": "transport_error",
                    "classification_confidence": "high",
                    "error_class": res.error_class,
                    "error_chain": res.error_chain,
                    "authz_signal": "none"}
                return res
            # 严格证书校验失败（含 URLError.reason 包装）：严格跳先落证据，
            # 再显式做最多一次不校验证书的诊断重试，单独 attempt_id 与计数
            res.tls_verify_failed = True
            res.tls_diagnostic_retry = True
            hop["tls_verify"] = "strict_failed"
            hop["decision"] = "tls_verify_failed_diagnostic_retry"
            res.chain.append(hop)
            diag_hop = dict(hop)
            diag_hop["attempt_id"] = f"{attempt_id}-h{seq}-tls-diag"
            diag_hop["tls_verify"] = "diagnostic_unverified"
            diag_hop.pop("decision", None)
            try:
                r = opener_factory(False).open(
                    urllib.request.Request(current, method=method.upper(),
                                           headers=req_headers, data=data),
                    timeout=timeout)
            except urllib.error.HTTPError as e2:
                r = e2  # 诊断重试的 4xx/5xx 仍可读取头/体
            except (urllib.error.URLError, socket.timeout, TimeoutError,
                    ConnectionError, OSError) as e2:
                res.urlopen_calls += 1
                d2, c2 = unwrap_error(e2)
                diag_hop["decision"] = "transport_error"
                diag_hop["error_class"] = type(d2).__name__
                res.chain.append(diag_hop)
                res.error_class = type(d2).__name__
                res.error_chain = c2
                res.error_generic = scrub_error_text(d2)
                res.hop_count = len(res.chain)
                res.classification = {
                    "classification": "transport_error",
                    "classification_confidence": "high",
                    "error_class": res.error_class,
                    "error_chain": c2,
                    "authz_signal": "none"}
                return res
            res.urlopen_calls += 1
            hop = diag_hop  # 后续成功路径以诊断跳身份落终态证据

        # 正常拿到响应（含被拦截为普通响应的 3xx）
        status = r.status
        body = r.read(MAX_BODY_BYTES)
        ctype = r.headers.get("Content-Type", "") or ""
        hop.update({"status": status, "content_type": ctype[:80] or None,
                    "body_bytes": len(body)})
        if status in (301, 302, 303, 307, 308):
            loc = r.headers.get("Location", "")
            hop["location_safe"] = safe_location(urllib.parse.urljoin(current, loc)) \
                if loc else None
            hop["decision"] = "redirect_received"
            res.chain.append(hop)
            if not loc:
                hop["decision"] = "terminal_redirect_without_location"
                _finalize(res, hop, r, body, ctype, host, path, current, entry)
                return res
            nxt = urllib.parse.urljoin(current, loc)
            npart = urllib.parse.urlsplit(nxt)
            nhost, npath = npart.hostname or "", npart.path or "/"
            if LOGOUT_RE.search(npath):
                hop["decision"] = "blocked_logout"
                res.blocked_reason = "logout_path"
                _finalize(res, hop, r, body, ctype, host, path, current, entry)
                return res
            if not nhost or not any(nhost == s.lstrip(".") or nhost.endswith(s)
                                    for s in corp_suffixes):
                hop["decision"] = "blocked_external_redirect"
                res.blocked_reason = "external_redirect"
                _finalize(res, hop, r, body, ctype, host, path, current, entry)
                return res
            nkey = (method.upper(), npart.scheme, nhost, npart.port, npath, npart.query)
            if nkey in visited:
                hop["decision"] = "blocked_redirect_loop"
                res.blocked_reason = "redirect_loop"
                _finalize(res, hop, r, body, ctype, host, path, current, entry)
                return res
            if seq + 1 >= max_hops:
                hop["decision"] = "blocked_max_hops"
                res.blocked_reason = "max_hops"
                _finalize(res, hop, r, body, ctype, host, path, current, entry)
                return res
            old_origin = (part.scheme.lower(), host.lower(),
                          part.port or (443 if part.scheme == "https" else 80))
            new_origin = (npart.scheme.lower(), nhost.lower(),
                          npart.port or (443 if npart.scheme == "https" else 80))
            if part.scheme.lower() == "https" and npart.scheme.lower() == "http":
                hop["decision"] = "blocked_scheme_downgrade"
                res.blocked_reason = "scheme_downgrade"
                _finalize(res, hop, r, body, ctype, host, path, current, entry)
                return res
            if new_origin != old_origin:
                if data is not None:
                    hop["decision"] = "blocked_cross_origin_body"
                    res.blocked_reason = "cross_origin_body"
                    _finalize(res, hop, r, body, ctype, host, path, current, entry)
                    return res
                removed = [k for k in req_headers if _sensitive_header(k)]
                req_headers = {k: v for k, v in req_headers.items()
                               if not _sensitive_header(k)}
                hop["credential_header_names_removed"] = sorted(k.lower() for k in removed)
            # 审查通过，逐跳跟随；303/301/302 的 POST 在真实浏览器会变 GET，本层仅记录
            hop["decision"] = "followed_after_review"
            current = _normalize(nxt)
            if method.upper() == "POST" and status in (301, 302, 303):
                method = "GET"
                data = None
            continue

        # 终态响应
        hop["decision"] = "terminal"
        res.chain.append(hop)
        _finalize(res, hop, r, body, ctype, host, path, current, entry)
        return res

    # for 循环耗尽仍未返回
    res.blocked_reason = res.blocked_reason or "max_hops"
    res.hop_count = len(res.chain)
    return res


def _finalize(res: FetchResult, hop: dict, r, body: bytes, ctype: str,
              host: str, path: str, current: str, entry: dict) -> None:
    """终态归属：头/Cookie/分类只挂实际终态主机，绝不回挂入口。"""
    res.ok = True
    res.final_status = r.status
    res.final_host = host
    res.final_path = path
    p = urllib.parse.urlsplit(current)
    res.final_url_safe = {"scheme": p.scheme, "host": host, "path": path}
    res.host_changed = host != entry["host"]
    res.hop_count = len(res.chain)
    res.body_bytes = len(body)
    res.headers = header_meta(r.headers)
    res.set_cookies = cookie_meta(r.headers)
    res.classification = classify_response(r.status, ctype, body, host, path)

