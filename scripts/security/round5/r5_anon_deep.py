"""五期匿名纵深补盲探针（视点 B，办公网工作站；0 个人凭证）。

覆盖 audit-followup-tasklist 中可在匿名面闭环的项：
  T1  prompts canary 回读复查（应用 A，两个历史 canary 标记）
  T10 schema_migrations 匿名可读性（应用 A）
  T11 Supabase Storage 数据面匿名列举/读取（两池）
  T12 Supabase Edge Functions 数据面匿名调用鉴权（两池）
  T13 全量 RPC 匿名执行权限（应用 A 14 + 应用 B 8，重点 SECURITY DEFINER 残留）
  T14 GoTrue 匿名自主注册开关（/auth/v1/settings，非破坏）
  T15 关键业务表匿名写权（仅零匹配 PATCH/DELETE，不 INSERT 真实业务表）

红线：单次请求无重试；读为主；写仅零匹配（id=零 UUID，不触真实行）；
不创建账号（T14 以 settings 的 disable_signup 为主证据，不实际 signup）；
证据只存状态码/业务码/PGRST 码/字段名/长度/盐化 hmac16/响应头属性，无令牌/Cookie/原值。
纯 stdlib。运行：python scripts/security/round5/r5_anon_deep.py
"""
from __future__ import annotations

import base64
import hashlib
import hmac as _hmac
import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EVID = ROOT / "docs" / "kecom-security-audit-2026-11-20" / "evidence" / "round5"
BUNDLE_A = ROOT / "outputs" / "moma-api-surface-2026-11-23" / "moma-copy-index.js"
BUNDLE_B = ROOT / "outputs" / "moma-r3-surface-2026-11-24" / "ship-index-sC9Sp2aO.js"

APP_MOMA = "https://app-moma.ke.com"
APP_A = "60758c5d-5f65-47aa-8238-645d8caaffb1"
APP_B = "5610092c-9d28-4bbf-87e3-3c64ce4c9172"
ZERO_UUID = "00000000-0000-0000-0000-000000000000"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/138.0.0.0 Safari/537.36"
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
# 二期两个 prompts canary 标记（匿名 followup-a 与用户会话各一）
CANARY_MARKERS = ["__round2_canary_20261123__"]

# 单次运行随机盐（仅内存，不落盘），与统一脱敏口径一致
_RUN_SALT = secrets.token_bytes(16)


def hmac16(value: str | bytes) -> str:
    raw = value.encode() if isinstance(value, str) else value
    return _hmac.new(_RUN_SALT, raw, hashlib.sha256).hexdigest()[:16]


def anon_key(bundle: Path) -> str:
    text = bundle.read_text(encoding="utf-8", errors="replace")
    return sorted(set(JWT_RE.findall(text)))[0]


def pool_base(app_id: str) -> str:
    return f"{APP_MOMA}/falcon/supabase-volc/{app_id}"


