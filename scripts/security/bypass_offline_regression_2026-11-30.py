#!/usr/bin/env python3
"""旁路采集器/脱敏门禁离线合成回归（2026-11-30 最小修正包 E 阶段）。

全部用例只使用环回 HTTP 服务、注入式假 opener 与临时目录合成值：
  - 跨主机 302、logout 保护、循环、限跳、外域拦截、终态归属；
  - URLError.reason 包装的证书异常分类与诊断重试计数、SSLEOF 不重试；
  - 无 Content-Type JSON 解析、七分类、字段白名单（不存原值/PII）；
  - 脱敏门禁：整行豁免失效、邮箱域边界、失败产物不复制原文。
不读取 .env，不访问任何企业目标，不使用真实凭据。证据带唯一 run_id 落盘且禁止覆盖。
"""
from __future__ import annotations

import json
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bypass_http_lib as hlib  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
GATE = Path(__file__).resolve().parent / "redaction_gate.py"
LOOP_SUFFIXES = ("127.0.0.1", "localhost")
SYNTH_PHONE = "13912345678"
SYNTH_HEX = "a" * 64
SYNTH_SECRET_LIKE = "b" * 64

results: list[dict] = []


def check(case: str, cond: bool, detail: str = "") -> None:
    results.append({"case": case, "passed": bool(cond), "detail": detail[:300]})
    print(("PASS" if cond else "FAIL"), case, detail[:160])
    if not cond:
        check.failed += 1  # type: ignore[attr-defined]


check.failed = 0  # type: ignore[attr-defined]


class Handler(BaseHTTPRequestHandler):
    requests_seen: list[str] = []

    def log_message(self, *args):  # noqa: D401
        pass

    def _send(self, code: int, headers: dict | None = None, body: bytes = b""):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        type(self).requests_seen.append(self.path)
        p = self.path
        if p == "/begin":
            self._send(302, {"Location": f"http://localhost:{PORT}/logout"})
        elif p == "/logout":
            self._send(200, {"Content-Type": "text/html"},
                       b"<html><title>logged out</title></html>")
        elif p == "/loop-a":
            self._send(302, {"Location": f"http://127.0.0.1:{PORT}/loop-b"})
        elif p == "/loop-b":
            self._send(302, {"Location": f"http://127.0.0.1:{PORT}/loop-a"})
        elif re.match(r"^/chain/\d+$", p):
            n = int(p.rsplit("/", 1)[1])
            self._send(302, {"Location": f"http://127.0.0.1:{PORT}/chain/{n+1}"})
        elif p == "/external":
            self._send(302, {"Location": "http://outside.example.test/x"})
        elif p == "/cross":
            self._send(302, {"Location": f"http://localhost:{PORT}/final"})
        elif p == "/final":
            self._send(200, {"Content-Type": "text/html",
                             "Set-Cookie": "terminal_token=abc123; Path=/"},
                       b'<html><div id="app">shell</div></html>')
        elif p == "/json-no-ct":
            self._send(200, {"Content-Type": "text/plain"},
                       json.dumps({"errno": 401, "errmsg": "not login",
                                   "data": None}).encode())
        elif p == "/pages/login":
            self._send(200, {"Content-Type": "text/html"},
                       "<html><title>员工登录</title></html>".encode("utf-8"))
        elif p == "/pages/risk":
            self._send(200, {"Content-Type": "text/html"},
                       "<html><title>安全验证</title><body>captcha 风控拦截</body></html>".encode("utf-8"))
        elif p == "/pages/shell":
            self._send(200, {"Content-Type": "text/html"},
                       b'<html><body><div id="app"></div></body></html>')
        elif p == "/pages/public":
            self._send(200, {"Content-Type": "text/html"},
                       "<html><title>关于我们</title><body>marketing</body></html>".encode("utf-8"))
        elif p == "/api/envelope":
            self._send(200, {"Content-Type": "application/json"},
                       json.dumps({"errno": 402, "errmsg": "not login"}).encode())
        elif p == "/api/pii":
            self._send(200, {"Content-Type": "application/json"},
                       json.dumps({"errno": 0, "owner_mobile": SYNTH_PHONE,
                                   "internal_name": "zhang" + "san" * 20,
                                   "active": True, "items": [1, 2, 3]}).encode())
        elif p == "/origin-err":
            self._send(400, {"Content-Type": "text/html"},
                       b"<html>origin not in white list</html>")
        elif p == "/no-id":
            self._send(404, {"Content-Type": "application/json"},
                       b'{"detail":"Not Found"}')
        else:
            self._send(404)


