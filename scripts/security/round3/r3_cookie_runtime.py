"""三期 P1-4：匿名访问 app-moma 各面的 Set-Cookie 属性形状（值只留长度/盐化 hmac16）。"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from ke_round3_lib import APP_MOMA, APP_B, EVIDENCE_DIR, UA, run_hmac16

VIEWPOINT = "office-workstation (viewpoint B; round3 anonymous Set-Cookie attributes)"


def cookie_shape(raw: str) -> dict[str, object]:
    head, *attrs = raw.split(";")
    name, _, val = head.partition("=")
    return {
        "name": name.strip(),
        "value_len": len(val),
        "value_hmac16": run_hmac16(val),
        "attributes": [a.strip().split("=")[0].strip() for a in attrs],
        "has_secure": any(a.strip().lower() == "secure" for a in attrs),
        "has_httponly": any(a.strip().lower() == "httponly" for a in attrs),
        "samesite": next((a.split("=", 1)[1].strip() for a in attrs
                          if a.strip().lower().startswith("samesite")), None),
        "domain": next((a.split("=", 1)[1].strip() for a in attrs
                        if a.strip().lower().startswith("domain")), None),
    }


def main() -> int:
    targets = [
        ("app-moma-root", APP_MOMA + "/"),
        ("falcon-city-list", APP_MOMA + "/falcon/city/list"),
        ("app-b-shell", APP_MOMA + "/shipinshengcheng"),
        ("app-b-postgrest-anon",
         f"{APP_MOMA}/falcon/supabase-volc/{APP_B}/rest/v1/properties?select=id&limit=1"),
    ]
    ledger = []
    for item, url in targets:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                status, headers = r.status, r.headers
                r.read(64)
        except urllib.error.HTTPError as e:
            status, headers = e.code, e.headers
            e.read(64)
        ledger.append({
            "item": item, "http": status,
            "url_path": urllib.parse.urlsplit(url).path,
            "set_cookie_shapes": [cookie_shape(c) for c in (headers.get_all("Set-Cookie") or [])],
            "csp_present": bool(headers.get("Content-Security-Policy")),
            "x_frame_options": headers.get("X-Frame-Options"),
            "x_content_type_options": headers.get("X-Content-Type-Options"),
        })
    out = {
        "meta": {
            "evidence_file": "r3-cookie-runtime-2026-11-24.json",
            "module": "round3-P14-cookie-runtime",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": VIEWPOINT,
            "redaction": "cookie attribute shapes and value length/per-run salted hmac16 only; no raw cookie value",
            "request_total": len(ledger), "retry_policy": "single attempt per item",
            "identity_plane": "anonymous; no personal Cookie sent",
        },
        "findings": {"anonymous_set_cookie": ledger},
    }
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE_DIR / "r3-cookie-runtime-2026-11-24.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"evidence": str(path), "requests": len(ledger)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