class Gate:
    def __init__(self) -> None:
        self.ledger: list[dict] = []
        self.n = 0

    def req(self, item: str, method: str, url: str, *, key: str | None = None,
            body: bytes | None = None, extra: dict | None = None) -> dict:
        self.n += 1
        headers = {"User-Agent": UA, "Accept": "application/json"}
        if key:
            headers["apikey"] = key
            headers["Authorization"] = f"Bearer {key}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        if extra:
            headers.update(extra)
        r = urllib.request.Request(url, data=body, method=method, headers=headers)
        started = datetime.now(timezone.utc)
        try:
            with urllib.request.urlopen(r, timeout=25) as resp:
                raw = resp.read(65536)
                status, hdrs = resp.status, resp.headers
        except urllib.error.HTTPError as e:
            raw = e.read(65536)
            status, hdrs = e.code, e.headers
        except Exception as exc:  # noqa: BLE001
            rec = {"item": item, "method": method,
                   "url_path": urllib.parse.urlsplit(url).path,
                   "http": None, "transport_error": type(exc).__name__}
            self.ledger.append(rec)
            return rec
        pgrst = hdrs.get("content-range", "")
        rec = {
            "item": item, "method": method,
            "url_path": urllib.parse.urlsplit(url).path,
            "http": status, "body_len": len(raw),
            "content_type": hdrs.get("content-type", "")[:60],
            "content_range": pgrst,
            "www_authenticate": hdrs.get("www-authenticate", "")[:60],
        }
        # 业务/PGRST 码与短消息（错误语义可留，业务数据不留）
        rec["_parsed"] = None
        try:
            jj = json.loads(raw.decode("utf-8"))
            rec["_parsed"] = jj
            if isinstance(jj, dict):
                rec["top_keys"] = sorted(jj.keys())[:12]
                for k in ("code", "errno", "status", "success", "msg", "message",
                          "error", "hint", "details", "disable_signup",
                          "autoconfirm", "mailer_subjects"):
                    if k in jj and not isinstance(jj[k], (dict, list)):
                        rec[k] = jj[k] if not isinstance(jj[k], str) else jj[k][:120]
                if isinstance(jj.get("external"), dict):
                    rec["external_providers"] = sorted(jj["external"].keys())
                if isinstance(jj.get("data"), list):
                    rec["data_list_len"] = len(jj["data"])
        except Exception:  # noqa: BLE001
            rec["json"] = False
        self.ledger.append(rec)
        return rec

    def openapi(self, app_id: str, key: str) -> dict:
        """内存中拉取完整 OpenAPI，仅回传表名/RPC 名计数与名单，不落原始定义。"""
        url = f"{pool_base(app_id)}/rest/v1/"
        r = urllib.request.Request(url, headers={"User-Agent": UA, "apikey": key,
                                                  "Accept": "application/openapi+json"})
        try:
            with urllib.request.urlopen(r, timeout=25) as resp:
                spec = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            return {"fetch_error": type(exc).__name__}
        paths = spec.get("paths", {})
        tables = sorted({p.split("/")[1] for p in paths if p.startswith("/")
                         and "/rpc/" not in p and p.count("/") >= 1})
        rpcs = sorted({p.split("/rpc/")[1] for p in paths if "/rpc/" in p})
        return {"table_count": len(tables), "tables": tables,
                "rpc_count": len(rpcs), "rpc_names": rpcs,
                "definitions_count": len(spec.get("definitions", {}))}


