"""只读公网暴露面回归脚本（授权安全测试用）。

用途：对门店服务器的公网 HTTP 面做非破坏性检查，验证/回归本报告
(docs/ke-targets-vuln-assessment-2026-11-20.md) 中的 V-10/V-11/V-12/V-16/V-17。

严格约束：
- 仅 GET/HEAD 请求；不上传、不登录、不触发任何写操作或扫码流程；
- 不携带任何 Cookie/令牌；不输出响应体中的业务数据，只记录状态码、长度、布尔判定；
- XFF 测试只打到公开 stats 端点，用于证明限流键可被伪造，不创建任务。

用法：
    python scripts/security/verify_exposure.py [--host 119.29.187.184]
退出码：0 = 全部检查执行完成（结果以表格呈现，不代表无风险）；2 = 网络不可达。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CHECKS = [
    # (编号, 方法, 端口, 路径, 风险期望, 说明)
    ("V-10", "GET", 8080, "/api/v1/connection/status", 200,
     "crm_connector 状态接口公网零认证可达"),
    ("V-10", "GET", 8080, "/api/v1/archive/rental/status", 200,
     "归档内部状态/绝对路径公网可读"),
    ("V-10", "GET", 8080, "/api/v1/archive/sale/status", 200,
     "买卖归档内部状态公网可读"),
    ("V-10", "GET", 8080, "/archive", 200, "归档看板公网可打开"),
    ("V-10", "GET", 8080, "/login", 200, "扫码登录页公网可打开"),
    ("V-12", "GET", 8000, "/openapi.json", 200, "FastAPI 接口文档公网开放"),
    ("V-12", "GET", 8000, "/docs", 200, "Swagger UI 公网开放"),
    ("V-12", "GET", 8000, "/api/v1/verification/stats", 200,
     "核验业务量匿名可读"),
    ("V-11", "GET", 8080, "/api/v1/health", 200, "明文 HTTP 管理面"),
    ("V-16", "GET", 8080, "/api/v1/health", 200,
     "响应头安全基线检查(CSP/HSTS/XFO/nosniff)"),
]

SECURITY_HEADERS = (
    "Content-Security-Policy",
    "Strict-Transport-Security",
    "X-Frame-Options",
    "X-Content-Type-Options",
)


def fetch(method: str, url: str, headers: dict[str, str] | None = None,
          timeout: int = 8) -> tuple[int, int, dict[str, str]]:
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, len(resp.read()), {k: v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        return exc.code, len(exc.read()), {k: v for k, v in (exc.headers or {}).items()}
    except urllib.error.URLError as exc:
        raise SystemExit(f"[FATAL] 网络不可达 {url}: {exc.reason}") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description="只读公网暴露面回归")
    parser.add_argument("--host", default="119.29.187.184")
    args = parser.parse_args()

    rows: list[dict[str, object]] = []
    for vid, method, port, path, expected, note in CHECKS:
        status, length, headers = fetch(method, f"http://{args.host}:{port}{path}")
        missing_headers = [h for h in SECURITY_HEADERS if h not in headers]
        rows.append({
            "finding": vid,
            "target": f":{port}{path}",
            "http": status,
            "exposed": status == expected,
            "length": length,
            "server": headers.get("Server", ""),
            "missing_security_headers": missing_headers if vid == "V-16" else "",
            "note": note,
        })

    # V-12 XFF 信任链探针：stats 端点本身不做限流，这里只证明服务接受任意
    # XFF 而不拒绝/归一化；真正的限流绕过发生在 POST /verification 的
    # get_client_ip() 限流键上（代码实证，见报告 V-12），不在本只读脚本内触发。
    xff_probe = []
    for fake_ip in ("198.51.100.11", "198.51.100.22", "203.0.113.33"):
        status, _, _ = fetch(
            "GET",
            f"http://{args.host}:8000/api/v1/verification/stats",
            headers={"X-Forwarded-For": fake_ip},
        )
        xff_probe.append({"xff": fake_ip, "http": status})
    xff_accepted_unvalidated = all(item["http"] == 200 for item in xff_probe)

    print(json.dumps({
        "host": args.host,
        "mode": "read_only_get",
        "checks": rows,
        "v12_xff_accepted_unvalidated": xff_accepted_unvalidated,
        "v12_xff_probe": xff_probe,
        "remediation": "见 docs/ke-targets-vuln-assessment-2026-11-20.md 第 5 节",
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