# --- 注入式假 opener：模拟包装 TLS 异常 -------------------------------------
class Hdr:
    def __init__(self, ctype="application/json", cookies=None):
        self._ctype, self._cookies = ctype, cookies or []

    def get(self, k, d=None):
        if k == "Content-Type":
            return self._ctype
        return d or ""

    def get_all(self, k, d=None):
        return self._cookies if k == "Set-Cookie" else (d or [])


class FakeResp:
    def __init__(self, body=b'{"errno":0}', ctype="application/json",
                 status=200, cookies=None):
        self._body, self.status, self.headers = body, status, Hdr(ctype, cookies)

    def read(self, n=-1):
        return self._body


def make_tls_opener(strict_exc, diag_resp=None, diag_exc=None):
    class Opener:
        def __init__(self, verify):
            self.verify = verify

        def open(self, req, timeout=None):
            if self.verify:
                raise urllib.error.URLError(strict_exc)
            if diag_exc is not None:
                raise urllib.error.URLError(diag_exc)
            return diag_resp if diag_resp is not None else FakeResp()
    return Opener


def review_boundary_checks(run_id: str) -> None:
    from email.message import Message
    import redaction_gate as gate
    class Capture:
        def __init__(self, responses):
            self.responses = list(responses)
            self.requests = []
        def open(self, req, timeout=None):
            self.requests.append(req)
            value = self.responses.pop(0)
            if isinstance(value, BaseException):
                raise value
            return value
    def response(status=200, location=None):
        obj = FakeResp(b"OK", "text/plain", status)
        obj.headers = Message()
        obj.headers["Content-Type"] = "text/plain"
        if location:
            obj.headers["Location"] = location
        return obj
    def request(op, url, **kwargs):
        return hlib.safe_request(url, run_id=run_id, attempt_id="review",
                                 opener_factory=lambda _: op, **kwargs)
    op = Capture([response()])
    res = request(op, "https://first.ke.com/read?fixture=owned")
    check("request_query_retained_evidence_redacted",
          op.requests[0].full_url.endswith("?fixture=owned")
          and "fixture" not in json.dumps(res.to_dict()))
    op = Capture([response(302, "?page=2"), response()])
    res = request(op, "https://first.ke.com/read?page=1")
    check("query_only_redirect_is_not_false_loop",
          res.ok and len(op.requests) == 2
          and op.requests[-1].full_url.endswith("?page=2"))
    secret_headers = {"Authorization": "Bearer synthetic-placeholder",
                      "Cookie": "test=synthetic-placeholder",
                      "X-Api-Key": "synthetic-placeholder"}
    op = Capture([response(302, "https://second.ke.com/end"), response()])
    request(op, "https://first.ke.com/begin", headers=secret_headers)
    check("cross_origin_credentials_removed",
          len(op.requests) == 2
          and not any(k.lower() in {"authorization", "cookie", "x-api-key"}
                      for k, _ in op.requests[-1].header_items()))
    op = Capture([response(302, "/end"), response()])
    request(op, "https://first.ke.com/begin", headers=secret_headers)
    check("same_origin_credentials_preserved",
          any(k.lower() == "authorization" for k, _ in op.requests[-1].header_items()))
    op = Capture([response(302, "http://first.ke.com/end")])
    res = request(op, "https://first.ke.com/begin", headers=secret_headers)
    check("https_downgrade_blocked", len(op.requests) == 1
          and res.blocked_reason == "scheme_downgrade")
    op = Capture([response(307, "https://second.ke.com/end")])
    res = request(op, "https://first.ke.com/begin", method="POST", data=b"synthetic-owned")
    check("cross_origin_post_body_blocked", len(op.requests) == 1
          and res.blocked_reason == "cross_origin_body")
    err = urllib.error.URLError(ssl.SSLCertVerificationError("synthetic mismatch"))
    op = Capture([err])
    res = request(op, "https://first.ke.com/read")
    check("tls_strict_by_default", not res.ok and res.tls_verify_failed
          and res.urlopen_calls == 1 and not res.tls_diagnostic_retry)
    op = Capture([err])
    res = request(op, "https://first.ke.com/read", headers=secret_headers,
                  allow_tls_diagnostic=True)
    check("tls_unverified_retry_never_sends_credentials",
          not res.ok and len(op.requests) == 1 and not res.tls_diagnostic_retry)
    parsed = hlib.classify_response(
        200, "application/json", b'{"errno":0,"errmsg":"Success","data":{"owned":true}}',
        "first.ke.com", "/read")
    check("success_envelope_not_error", parsed["classification"] == "api_json")
    phone = "199" + "00000000"
    check("checksum_neighbor_does_not_exempt_phone",
          any(f["rule"] == "standalone_11_digit"
              for f in gate.scan_text(json.dumps({"sha256":"ok","phone":phone}),"a.json")))
    check("bundle_neighbor_does_not_exempt_secret",
          any(f["rule"] == "generic_hex_64"
              for f in gate.scan_text(json.dumps({"bundle":"app.js","password_hash":"f"*64}),"a.json")))
    check("uppercase_hex_secret_detected",
          any(f["rule"] == "generic_hex_64"
              for f in gate.scan_text("password_hash="+("F"*64),"a.txt")))
    mixed = gate.scan_text(json.dumps({"artifact.json":"f"*64, "api_key":"e"*64}),"a.json")
    check("exact_file_checksum_span_only",
          sum(f["rule"]=="generic_hex_64" for f in mixed) == 1)
    mixed_body = gate.scan_text(json.dumps({"body_sha256":"a"*64, "password_hash":"f"*64}),"a.json")
    check("typed_body_checksum_does_not_hide_neighbor_secret",
          sum(f["rule"]=="generic_hex_64" for f in mixed_body) == 1)
    mixed_short = gate.scan_text(json.dumps({"value_sha16":"a"+phone+"bbbb", "phone":phone}),"a.json")
    check("typed_short_fingerprint_does_not_hide_neighbor_phone",
          sum(f["rule"]=="standalone_11_digit" for f in mixed_short) == 1)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root/"redaction_check.json").write_text(json.dumps({"synthetic":phone}),encoding="utf-8")
        out = root/"own-report.json"
        proc = subprocess.run([sys.executable,"-B",str(GATE),"--no-env","--roots",td,
                               "--output",str(out)],capture_output=True,text=True,encoding="utf-8")
        report = json.loads(out.read_text(encoding="utf-8"))
        check("other_gate_artifacts_are_scanned",
              not report["passed"] and proc.returncode == 1
              and any("redaction_check.json" in f["file"] for f in report["findings"])
              and phone not in proc.stdout and phone not in json.dumps(report))