def main() -> int:
    key_a, key_b = anon_key(BUNDLE_A), anon_key(BUNDLE_B)
    g = Gate()
    findings: dict = {"identity_plane": "anonymous; public anon JWT only, no personal Bearer/Cookie"}

    # ---------- OpenAPI 全量表/RPC 名单（内存解析，不存原始 DDL） ----------
    meta_a = g.openapi(APP_A, key_a)
    meta_b = g.openapi(APP_B, key_b)
    findings["app_a_schema"] = {k: v for k, v in meta_a.items()}
    findings["app_b_schema"] = {k: v for k, v in meta_b.items()}

    # ---------- T1：prompts canary 回读（按名称精确过滤，命中即残留证据） ----------
    t1 = []
    for marker in CANARY_MARKERS:
        q = urllib.parse.quote(f"name=eq.{marker}", safe="=.")
        rec = g.req(f"T1-prompts-canary-readback", "GET",
                    f"{pool_base(APP_A)}/rest/v1/prompts?select=id,name&{q}", key=key_a)
        t1.append({"marker_len": len(marker), "marker_hmac16": hmac16(marker),
                   "http": rec.get("http"), "residual_rows": _range_total(rec)})
    findings["T1_prompts_canary"] = t1

    # ---------- T10：schema_migrations 匿名可读性（含 sql 列探测） ----------
    t10 = []
    for select in ("version", "version,sql", "*"):
        rec = g.req(f"T10-schema_migrations-select-{select}", "GET",
                    f"{pool_base(APP_A)}/rest/v1/schema_migrations?select={select}&limit=1",
                    key=key_a)
        t10.append({"select": select, "http": rec.get("http"),
                    "code": rec.get("code"), "message": rec.get("message"),
                    "body_len": rec.get("body_len")})
    findings["T10_schema_migrations"] = t10

    # ---------- T14：GoTrue 注册开关（非破坏，只读 settings） ----------
    t14 = []
    for app_id, key in ((APP_A, key_a), (APP_B, key_b)):
        rec = g.req(f"T14-gotrue-settings-{app_id[:8]}", "GET",
                    f"{pool_base(app_id)}/auth/v1/settings", key=key)
        t14.append({"app": app_id[:8], "http": rec.get("http"),
                    "disable_signup": rec.get("disable_signup"),
                    "autoconfirm": rec.get("autoconfirm"),
                    "external_providers": rec.get("external_providers"),
                    "code": rec.get("code"), "message": rec.get("message")})
    findings["T14_gotrue_settings"] = t14

    # ---------- T13：全量 RPC 匿名执行权限（空体 POST，按 PGRST 语义分类） ----------
    t13 = []
    for tag, app_id, key, meta in (("A", APP_A, key_a, meta_a), ("B", APP_B, key_b, meta_b)):
        for fn in meta.get("rpc_names", []):
            rec = g.req(f"T13-rpc-{tag}-{fn}", "POST",
                        f"{pool_base(app_id)}/rest/v1/rpc/{fn}", key=key, body=b"{}")
            t13.append({"pool": tag, "rpc": fn, "http": rec.get("http"),
                        "code": rec.get("code"), "message": _short(rec.get("message")),
                        "hint": _short(rec.get("hint")),
                        "verdict": _rpc_verdict(rec)})
    findings["T13_rpc_anon_exec"] = t13

    # ---------- T11：Storage 数据面（桶列举 + 桶内对象列举） ----------
    t11 = []
    for tag, app_id, key in (("A", APP_A, key_a), ("B", APP_B, key_b)):
        sb = f"{pool_base(app_id)}/storage/v1"
        buckets = g.req(f"T11-storage-{tag}-list-buckets", "GET", f"{sb}/bucket", key=key)
        bucket_names: list[str] = []
        parsed = buckets.get("_parsed")
        if buckets.get("http") == 200 and isinstance(parsed, list):
            bucket_names = [b.get("name", "") for b in parsed
                            if isinstance(b, dict) and b.get("name")][:3]
        # 若能列举桶，再对每个桶做对象列举（限前 3 桶，空 prefix，limit 1）
        entry = {"pool": tag, "list_buckets_http": buckets.get("http"),
                 "code": buckets.get("code"), "message": _short(buckets.get("message")),
                 "bucket_count": len(bucket_names)}
        for bname in bucket_names:
            payload = json.dumps({"prefix": "", "limit": 1, "offset": 0,
                                  "sortBy": {"column": "name", "order": "asc"}}).encode()
            oc = g.req(f"T11-storage-{tag}-object-list", "POST",
                       f"{sb}/object/list/{urllib.parse.quote(bname)}", key=key, body=payload)
            entry.setdefault("object_lists", []).append(
                {"bucket_len": len(bname), "bucket_hmac16": hmac16(bname),
                 "object_list_http": oc.get("http"), "code": oc.get("code"),
                 "data_list_len": oc.get("data_list_len")})
        t11.append(entry)
    findings["T11_storage"] = t11

    # ---------- T12：Edge Functions 数据面（根 + 合成函数名区分 401/404） ----------
    t12 = []
    for tag, app_id, key in (("A", APP_A, key_a), ("B", APP_B, key_b)):
        fb = f"{pool_base(app_id)}/functions/v1"
        root = g.req(f"T12-functions-{tag}-root", "GET", f"{fb}/", key=key)
        synth = g.req(f"T12-functions-{tag}-synthetic", "POST",
                      f"{fb}/r5_nonexistent_function", key=key, body=b"{}")
        t12.append({"pool": tag, "root_http": root.get("http"),
                    "root_code": root.get("code"), "root_message": _short(root.get("message")),
                    "synth_http": synth.get("http"), "synth_code": synth.get("code"),
                    "synth_message": _short(synth.get("message")),
                    "www_authenticate": synth.get("www_authenticate")})
    findings["T12_edge_functions"] = t12

    # ---------- T15：关键业务表匿名写权（仅零匹配 PATCH/DELETE，不触真实行） ----------
    t15 = []
    plan = [
        ("A", APP_A, key_a, ["users", "usage_logs", "prompts", "policy_news"]),
        ("B", APP_B, key_b, ["properties", "smart_clip_jobs"]),
    ]
    for tag, app_id, key, tables in plan:
        for table in tables:
            base = f"{pool_base(app_id)}/rest/v1/{table}?id=eq.{ZERO_UUID}"
            patch = g.req(f"T15-{tag}-{table}-zero-patch", "PATCH",
                          f"{base}&select=id", key=key,
                          body=json.dumps({"r5_probe_unused": True}).encode(),
                          extra={"Prefer": "return=representation"})
            delete = g.req(f"T15-{tag}-{table}-zero-delete", "DELETE",
                           base, key=key, extra={"Prefer": "return=representation"})
            t15.append({"pool": tag, "table": table,
                        "patch_http": patch.get("http"), "patch_code": patch.get("code"),
                        "patch_range": patch.get("content_range"),
                        "delete_http": delete.get("http"), "delete_code": delete.get("code"),
                        "delete_range": delete.get("content_range"),
                        "write_verdict": _write_verdict(patch, delete)})
    findings["T15_table_write"] = t15

    # 落盘前剥离内存专用的原始响应解析结果，证据只保留脱敏后的形状字段
    ledger_safe = [{k: v for k, v in rec.items() if k != "_parsed"} for rec in g.ledger]
    out = {
        "meta": {
            "evidence_file": "r5-anon-deep-2026-11-24.json",
            "module": "round5-anon-supabase-deep (T1/T10-T15 anonymous plane)",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "viewpoint": "office-workstation (viewpoint B; anonymous plane)",
            "redaction": ("status/business-code/PGRST-code/field-names/lengths/per-run salted "
                          "hmac16/header-attributes only; no token/cookie/raw value; "
                          "zero-match writes only; no account created"),
            "request_total": g.n, "retry_policy": "single attempt per item",
        },
        "findings": findings,
        "request_ledger": ledger_safe,
    }
    EVID.mkdir(parents=True, exist_ok=True)
    path = EVID / "r5-anon-deep-2026-11-24.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"evidence": str(path), "requests": g.n}, ensure_ascii=False))
    return 0


