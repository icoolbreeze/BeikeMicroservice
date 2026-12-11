"""令牌形态分类（结构解析，不输出令牌值/签名；仅长度、分段、header 键名、exp/aud 存在性）。"""
import base64
import json
import re

STORE = "/var/lib/crm-connector/credential_store.bin"


def b64url_decode(seg: str) -> bytes:
    pad = "=" * (-len(seg) % 4)
    return base64.urlsafe_b64decode(seg + pad)


def classify(name: str, value: str) -> dict:
    out = {"len": len(value), "prefix": value[:2]}
    segments = value.split(".")
    out["dot_segments"] = len(segments)
    # JWT = 3 段 base64url
    looks_jwt = len(segments) == 3 and all(
        re.fullmatch(r"[A-Za-z0-9_\-]+", s or "x") for s in segments)
    out["jwt_shaped"] = looks_jwt
    if looks_jwt:
        try:
            header = json.loads(b64url_decode(segments[0]))
            payload = json.loads(b64url_decode(segments[1]))
            out["jwt_header_keys"] = sorted(header.keys())
            out["jwt_payload_keys"] = sorted(payload.keys())
            out["has_exp"] = "exp" in payload
            out["has_aud"] = "aud" in payload
            out["has_iss"] = "iss" in payload
            out["alg"] = header.get("alg")
            out["typ"] = header.get("typ")
        except Exception as e:  # noqa: BLE001
            out["jwt_decode_error"] = type(e).__name__
    else:
        # 不透明票特征：字符集与均匀性，不回原值
        charset = set(value)
        out["charset_size"] = len(charset)
        out["charset_classes"] = sorted({
            ("lower" if c.islower() else "upper" if c.isupper()
             else "digit" if c.isdigit() else "other") for c in charset})
        # 与 base64 字母表的重合度
        b64set = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=-_")
        out["within_base64_alphabet"] = charset <= b64set
    return out


d = json.load(open(STORE))
material = json.loads(base64.b64decode(d["credential_material_b64"]))
refresh = json.loads(base64.b64decode(d["refresh_material_b64"]))
result = {}
for group, jar in (("material", material), ("refresh", refresh)):
    result[group] = {}
    for name, val in jar.items():
        if not isinstance(val, str) or len(val) < 8:
            continue
        # 只分析令牌类命名，跳过纯标识/会话 id
        if re.search(r"token|TGC|secret|JSESSION|csrf|ssid|uuid", name, re.I):
            result[group][name] = classify(name, val)
print(json.dumps(result, ensure_ascii=False, indent=1))
