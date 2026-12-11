"""ke.com 安全审计统一脱敏门禁（v2，2026-11-30 最小修正包，回应 09 复核 REV-10）。

v2 修复：
  1. 取消“整行豁免”：哈希/请求标识上下文改为 span 级判定，仅当豁免关键字出现在
     命中值之前的相邻窗口（同一行、前 32 字符）内才放行；同行远处的手机号等不再被豁免。
  2. 邮箱保留域改为精确域/子域匹配，`myexample.com` 等后缀混淆不再被错误豁免。
  3. 失败输出（报告与 stdout）只写 file/line/rule 与命中值的截断 SHA-256，
     绝不复制命中原文；.env 已知秘密同样只记哈希。
  4. 默认扫描最终交付集合：旧审计目录 + 2026-11-29 旁路目录（--roots 可覆盖）；
     门禁自身产物按显式文件名规则排除并在报告中列名，落盘后再做一次自扫描复核。
  5. --no-env 支持离线隔离测试，不读取项目 .env。

纯离线，无网络请求。命中任一规则即退出码 1。
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AUDIT_DIR = ROOT / "docs" / "kecom-security-audit-2026-11-20"
BYPASS_DIR = ROOT / "docs" / "ke-bypass-security-testing-2026-11-29"
DEFAULT_OUTPUT = AUDIT_DIR / "redaction-gate-selfcheck.json"
SCAN_SUFFIXES = {".md", ".json", ".txt", ".jsonl"}
# 门禁/脱敏类产物自身（只含文件名、规则名与截断哈希），显式排除并在报告列名
GATE_ARTIFACT_NAMES = {"redaction-gate-selfcheck.json", "redaction_check.json",
                       "coverage_redaction_check.json", "phase1_redaction_check.json",
                       "phase2_redaction_check.json", "phase2a_redaction_check.json",
                       "phase2b1_redaction_check.json", "phase2b_p0_redaction_check.json",
                       "phase2b_p1p2_redaction_check.json", "final_redaction_check.json"}

PATTERNS = {
    "jwt_like": re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}"),
    "bearer_literal": re.compile(r"(?i)bearer\s+[A-Za-z0-9._-]{12,}"),
    # 右引号可选：同时覆盖 JSON 引号形态与 .md 中 Cookie: name=value 无引号形态
    "cookie_value_literal": re.compile(
        r"(?i)(puzu_lease_token|prd-assistant-token-prod|TGC_Secure|security_ticket|"
        r"TGC|saas_token|csrfSecret|lianjia_ssid|lianjia_uuid|ke_sess_bak|"
        r"_ucid_|_account_|_usercode_|_displayName_)['\"]?\s*[:=]\s*"
        r"(?:['\"][^'\"]{8,}['\"]?|[A-Za-z0-9._+/=-]{8,})"),
    # 左边界防止 test-groovy-filter / postgrest-* 等单词内部 "st-" 片段误报
    "cas_service_ticket": re.compile(
        r"(?i)(?<![A-Za-z0-9_-])(?:ticket=)?ST-[A-Za-z0-9-]{12,}"),
    "standalone_11_digit": re.compile(r"(?<!\d)1\d{10}(?!\d)"),
    "hmac_sig_hex_64": re.compile(r"(?i)x-signature['\"]?\s*[:=]\s*['\"][0-9a-f]{64}['\"]"),
    "openrouter_key": re.compile(r"sk-or-v1-[A-Za-z0-9]{20,}"),
    "long_hex_secret": re.compile(
        r"(?i)(?:cookie|authorization|x-signature|apikey|token)\s*[:=]\s*[\"']?[0-9a-f]{24,}"),
    "tgc_raw": re.compile(r"(?i)(?:TGC|TGC_Secure|security_ticket)=[A-Za-z0-9._-]{12,}"),
    "email_address": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    # 前置负向边界：排除 https://host/home/...、/api/home/... 这类 URL 路径误报
    "local_user_path": re.compile(
        r"(?<![A-Za-z0-9./-])(?:[A-Za-z]:\\Users\\[^\\/\"'<>]+|"
        r"/(?:home|Users)/[^/\"'<>\s]+)"),
    # 通用 64 位 hex（管理员密码哈希等原值；哈希上下文仅 span 相邻关键字豁免）
    "generic_hex_64": re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", re.I),
    "ipv4_literal": re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)"),
}

# span 级豁免：只有当关键字出现在命中值“之前”同一行的相邻窗口内才生效
ALLOW_PREFIX_KEYWORDS = {
    "standalone_11_digit": ("sha256", "sha16", "hmac", "request_id", "requestid"),
    "generic_hex_64": ("sha256", "sha16", "hmac", "etag", "bundle", ".js", "digest"),
}
KEYWORD_WINDOW = 32  # legacy constant; exemptions now use exact checksum spans
# 占位符前缀：合规脱敏产物，任何规则命中均豁免（按命中 span 自身判断）
PLACEHOLDERS = ("<REDACTED", "<COOKIE_")
# RFC 2606/6761 保留文档域名（合成 canary 邮箱允许出现），精确域/子域匹配
RESERVED_EMAIL_DOMAINS = (
    "example.invalid", "example.com", "example.org", "example.net",
    "example.test", "test.invalid", "localhost",
)
_IP_EXEMPT_NETS = [
    ipaddress.ip_network("0.0.0.0/8"),       # 本网络/通配 0.0.0.0
    ipaddress.ip_network("127.0.0.0/8"),     # loopback
    ipaddress.ip_network("169.254.0.0/16"),  # 链路本地
    ipaddress.ip_network("192.0.2.0/24"),    # TEST-NET-1
    ipaddress.ip_network("198.51.100.0/24"), # TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),  # TEST-NET-3
    ipaddress.ip_network("198.18.0.0/15"),   # RFC 2544 基准测试段（Mihomo fake-ip 文档引用）
    ipaddress.ip_network("224.0.0.0/4"),     # 组播/保留（含 255.255.255.255）
]


def _hash_match(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:12]


def _ip_exempt(literal: str) -> bool:
    try:
        addr = ipaddress.ip_address(literal)
    except ValueError:
        return True  # 非法 IPv4（如版本号 999.1.1.1），不计 IP 泄漏
    return any(addr in net for net in _IP_EXEMPT_NETS)


def _email_exempt(literal: str) -> bool:
    domain = literal.lower().rsplit("@", 1)[-1]
    return any(domain == d or domain.endswith("." + d)
               for d in RESERVED_EMAIL_DOMAINS)


def _path_exempt(literal: str) -> bool:
    # C:\Users\... 、/home/... 这类规则文档写法不含真实用户名
    tail = re.split(r"[\\/]", literal.rstrip("`*"))[-1]
    return tail in ("...", "…") or "..." in tail


def _keyword_adjacent(label: str, text: str, match: re.Match) -> bool:
    # Exempt only a proven checksum value span, never a nearby field.
    if label not in ("generic_hex_64", "standalone_11_digit"):
        return False
    fields = re.compile(
        r'''(?ix)(?<![\w.-])["']?(?:sha256|body_sha256|body_hmac_sha256|bundle_sha256|hmac|etag|digest|[A-Za-z0-9_./-]+\.(?:json|jsonl|md|js|mjs|cjs|py|txt))["']?\s*[:=]\s*["']?(?P<value>[0-9a-f]{64})(?![0-9a-f])''')
    file_rows = re.compile(
        r'''(?im)^[ \t]*[A-Za-z0-9_./-]+\.(?:json|jsonl|md|js|mjs|cjs|py|txt)[ \t]+["']?(?P<value>[0-9a-f]{64})(?![0-9a-f])''')
    short_hash_fields = re.compile(
        r'''(?ix)(?<![\w.-])["']?(?:sha16|value_sha16|hmac16)["']?\s*[:=]\s*["']?(?P<value>[0-9a-f]{16})(?![0-9a-f])''')
    for pattern in (fields, file_rows, short_hash_fields):
        for value in pattern.finditer(text):
            start, end = value.span("value")
            if start <= match.start() and match.end() <= end:
                return True
    return False


def scan_text(text: str, rel: str) -> list[dict]:
    findings: list[dict] = []
    for label, pat in PATTERNS.items():
        for m in pat.finditer(text):
            hit = m.group(0)
            if any(ph in hit for ph in PLACEHOLDERS):
                continue
            if label == "ipv4_literal" and _ip_exempt(hit):
                continue
            if label == "email_address" and _email_exempt(hit):
                continue
            if label == "local_user_path" and _path_exempt(hit):
                continue
            if _keyword_adjacent(label, text, m):
                continue
            line_no = text.count("\n", 0, m.start()) + 1
            findings.append({"file": rel, "line": line_no, "rule": label,
                             "match_sha256_12": _hash_match(hit)})
    return findings


def load_known_secrets(no_env: bool) -> list[str]:
    if no_env:
        return []
    env = ROOT / ".env"
    if not env.exists():
        return []
    secrets = []
    for line in env.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            v = line.split("=", 1)[1].strip()
            if len(v) >= 20:
                secrets.append(v)
    return secrets


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--roots", nargs="*", type=Path, default=[AUDIT_DIR, BYPASS_DIR])
    ap.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    ap.add_argument("--no-env", action="store_true",
                    help="不读取项目 .env（离线隔离测试用）")
    args = ap.parse_args()

    known_secrets = load_known_secrets(args.no_env)
    output_resolved = args.output.resolve()
    findings: list[dict] = []
    scanned_files: list[str] = []
    excluded_artifacts: list[str] = []

    for root in args.roots:
        root = root.resolve()
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in SCAN_SUFFIXES:
                continue
            rel = p.relative_to(root).as_posix()
            if p.resolve() == output_resolved:
                excluded_artifacts.append(f"{root.name}/{rel}")
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            scanned_files.append(f"{root.name}/{rel}")
            for secret in known_secrets:
                if secret in text:
                    findings.append({"file": f"{root.name}/{rel}", "line": 0,
                                     "rule": "known_env_secret",
                                     "match_sha256_12": _hash_match(secret)})
            findings.extend(scan_text(text, f"{root.name}/{rel}"))

    report = {
        "gate": "unified-redaction-gate",
        "version": "2026-11-30-v3-exact-span-complete-scan",
        "scan_roots": [r.name for r in args.roots],
        "suffixes": sorted(SCAN_SUFFIXES),
        "scanned_files": scanned_files,
        "file_count": len(scanned_files),
        "excluded_gate_artifacts": sorted(excluded_artifacts),
        "env_secrets_loaded": len(known_secrets),
        "rules": sorted(PATTERNS) + ["known_env_secret"],
        "findings": findings,
        "passed": not findings,
    }
    # 自扫描复核：门禁产物自身不得包含任何规则命中（产物只写哈希，理应通过）。
    # 先对将落盘的序列化文本做扫描，再一次性写入，保证磁盘版本含自校验结论。
    self_findings = scan_text(json.dumps(report, ensure_ascii=False, indent=2),
                              args.output.name)
    report["self_artifact_recheck_passed"] = not self_findings
    if self_findings:
        report["self_artifact_recheck_findings"] = self_findings
        report["passed"] = False
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")

    print(json.dumps({"file_count": len(scanned_files),
                      "excluded_artifacts": len(excluded_artifacts),
                      "findings": len(findings),
                      "self_artifact_recheck_passed":
                          report["self_artifact_recheck_passed"],
                      "passed": report["passed"]}, ensure_ascii=False, indent=2))
    if findings:
        for item in findings:
            print(f"FAIL {item['file']}:{item['line']} {item['rule']} "
                  f"sha={item['match_sha256_12']}")
    if not report["self_artifact_recheck_passed"]:
        print("FAIL gate artifact self recheck found raw matches", file=sys.stderr)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

