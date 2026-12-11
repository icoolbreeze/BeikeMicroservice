"""Shared vision inference backend supporting Moma Falcon gateway and NVIDIA NIM fallback."""

from __future__ import annotations

import hashlib
import hmac as _hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from datetime import time as dt_time
from typing import Any, Callable
from zoneinfo import ZoneInfo

from app.application.archive_telemetry import record_usage

SHANGHAI = ZoneInfo("Asia/Shanghai")
_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2})$")

PROVIDER_MOMA = "moma"
PROVIDER_NIM = "nim"

MOMA_MODEL_ID = "doubao-seed-1.6-251015"
NIM_MODEL_ID = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"

DEFAULT_MOMA_AI_BASE = "https://app-moma.ke.com/falcon/ai_endpoints/v1"
DEFAULT_MOMA_APP_ID = "60758c5d-5f65-47aa-8238-645d8caaffb1"
DEFAULT_MOMA_HMAC_SECRET = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
DEFAULT_MOMA_API_KEY = "st-1234"
DEFAULT_MOMA_REQUEST_MODEL = "gpt-4-turbo"
DEFAULT_MOMA_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)

DEFAULT_NIM_API_BASE = "https://integrate.api.nvidia.com/v1/chat/completions"

MOMA_TIMEOUT_SECONDS = 30.0
NIM_TIMEOUT_SECONDS = 22.0

_RESPONSE_STATE = threading.local()


def clear_last_response_model() -> None:
    """Clear thread-local response model tracking before invoking a model caller."""
    _RESPONSE_STATE.model_id = None


def consume_last_response_model() -> str | None:
    """Return and clear the model_id reported by the most recent backend call in this thread."""
    val = getattr(_RESPONSE_STATE, "model_id", None)
    _RESPONSE_STATE.model_id = None
    return val if isinstance(val, str) and val.strip() else None


def resolve_vision_provider() -> str:
    """Resolve active vision backend: explicit VISION_PROVIDER, else NIM when NVIDIA_API_BASE is set, else Moma."""
    explicit = (os.environ.get("VISION_PROVIDER") or "").strip().lower()
    if explicit:
        if explicit in (PROVIDER_MOMA, PROVIDER_NIM):
            return explicit
        raise ValueError(f"Unsupported VISION_PROVIDER: {explicit}")
    if (os.environ.get("NVIDIA_API_BASE") or "").strip():
        return PROVIDER_NIM
    return PROVIDER_MOMA


def resolve_moma_chat_url() -> str:
    """Return full Moma chat completions endpoint URL."""
    raw = (os.environ.get("MOMA_AI_BASE") or DEFAULT_MOMA_AI_BASE).strip().rstrip("/")
    if not raw:
        raw = DEFAULT_MOMA_AI_BASE
    if raw.endswith("/chat/completions"):
        return raw
    return f"{raw}/chat/completions"


