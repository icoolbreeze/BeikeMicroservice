"""三期前置：抓取第二个同域托管应用 /shipinshengcheng 的外壳与 bundle。

只保存：HTML/JS 工件（与 round2 同口径，前端公开发布物）+ 结构/形状级证据；
JWT 仅落 claim 形状与盐化 hmac16 指纹，不落原值。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

from ke_round3_lib import (
    APP_MOMA, EVIDENCE_DIR, EXPERT_UUID, SURFACE_DIR, VIEWPOINT,
    classify_bundle_jwts, redact_headers, run_hmac16,
)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36")


def fetch(url: str) -> tuple[int, bytes, dict[str, str]]:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers or {})


def main() -> int:
    SURFACE_DIR.mkdir(parents=True, exist_ok=True)
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    ledger: list[dict[str, object]] = []
    findings: dict[str, object] = {}

    # 1. /shipinshengcheng 外壳
    shell_url = f"{APP_MOMA}/shipinshengcheng"
    status, html_b, headers = fetch(shell_url)
    (SURFACE_DIR / "shipinshengcheng-index.html").write_bytes(html_b)
    html = html_b.decode("utf-8", "replace")
    assets = sorted(set(re.findall(r'(?:src|href)=["\']([^"\']+)["\']', html)))
    app_uuids = sorted(set(re.findall(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", html)))
    ledger.append({
        "item": "SURF-shipinshengcheng-shell", "http": status,
        "url": {"host": urllib.parse.urlsplit(shell_url).netloc,
                "path": urllib.parse.urlsplit(shell_url).path},
        "body_len": len(html_b),
        "response_headers": redact_headers(headers),
        "asset_refs": assets, "uuids_in_html": app_uuids,
    })
    findings["ship_shell"] = {"http": status, "asset_count": len(assets),
                              "assets": assets, "uuids": app_uuids,
                              "security_headers": {
                                  k: headers.get(k) for k in (
                                      "Content-Security-Policy", "X-Frame-Options",
                                      "X-Content-Type-Options", "Strict-Transport-Security",
                                      "Referrer-Policy") if headers.get(k)}}

    # 2. 下载同源 JS bundle（跳过外链）
    js_assets = [a for a in assets if a.endswith(".js") or ".js?" in a]
    bundle_summaries = []
    for asset in js_assets:
        if asset.startswith("//"):
            js_url = "https:" + asset  # 协议相对 URL，补全为同源 https
        elif asset.startswith("http"):
            js_url = asset
        else:
            js_url = urllib.parse.urljoin(shell_url + "/", asset.lstrip("/"))
        name = "ship-" + Path_safe(asset.split("/")[-1].split("?")[0])
        target = SURFACE_DIR / name
        if target.exists() and not target.read_bytes()[:16].lstrip().lower().startswith(b"<!doctype"):
            st, body, hd = 200, target.read_bytes(), {"content-type": "application/javascript"}
        else:
            st, body, hd = fetch(js_url)
        target.write_bytes(body)
        text = body.decode("utf-8", "replace")
        uuids = sorted(set(re.findall(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text)))
        jwt_shapes = classify_bundle_jwts(text)
        bundle_summaries.append({
            "asset": asset, "saved_as": name, "http": st, "body_len": len(body),
            "sha256_16": __import__("hashlib").sha256(body).hexdigest()[:16],
            "uuids": uuids, "jwt_shapes": jwt_shapes,
        })
        ledger.append({"item": f"SURF-ship-js-{name}", "http": st,
                       "url": {"host": urllib.parse.urlsplit(js_url).netloc,
                               "path": urllib.parse.urlsplit(js_url).path},
                       "body_len": len(body),
                       "response_headers": redact_headers(hd)})
    findings["ship_bundles"] = bundle_summaries

    # 3. Expert 外壳（只存形状与头，不落全文业务数据）
    ex_url = f"https://moma.ke.com/expert/{EXPERT_UUID}"
    st, body, hd = fetch(ex_url)
    (SURFACE_DIR / "expert-shell.html").write_bytes(body)
    ex_html = body.decode("utf-8", "replace")
    def cookie_shape(raw: str) -> str:
        """只保留 Cookie 属性形状，值以长度+单次运行盐化 hmac16 代替（ssid/uuid 类标识同样脱敏）。"""
        parts = [p.strip() for p in raw.split(";")]
        head = parts[0].split("=", 1)
        name = head[0]
        val = head[1] if len(head) > 1 else ""
        return (f"{name}=<COOKIE_LEN_{len(val)}_HMAC16_{run_hmac16(val)}>; "
                + "; ".join(parts[1:]))

    findings["expert_shell"] = {
        "http": st, "body_len": len(body),
        "asset_refs": sorted(set(re.findall(r'(?:src|href)=["\']([^"\']+)["\']', ex_html)))[:40],
        "security_headers": {
            **{k: hd.get(k) for k in (
                "Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options",
                "Strict-Transport-Security", "Referrer-Policy") if hd.get(k)},
            **({"Set-Cookie": cookie_shape(hd["Set-Cookie"])} if hd.get("Set-Cookie") else {}),
        },
        "contains_inline_state_marker": ("__INITIAL" in ex_html or "window.__" in ex_html),
    }
    ledger.append({"item": "SURF-expert-shell", "http": st,
                   "url": {"host": urllib.parse.urlsplit(ex_url).netloc,
                           "path": "/expert/<uuid>"},
                   "body_len": len(body), "response_headers": redact_headers(hd)})

    # 4. app-moma 根外壳安全头基线
    root_url = APP_MOMA + "/"
    st, body, hd = fetch(root_url)
    findings["app_moma_root_headers"] = {
        "http": st,
        "security_headers": {k: hd.get(k) for k in (
            "Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options",
            "Strict-Transport-Security", "Referrer-Policy", "Access-Control-Allow-Origin",
            "Vary", "Cache-Control") if hd.get(k)}}
    ledger.append({"item": "SURF-app-moma-root", "http": st,
                   "url": {"host": urllib.parse.urlsplit(root_url).netloc, "path": "/"},
                   "body_len": len(body), "response_headers": redact_headers(hd)})

    out = {
        "meta": {
            "evidence_file": "r3-surface-fetch-2026-11-24.json",
            "module": "round3-surface", "viewpoint": VIEWPOINT,
            "redaction": "shapes/hashes/headers only; JWT raw values never emitted",
            "request_total": len(ledger), "retry_policy": "single attempt",
        },
        "findings": findings, "request_ledger": ledger,
    }
    path = EVIDENCE_DIR / "r3-surface-fetch-2026-11-24.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"evidence": str(path), "requests": len(ledger),
                      "surface_dir": str(SURFACE_DIR)}, ensure_ascii=False))
    return 0


def Path_safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)


if __name__ == "__main__":
    raise SystemExit(main())