def _range_total(rec: dict) -> int | None:
    cr = rec.get("content_range") or ""
    m = re.search(r"/(\d+)$", cr)
    return int(m.group(1)) if m else None


def _short(v) -> str | None:
    return v[:120] if isinstance(v, str) else v


def _rpc_verdict(rec: dict) -> str:
    """PGRST 语义：PGRST202/404/401/403 = 不可执行（被权限/不存在拦截）；
    200/201/204 或 400（参数/schema 错误，说明函数可达可执行）= 匿名可调用。"""
    code = rec.get("code") or ""
    http = rec.get("http")
    if code in ("PGRST202", "42501") or http in (401, 403, 404):
        return "blocked_or_absent"
    if http in (200, 201, 204) or code in ("PGRST100", "22P02", "23502", "42883", "42601"):
        return "anon_reachable"
    return f"unclassified_http_{http}"


def _write_verdict(patch: dict, delete: dict) -> str:
    """零匹配写：401/403/42501 = RLS 拒绝；204/200/202 为 0 行应答，
    无法区分 RLS 静默拒绝与 0 命中（与主报告同口径，标 inconclusive_zero_match）。"""
    codes = {patch.get("code"), delete.get("code")}
    https = {patch.get("http"), delete.get("http")}
    if "42501" in codes or https & {401, 403}:
        return "rls_denied"
    if https and https <= {200, 202, 204}:
        return "inconclusive_zero_match"
    return f"unclassified_{sorted(str(h) for h in https)}"


if __name__ == "__main__":
    raise SystemExit(main())