def main() -> int:
    run_id = hlib.new_run_id()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    global PORT
    PORT = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{PORT}"

    # 1. 跨主机 302 -> logout：必须拦截且服务端从未收到 /logout
    r = hlib.safe_request(f"{base}/begin", run_id=run_id, attempt_id="t1",
                          corp_suffixes=LOOP_SUFFIXES)
    check("cross_host_302_to_logout_blocked",
          r.blocked_reason == "logout_path" and r.final_path == "/begin"
          and r.chain[0]["status"] == 302 and r.host_changed is False)
    check("logout_never_requested_on_server", "/logout" not in Handler.requests_seen,
          str(Handler.requests_seen))

    # 2. 重定向循环
    r = hlib.safe_request(f"{base}/loop-a", run_id=run_id, attempt_id="t2",
                          corp_suffixes=LOOP_SUFFIXES)
    check("redirect_loop_blocked", r.blocked_reason == "redirect_loop"
          and len(r.chain) >= 2
          and r.chain[-1]["decision"] == "blocked_redirect_loop",
          str([(h["path"], h.get("decision")) for h in r.chain]))

    # 3. 限跳
    r = hlib.safe_request(f"{base}/chain/0", run_id=run_id, attempt_id="t3",
                          corp_suffixes=LOOP_SUFFIXES, max_hops=4)
    check("max_hops_blocked", r.blocked_reason == "max_hops"
          and len(r.chain) == 4, f"hops={len(r.chain)}")

    # 4. 外域拦截
    r = hlib.safe_request(f"{base}/external", run_id=run_id, attempt_id="t4",
                          corp_suffixes=LOOP_SUFFIXES)
    check("external_redirect_blocked", r.blocked_reason == "external_redirect"
          and r.chain[-1]["location_safe"]["host"] == "outside.example.test")

    # 5. 允许的跨主机跟随：终态归属准确，Cookie 只挂终态
    r = hlib.safe_request(f"{base}/cross", run_id=run_id, attempt_id="t5",
                          corp_suffixes=LOOP_SUFFIXES)
    check("cross_host_follow_attribution",
          r.ok and r.final_host == "localhost" and r.host_changed is True
          and r.final_path == "/final"
          and [c["name"] for c in r.set_cookies] == ["terminal_token"]
          and r.chain[0]["host"] == "127.0.0.1",
          f"final={r.final_host} cookies={[c['name'] for c in r.set_cookies]}")
    # 入口跳的元数据不得包含终态 Cookie
    entry_cookies = r.chain[0].get("set_cookies")
    check("entry_hop_has_no_terminal_cookie", not entry_cookies)

    # 6. 包装的证书异常：分类正确 + 一次诊断重试 + 计数
    import hashlib
    cert_exc = ssl.SSLCertVerificationError("certificate verify failed")
    r = hlib.safe_request("https://rule-chat.ttb.test.ke.com/api/x",
                          run_id=run_id, attempt_id="t6", allow_tls_diagnostic=True,
                          opener_factory=make_tls_opener(cert_exc))
    check("wrapped_cert_error_classified_with_diagnostic",
          r.ok and r.tls_verify_failed and r.tls_diagnostic_retry
          and r.urlopen_calls == 2
          and r.error_class == "SSLCertVerificationError"
          and [h.get("tls_verify") for h in r.chain] ==
          ["strict_failed", "diagnostic_unverified"],
          f"calls={r.urlopen_calls} chain={[h.get('tls_verify') for h in r.chain]}")

    # 7. 诊断重试也失败：两次尝试均落证据，ok=false
    r = hlib.safe_request("https://rule-chat.ttb.test.ke.com/api/x",
                          run_id=run_id, attempt_id="t7", allow_tls_diagnostic=True,
                          opener_factory=make_tls_opener(
                              cert_exc, diag_exc=ssl.SSLEOFError("eof")))
    check("diagnostic_failure_recorded",
          (not r.ok) and r.tls_verify_failed and r.urlopen_calls == 2
          and r.error_class == "SSLEOFError"
          and r.classification["classification"] == "transport_error")

    # 8. SSLEOF 包装：不触发诊断重试
    r = hlib.safe_request("https://x.ke.com/y", run_id=run_id, attempt_id="t8",
                          opener_factory=make_tls_opener(ssl.SSLEOFError("eof")))
    check("ssleof_no_diagnostic_retry",
          (not r.ok) and not r.tls_diagnostic_retry and r.urlopen_calls == 1
          and r.error_class == "SSLEOFError"
          and r.error_chain == ["URLError", "SSLEOFError"])

    # 9. 无 Content-Type 的 JSON 仍解析
    r = hlib.safe_request(f"{base}/json-no-ct", run_id=run_id, attempt_id="t9",
                          corp_suffixes=LOOP_SUFFIXES)
    c = r.classification
    check("json_without_content_type_parsed",
          c["json_parsed_without_content_type"] is True
          and c["classification"] == "error_envelope"
          and c["business_codes"].get("errno") == 401
          and c["business_codes"].get("errmsg_len") == 9
          and c["authz_signal"] == "business_code_auth_required",
          json.dumps(c, ensure_ascii=False))

    # 10. 页面四分类
    for path, expect in [("/pages/login", "login_page"),
                         ("/pages/risk", "risk_control_challenge"),
                         ("/pages/shell", "app_shell_html"),
                         ("/pages/public", "public_html")]:
        rr = hlib.safe_request(f"{base}{path}", run_id=run_id,
                               attempt_id="t10", corp_suffixes=LOOP_SUFFIXES)
        check(f"classify_{expect}",
              rr.classification["classification"] == expect,
              rr.classification["classification"])

    # 11. 字段白名单：业务码/布尔保留，PII 与任意原值不落证据
    r = hlib.safe_request(f"{base}/api/pii", run_id=run_id, attempt_id="t11",
                          corp_suffixes=LOOP_SUFFIXES)
    blob = json.dumps(r.to_dict(), ensure_ascii=False)
    shape = r.classification["json_shape"]
    check("pii_and_raw_values_not_retained",
          SYNTH_PHONE not in blob and "zhangsan" not in blob
          and shape["owner_mobile"] == "str" and shape["active"] is True
          and shape["items"]["_list_len"] == 3
          and r.classification["business_codes"].get("errno") == 0)

    # 12. 前置错误分支不算鉴权通过
    r = hlib.safe_request(f"{base}/origin-err", run_id=run_id, attempt_id="t12a",
                          corp_suffixes=LOOP_SUFFIXES)
    check("origin_error_not_rbac",
          r.classification["authz_signal"] ==
          "precondition_origin_rejected_not_rbac")
    r = hlib.safe_request(f"{base}/no-id", run_id=run_id, attempt_id="t12b",
                          corp_suffixes=LOOP_SUFFIXES)
    check("no_id_404_not_authz",
          r.classification["authz_signal"] == "http_404_not_authz_evidence")

    # 13. 证据写入防覆盖
    tmp_ev = Path(tempfile.mkdtemp()) / "ev.json"
    hlib.write_evidence(tmp_ev, {"run_id": run_id})
    overwrite = False
    try:
        hlib.write_evidence(tmp_ev, {"run_id": "other"})
        overwrite = True
    except FileExistsError:
        pass
    check("evidence_write_refuses_overwrite", not overwrite)

    # 14-19. 脱敏门禁合成样例（独立临时目录，--no-env，不碰项目 .env）
    gate_dir = Path(tempfile.mkdtemp())
    (gate_dir / "case_phone.txt").write_text(
        f"normal line\nphone={SYNTH_PHONE}\n", encoding="utf-8")
    # 同行远处出现 sha256 关键字：手机号不得被整行豁免
    (gate_dir / "case_phone_and_hash.txt").write_text(
        f"phone={SYNTH_PHONE} other content padding padding "
        f"sha256={SYNTH_HEX}\n", encoding="utf-8")
    # 相邻 bundle 关键字的 64hex 应豁免；同行另一处无上下文 64hex 应命中
    (gate_dir / "case_hex_context.txt").write_text(
        f'bundle/app.js "{SYNTH_HEX}"\nsecret={SYNTH_SECRET_LIKE}\n',
        encoding="utf-8")
    (gate_dir / "case_email.txt").write_text(
        "good@example.com\nbad@myexample.com\nsub@mail.example.org\n",
        encoding="utf-8")
    out_dir = gate_dir / "out"
    proc = subprocess.run(
        [sys.executable, "-B", str(GATE), "--no-env",
         "--roots", str(gate_dir),
         "--output", str(out_dir / "redaction-gate-selfcheck.json")],
        capture_output=True, text=True, encoding="utf-8")
    report = json.loads((out_dir / "redaction-gate-selfcheck.json").read_text(
        encoding="utf-8"))
    hash_hex_a = hashlib.sha256(SYNTH_HEX.encode()).hexdigest()[:12]
    hash_hex_b = hashlib.sha256(SYNTH_SECRET_LIKE.encode()).hexdigest()[:12]
    check("gate_detects_synthetic_phone",
          any(f["rule"] == "standalone_11_digit"
              and f["file"].endswith("case_phone.txt") for f in report["findings"]))
    check("gate_no_whole_line_exemption",
          any("case_phone_and_hash" in f["file"]
              and f["rule"] == "standalone_11_digit" for f in report["findings"]))
    # 相邻 bundle 上下文的 64hex 放行；同行无上下文的另一个 64hex 必须命中
    hex_findings = [f for f in report["findings"]
                    if "case_hex_context" in f["file"]]
    check("gate_span_exemption_and_unrelated_hex_flagged",
          all(f["match_sha256_12"] != hash_hex_a for f in hex_findings)
          and any(f["match_sha256_12"] == hash_hex_b
                  and f["rule"] == "generic_hex_64" for f in hex_findings),
          str([(f["rule"], f["match_sha256_12"], f["line"]) for f in hex_findings]))
    check("gate_email_domain_boundary",
          any("case_email" in f["file"] and f["rule"] == "email_address"
              for f in report["findings"])
          and report["passed"] is False)
    # 失败 stdout 与报告都不得复制原文
    raw_leak = SYNTH_PHONE in proc.stdout or SYNTH_PHONE in json.dumps(report) \
        or SYNTH_HEX in proc.stdout or SYNTH_HEX in json.dumps(report)
    check("gate_failure_output_has_no_raw_values", not raw_leak)
    check("gate_self_artifact_recheck", report["self_artifact_recheck_passed"] is True)

    # 20. 保留域邮箱精确放行（独立干净目录应 passed=true）
    clean_dir = Path(tempfile.mkdtemp())
    (clean_dir / "ok.txt").write_text(
        "canary@example.com canary@example.test docs@mail.example.org\n",
        encoding="utf-8")
    proc2 = subprocess.run(
        [sys.executable, "-B", str(GATE), "--no-env",
         "--roots", str(clean_dir),
         "--output", str(clean_dir / "out" / "redaction-gate-selfcheck.json")],
        capture_output=True, text=True, encoding="utf-8")
    report2 = json.loads((clean_dir / "out" /
                          "redaction-gate-selfcheck.json").read_text(encoding="utf-8"))
    check("gate_reserved_emails_accepted",
          report2["passed"] is True and proc2.returncode == 0, proc2.stdout)

    shutil.rmtree(gate_dir, ignore_errors=True)
    shutil.rmtree(clean_dir, ignore_errors=True)
    srv.shutdown()

    review_boundary_checks(run_id)
    passed = sum(1 for x in results if x["passed"])
    payload = {"probe": "bypass_offline_regression",
               "run_id": run_id,
               "generated_at_utc": hlib.utc_now_iso(),
               "scope": "loopback HTTP + injected opener fakes + tempdir gate; "
                         "no .env, no enterprise targets, no real credentials",
               "total": len(results), "passed_count": passed,
               "failed_count": len(results) - passed,
               "cases": results}
    ev_dir = ROOT / "docs" / "ke-bypass-security-testing-2026-11-29" / "evidence" / run_id
    out = hlib.write_evidence(ev_dir / "offline_regression.json", payload)
    print(f"\n{passed}/{len(results)} cases passed; evidence={out}")
    return 0 if check.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