def hmac_sign(method: str, pathname: str, timestamp: int, nonce: str, secret: str) -> str:
    """Compute Moma Falcon HMAC-SHA256 request signature over METHOD + pathname + timestamp + nonce."""
    msg = f"{method.upper()}{pathname}{timestamp}{nonce}".encode("utf-8")
    return _hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def build_moma_headers(
    method: str,
    url: str,
    *,
    timestamp: int | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """Build Moma gateway signed request headers with env overrides matching shipped frontend defaults."""
    app_id = (os.environ.get("MOMA_APP_ID") or DEFAULT_MOMA_APP_ID).strip() or DEFAULT_MOMA_APP_ID
    secret = (os.environ.get("MOMA_HMAC_SECRET") or DEFAULT_MOMA_HMAC_SECRET).strip() or DEFAULT_MOMA_HMAC_SECRET
    api_key = (os.environ.get("MOMA_API_KEY") or DEFAULT_MOMA_API_KEY).strip() or DEFAULT_MOMA_API_KEY
    user_agent = (os.environ.get("MOMA_USER_AGENT") or DEFAULT_MOMA_USER_AGENT).strip() or DEFAULT_MOMA_USER_AGENT
    ts = timestamp if timestamp is not None else int(time.time())
    nc = nonce or secrets.token_hex(16)
    pathname = urllib.parse.urlsplit(url).path
    sig = hmac_sign(method, pathname, ts, nc, secret)
    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "User-Agent": user_agent,
        "X-App-Id": app_id,
        "X-Signature": sig,
        "X-Timestamp": str(ts),
        "X-Nonce": nc,
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def validate_provider_credentials(provider: str | None = None) -> str:
    """Validate required credentials for resolved vision provider and return provider name."""
    resolved = provider or resolve_vision_provider()
    if resolved == PROVIDER_NIM:
        if not (os.environ.get("NVIDIA_API_KEY") or os.environ.get("NIM_API_KEY")):
            raise ValueError("API key required (NVIDIA_API_KEY or NIM_API_KEY)")
    return resolved


def active_model_id_for(configured_model_id: str, provider: str | None = None) -> str:
    """Return effective model_id for the current provider, respecting test monkeypatches."""
    if configured_model_id != MOMA_MODEL_ID:
        return configured_model_id
    resolved = provider or resolve_vision_provider()
    return NIM_MODEL_ID if resolved == PROVIDER_NIM else MOMA_MODEL_ID


def parse_window_clock(value: str | None) -> dt_time | None:
    """Parse an HH:MM clock string, returning None if empty or invalid."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    match = _CLOCK_RE.fullmatch(raw)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    try:
        return dt_time(hour=hour, minute=minute)
    except ValueError:
        return None


def resolve_vision_window(
    window_start: str | None = None,
    window_end: str | None = None,
) -> tuple[str | None, str | None]:
    """Resolve work window bounds, falling back to VISION_WINDOW_START / VISION_WINDOW_END."""
    raw_start = window_start if window_start is not None else os.environ.get("VISION_WINDOW_START")
    raw_end = window_end if window_end is not None else os.environ.get("VISION_WINDOW_END")
    start = raw_start.strip() if isinstance(raw_start, str) and raw_start.strip() else None
    end = raw_end.strip() if isinstance(raw_end, str) and raw_end.strip() else None
    return start, end


def within_work_window(
    window_start: str | None,
    window_end: str | None,
    *,
    now: datetime | None = None,
) -> bool:
    """Return True when Asia/Shanghai local time is inside [start, end) or unrestricted."""
    start = parse_window_clock(window_start)
    end = parse_window_clock(window_end)
    if start is None or end is None:
        return True
    moment = now if now is not None else datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=SHANGHAI)
    local_time = moment.astimezone(SHANGHAI).time()
    if start <= end:
        return start <= local_time < end
    return local_time >= start or local_time < end


def parse_retry_after(headers: Any, default_sleep: float) -> float:
    """Parse HTTP Retry-After numeric or HTTP-date header bounded to [0, 120] seconds."""
    if not headers:
        return default_sleep
    retry_after = headers.get("Retry-After") if (hasattr(headers, "get") or isinstance(headers, dict)) else None
    if not retry_after:
        return default_sleep
    sleep_time = default_sleep
    try:
        sleep_time = float(retry_after)
    except Exception:
        try:
            dt = email_parsedate(retry_after)
            if dt:
                diff = (dt - datetime.now(dt.tzinfo or UTC)).total_seconds()
                if diff > 0:
                    sleep_time = diff
        except Exception:
            pass
    return max(0.0, min(120.0, sleep_time))


def email_parsedate(value: str) -> datetime | None:
    import email.utils

    return email.utils.parsedate_to_datetime(value)


def strip_markdown_json(content: str) -> str:
    """Strip optional ```json ... ``` fences from model output."""
    cleaned = str(content).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def call_vision_chat_completion(
    messages: list[dict[str, Any]],
    *,
    max_tokens: int,
    semaphore: threading.Semaphore,
    rate_lock: threading.Lock,
    get_last_request: Callable[[], float],
    set_last_request: Callable[[float], None],
    nim_model_id: str = NIM_MODEL_ID,
    nim_user_agent: str = "BeikeMicroservice-ArchiveVision/1.0",
    stop_event: threading.Event | None = None,
    min_request_interval: float = 0.0,
    telemetry: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str] | None:
    """Execute one multimodal chat completion request with 429 retry and rate limiting.

    Returns (parsed_json_dict, recorded_model_id) or None on failure/stop.
    Never logs headers, signatures, keys, or image payloads.
    """
    provider = resolve_vision_provider()

    def pause(seconds: float) -> bool:
        if stop_event is not None:
            return stop_event.wait(seconds)
        time.sleep(seconds)
        return False

    if provider == PROVIDER_NIM:
        api_key = os.environ.get("NVIDIA_API_KEY") or os.environ.get("NIM_API_KEY")
        if not api_key:
            return None
        endpoint_url = (os.environ.get("NVIDIA_API_BASE") or DEFAULT_NIM_API_BASE).strip() or DEFAULT_NIM_API_BASE
        request_model = nim_model_id
        payload: dict[str, Any] = {
            "model": request_model,
            "messages": messages,
            "chat_template_kwargs": {"enable_thinking": False},
            "max_tokens": max_tokens,
            "temperature": 0.0,
        }
        timeout = NIM_TIMEOUT_SECONDS
        fallback_model_id = nim_model_id
    else:
        endpoint_url = resolve_moma_chat_url()
        request_model = (os.environ.get("MOMA_REQUEST_MODEL") or DEFAULT_MOMA_REQUEST_MODEL).strip() or DEFAULT_MOMA_REQUEST_MODEL
        payload = {
            "model": request_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": 0.0,
        }
        timeout = MOMA_TIMEOUT_SECONDS
        fallback_model_id = MOMA_MODEL_ID

    body_bytes = json.dumps(payload).encode("utf-8")

    with semaphore:
        for attempt in range(4):
            if stop_event is not None and stop_event.is_set():
                return None
            if min_request_interval > 0:
                with rate_lock:
                    wait = max(0.0, get_last_request() + min_request_interval - time.monotonic())
                    if wait and pause(wait):
                        return None
                    set_last_request(time.monotonic())
            if provider == PROVIDER_NIM:
                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": nim_user_agent,
                }
            else:
                headers = build_moma_headers("POST", endpoint_url)
            req = urllib.request.Request(endpoint_url, data=body_bytes, headers=headers, method="POST")
            try:
                if telemetry is not None:
                    telemetry["http_attempts"] += 1
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if resp.status == 429:
                        sleep_time = parse_retry_after(resp.headers, 2.0**attempt)
                        if pause(sleep_time):
                            return None
                        continue
                    body = resp.read().decode("utf-8")
                    res_json = json.loads(body)
                    record_usage(telemetry, res_json.get("usage"))
                    choices = res_json.get("choices")
                    if not choices:
                        return None
                    choice = choices[0]
                    if choice.get("finish_reason") != "stop":
                        return None
                    message = choice.get("message", {})
                    content = message.get("content")
                    if not content:
                        return None
                    parsed = json.loads(strip_markdown_json(str(content)))
                    if not isinstance(parsed, dict):
                        return None
                    if provider == PROVIDER_MOMA:
                        resp_model = res_json.get("model")
                        recorded_model = (
                            resp_model.strip()
                            if isinstance(resp_model, str) and resp_model.strip()
                            else fallback_model_id
                        )
                    else:
                        recorded_model = fallback_model_id
                    _RESPONSE_STATE.model_id = recorded_model
                    return parsed, recorded_model
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 3:
                    sleep_time = parse_retry_after(e.headers, 2.0**attempt)
                    if pause(sleep_time):
                        return None
                    continue
                return None
            except Exception:
                if attempt < 3:
                    if pause(2.0**attempt):
                        return None
                    continue
                return None
    return None
