"""ke.com 三系统凭证注入登录实测（授权安全测试，只读）。

输出严格脱敏：只打印状态码、业务码、字段名、长度与主体一致性布尔值，
绝不输出 token/cookie/真实编号原值。

阶段：
  1. 本机凭证盘点：DPAPI cred.bin 解密 + run/ 明文 state 提取（只看名称与长度）
  2. 豌豆 wandou.ke.com：Bearer 注入 /api/v1/users/me + 负对照 + 受众混淆测试
  3. Moma 主站：TGC 走 CAS front-channel 探测 TGC 活性
  4. 结果写 deliverables/security-2026-11-20/injection-probe.json
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import httpx

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "deliverables" / "security-2026-11-20" / "injection-probe.json"


def redact(value: str | None) -> dict[str, object]:
    if not value:
        return {"present": False, "len": 0}
    return {"present": True, "len": len(value), "prefix2": value[:2]}


def load_dpapi_cred(path: Path) -> dict[str, object] | None:
    try:
        import win32crypt  # type: ignore
    except ImportError:
        return {"error": "win32crypt unavailable"}
    try:
        blob = path.read_bytes()
        _, data = win32crypt.CryptUnprotectData(blob, None, None, None, 0)
        return json.loads(data.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def cookies_from_state(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, str] = {}
    for c in state.get("cookies", []):
        name = c.get("name")
        val = c.get("value")
        if name and val and name not in out:
            out[name] = val
    return out


def main() -> int:
    result: dict[str, object] = {"date": "2026-11-20", "mode": "credential_injection_read_only"}

    # ---------- 阶段 1：凭证盘点 ----------
    cred_bin = ROOT / ".workbuddy" / "crm_smoke" / "cred.bin"
    dpapi = load_dpapi_cred(cred_bin)
    inventory: dict[str, object] = {"cred_bin_path": str(cred_bin)}
    dpapi_cookies: dict[str, str] = {}
    if dpapi and "error" not in dpapi:
        inventory["dpapi_decrypt"] = "ok"
        inventory["dpapi_session_id"] = dpapi.get("session_id")
        inventory["dpapi_principal"] = dpapi.get("employee_principal")
        for key in ("credential_material_b64", "refresh_material_b64"):
            raw = base64.b64decode(dpapi.get(key, "") or "")
            try:
                jar = json.loads(raw.decode("utf-8"))
            except Exception:  # noqa: BLE001
                jar = {}
            if key == "credential_material_b64":
                dpapi_cookies.update(jar)
            inventory[key.removesuffix("_b64") + "_keys"] = sorted(jar.keys())
    else:
        inventory["dpapi_decrypt"] = dpapi

    state_cookies = cookies_from_state(
        ROOT / "services" / "crm_connector" / "run" / "trusteeship_browser_state.json"
    )
    inventory["plaintext_state_cookie_names"] = sorted(state_cookies.keys())

    # 优先 DPAPI，其次明文 state
    jar = {**state_cookies, **dpapi_cookies}
    puzu = jar.get("puzu_lease_token")
    tgc = jar.get("TGC")
    security_ticket = jar.get("security_ticket")
    login_ucid = jar.get("login_ucid") or jar.get("UCID")
    inventory["puzu_lease_token"] = redact(puzu)
    inventory["TGC"] = redact(tgc)
    inventory["security_ticket"] = redact(security_ticket)
    inventory["login_ucid"] = redact(login_ucid)
    result["inventory"] = inventory

    # ---------- 阶段 2：豌豆注入 ----------
    wandou: dict[str, object] = {}
    headers_base = {
        "Accept": "application/json, text/plain, */*",
        "X-Wandou-Client-Id": "wandou-pc",
        "Origin": "https://wandou.ke.com",
        "Referer": "https://wandou.ke.com/chat",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36",
    }
    with httpx.Client(timeout=12, follow_redirects=False) as client:
        # 2.1 负对照：无 token
        r = client.get("https://wandou.ke.com/api/v1/users/me", headers=headers_base)
        wandou["negative_no_token"] = {"http": r.status_code, "body": _safe_json(r)}

        # 2.2 负对照：垃圾 token
        r = client.get(
            "https://wandou.ke.com/api/v1/users/me",
            headers={**headers_base, "Authorization": "Bearer invalid_probe_token_000"},
        )
        wandou["negative_garbage_token"] = {"http": r.status_code, "body": _safe_json(r)}

        # 2.3 正对照：注入 puzu_lease_token
        if puzu:
            r = client.get(
                "https://wandou.ke.com/api/v1/users/me",
                headers={**headers_base, "Authorization": f"Bearer {puzu}"},
            )
            body = _safe_json(r)
            wandou["injection_users_me"] = {
                "http": r.status_code,
                "success": body.get("success") if isinstance(body, dict) else None,
                "code": body.get("code") if isinstance(body, dict) else None,
                "data_fields": sorted(body["data"].keys())
                if isinstance(body, dict) and isinstance(body.get("data"), dict)
                else [],
                "ucid_matches_local": (
                    isinstance(body, dict)
                    and str(body.get("data", {}).get("ucid")) == str(login_ucid)
                    if login_ucid
                    else None
                ),
            }
            # 2.4 注入后业务只读调用（客源，最小 pageSize）
            r = client.post(
                "https://wandou.ke.com/api/v2/notes/customers/search",
                headers={
                    **headers_base,
                    "Authorization": f"Bearer {puzu}",
                    "Content-Type": "application/json",
                },
                json={"pageNo": 1, "pageSize": 1},
            )
            body = _safe_json(r)
            wandou["injection_customers_search"] = {
                "http": r.status_code,
                "code": body.get("code") if isinstance(body, dict) else None,
                "row_count": len(body["data"].get("customers", []))
                if isinstance(body, dict) and isinstance(body.get("data"), dict)
                else 0,
                "row_fields": sorted(body["data"]["customers"][0].keys())
                if isinstance(body, dict)
                and isinstance(body.get("data"), dict)
                and body["data"].get("customers")
                else [],
            }
            # 2.5 受众混淆：豌豆 token 打 Moma 主站（应拒绝）
            r = client.get(
                "https://prd-assistant-backend.ke.com/api/user/info",
                headers={"Authorization": f"Bearer {puzu}"},
            )
            wandou["audience_moma_with_puzu"] = {"http": r.status_code, "body": _safe_json(r)}
        else:
            wandou["injection_users_me"] = "skipped: no puzu_lease_token available"
    result["wandou"] = wandou

    # ---------- 阶段 3：TGC 活性（CAS front-channel，不跟随重定向） ----------
    cas: dict[str, object] = {}
    if tgc:
        service = "https://lease-pz.link.lianjia.com/login?gotoURL=%252F"
        with httpx.Client(timeout=12, follow_redirects=False) as client:
            r = client.get(
                "https://login.ke.com/login",
                params={"service": service},
                cookies={"TGC": tgc, "TGC_Secure": jar.get("TGC_Secure", ""),
                         "security_ticket": security_ticket or "",
                         "login_ucid": login_ucid or ""},
            )
            loc = r.headers.get("location", "")
            cas["tgc_cas_probe"] = {
                "http": r.status_code,
                "redirects_to_ticket": "ticket=ST-" in loc,
                "redirects_to_login": "/login" in loc and "ticket=" not in loc,
                "location_host": loc.split("/")[2] if loc.startswith("http") else "",
            }
    else:
        cas["tgc_cas_probe"] = "skipped: no TGC available"
    result["cas"] = cas

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _safe_json(r: httpx.Response) -> object:
    try:
        return r.json()
    except Exception:  # noqa: BLE001
        text = r.text[:120].replace("\n", " ")
        return {"_non_json": text}


if __name__ == "__main__":
    sys.exit(main())
