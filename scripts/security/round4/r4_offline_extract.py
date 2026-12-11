"""r4 离线静态特征提取器（0 网络请求，stdlib only）。

对 outputs/ 下已抓取的前端 bundle / HTML 做关键词邻域切片，服务四个核查域：
  1) 短信验证码 send_code/verify_code 契约与客户端校验
  2) 分享/邀请 Token 生成与数字型业务 ID
  3) CAS/风控 SDK 的 deviceId/sign 生成逻辑（KE-11）
  4) 限流/反爬灰度开关与 XFF 信任面

输出（工作产物，不入 evidence/ 证据门禁，避免 628 段原始代码切片混入证据目录）：
  outputs/security-round4-workproduct/r4-offline-extract.json   全量机器可读
  outputs/security-round4-workproduct/r4-offline-extract.txt    人工审阅切片
红线：只处理本机已落盘 bundle；不发请求；切片仅含前端公开代码，不存任何凭证值。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SURFACE_DIRS = [
    ROOT / "outputs" / "moma-api-surface-2026-11-23",
    ROOT / "outputs" / "moma-r3-surface-2026-11-24",
    ROOT / "outputs" / "moma-app-runtime-2026-11-23",
]
OUT_DIR = ROOT / "outputs" / "security-round4-workproduct"

CONTEXT = 220          # 每个命中两侧保留字符数
MAX_HITS_PER_KW = 10   # 单文件单关键词最多保留切片数
MAX_FILE_BYTES = 4_000_000

FAMILIES: dict[str, list[str]] = {
    "sms": [
        r"customer_auth", r"send_code", r"verify_code", r"sms", r"captcha",
        r"verifyCode", r"sendCode", r"phoneCode", r"resend", r"countdown",
    ],
    "share_invite": [
        r"invite/generate", r"invite/accept", r"invite_code", r"inviteCode",
        r"share_token", r"shareToken", r"/shared", r"/share", r"avatarInvite",
        r"randomUUID", r"nanoid", r"uuidv4", r"Math\.random", r"getRandomValues",
    ],
    "cas_risk": [
        r"keRiskControl", r"deviceId", r"initialize", r"authenticate",
        r"fingerprint", r"x-sign", r"X-Sign", r"sign\s*[:=]", r"riskToken",
    ],
    "ratelimit": [
        r"ratelimit", r"rate-limit", r"rate_limit", r"antispider",
        r"metric-block", r"falcon-gateway-acl", r"security_gray", r"gray",
        r"429", r"concurrency",
    ],
    "xff_ip": [
        r"x-forwarded-for", r"x-real-ip", r"x-client-ip", r"clientIp",
        r"client_ip", r"remoteAddr",
    ],
    "numeric_id": [
        r"house_id", r"\bpid\b", r"noteId", r"fileId", r"sessionId",
        r"userId", r"customerId", r"parseInt",
    ],
}

# 文件名 -> 简短别名，报告里更易读
ALIASES = {
    "moma-copy-index.js": "copy-app-bundle",
    "moma-main-index.js": "moma-pc-main",
    "wandou-index.js": "wandou-pc-bundle",
    "ship-moma-Ba78WQDh.js": "ship-app-main(2.4MB)",
    "ship-index-sC9Sp2aO.js": "ship-app-index",
    "ship-moma-supabase-Di5YY3Tf.js": "ship-supabase",
    "ship-keRiskControl.js": "keRiskControl-sdk(314KB)",
    "ship-ai-security-sdk.umd.js": "ai-security-sdk",
    "ship-dig-tracker.min.a19db921.js": "dig-tracker",
    "ship-moma-sdk-prod.min.9020871f.js": "moma-sdk-prod",
    "expert-main-D-ORC4OS.js": "expert-main",
    "expert-index-Cb136QvW.js": "expert-index",
}


def iter_sources() -> list[Path]:
    files: list[Path] = []
    for d in SURFACE_DIRS:
        if not d.exists():
            continue
        for p in d.rglob("*"):
            if p.suffix in (".js", ".html", ".txt") and p.stat().st_size <= MAX_FILE_BYTES:
                files.append(p)
    return sorted(set(files))


def family_for(pattern: str) -> str:
    for fam, kws in FAMILIES.items():
        if pattern in kws:
            return fam
    return "other"


def main() -> None:
    report: dict[str, object] = {"meta": {"mode": "r4_offline_extract", "network_requests": 0,
                                          "context_chars": CONTEXT}, "files": [], "hits": {}}
    text_lines: list[str] = []
    total_hits = 0
    for path in iter_sources():
        raw = path.read_text(encoding="utf-8", errors="replace")
        rel = str(path.relative_to(ROOT))
        fmeta = {"path": rel, "alias": ALIASES.get(path.name, path.name),
                 "bytes": path.stat().st_size, "sha_note": "local bundle only"}
        report["files"].append(fmeta)
        file_hits = 0
        for fam, patterns in FAMILIES.items():
            for pat in patterns:
                rx = re.compile(pat, re.IGNORECASE)
                seen_spans: list[tuple[int, int]] = []
                n = 0
                for m in rx.finditer(raw):
                    if n >= MAX_HITS_PER_KW:
                        break
                    s, e = m.span()
                    # 跳过与已记录切片高度重叠的命中（压缩代码里同一邻域反复命中）
                    if any(not (e < a or s > b) for a, b in seen_spans):
                        continue
                    seen_spans.append((max(0, s - CONTEXT), min(len(raw), e + CONTEXT)))
                    lo, hi = seen_spans[-1]
                    snippet = raw[lo:hi].replace("\n", " ")
                    snippet = re.sub(r"\s+", " ", snippet)
                    report["hits"].setdefault(fam, []).append({
                        "file": fmeta["alias"], "pattern": pat,
                        "match": m.group(0)[:64], "offset": s, "snippet": snippet,
                    })
                    text_lines.append(
                        f"[{fam}] {fmeta['alias']} :: /{pat}/ @{s}\n    ...{snippet}...\n")
                    n += 1
                    file_hits += 1
                    total_hits += 1
        fmeta["hit_count"] = file_hits
    report["meta"]["total_hits"] = total_hits
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "r4-offline-extract.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    header = (f"# r4 offline extract — {total_hits} slices from {len(report['files'])} files\n"
              f"# 0 network requests; context={CONTEXT} chars; max {MAX_HITS_PER_KW} hits/kw/file\n\n")
    (OUT_DIR / "r4-offline-extract.txt").write_text(header + "\n".join(text_lines), encoding="utf-8")
    print(json.dumps({"files": len(report["files"]), "total_hits": total_hits,
                      "by_family": {k: len(v) for k, v in report["hits"].items()},
                      "out_dir": str(OUT_DIR)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
