"""Stateless OpenAI-compatible text transport and provider token accounting."""

import json
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


ZERO = Decimal(0)
MILLION = Decimal(1000000)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def keyring(config):
    values = {}
    names = {provider["api_key_env"] for provider in config["providers"].values()}
    local = Path(".env")
    if local.is_file():
        for line in local.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() in names:
                values[name.strip()] = value.strip().strip("'\x22")
    return {name: os.environ.get(name) or values.get(name, "") for name in names}


def redact(value, secrets=()):
    if isinstance(value, str):
        for secret in sorted(filter(None, secrets), key=len, reverse=True):
            value = value.replace(secret, "[已脱敏]")
        return re.sub(r"(?i)\b(?:bearer +[a-z0-9_.-]{8,}|sk-[a-z0-9_-]{12,})", "[已脱敏]", value)
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, dict):
        return {redact(k, secrets): redact(v, secrets) for k, v in value.items()}
    return value


def get_model(config, name):
    profile = config["models"][name]
    return config["providers"][profile["provider"]], profile


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def request_json(provider, key, path, timeout=20, body=None, *, max_response_bytes=2_000_000):
    from .profiles import check_endpoint

    base = provider["base_url"].rstrip("/")
    local = check_endpoint(base)
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("API 路径需要站内地址")
    data = None if body is None else encode(body).encode("utf-8")
    request = Request(base + path, data=data, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json",
        # 部分中转站前的 Cloudflare 按请求特征拦截 Python 默认 UA。
        "User-Agent": USER_AGENT,
    })
    start = time.monotonic()
    try:
        proxy = provider.get("proxy")
        if local:
            handlers = [NoRedirect(), ProxyHandler({})]
        elif proxy:
            handlers = [NoRedirect(), ProxyHandler({"http": proxy, "https": proxy})]
        else:
            handlers = [NoRedirect()]
        with build_opener(*handlers).open(request, timeout=timeout) as response:
            raw = response.read(max_response_bytes + 1)
            status = response.status
        if len(raw) > max_response_bytes:
            return {"status": status, "error": f"响应超过 {max_response_bytes // 1_000_000} MB", "seconds": time.monotonic() - start}
        payload = json.loads(raw)
        result = {"status": status, "body": payload}
    except HTTPError as exc:
        try:
            raw = exc.read(8192).decode("utf-8", errors="replace")
        finally:
            exc.close()
        result = {"status": exc.code, "error": redact(raw, [key]),
                  "retry_after": exc.headers.get("Retry-After")}
    except (OSError, URLError, ValueError) as exc:
        result = {"status": None, "error": redact(f"{type(exc).__name__}: {exc}", [key])}
        if isinstance(exc, TimeoutError) or isinstance(exc, URLError) and isinstance(exc.reason, TimeoutError):
            result["error_code"] = "timeout"
    return {**result, "seconds": round(time.monotonic() - start, 4)}


def chat_body(provider, model, messages, structured, max_output):
    options = {**provider.get("options", {}), **model.get("options", {})}
    output_field = model.get("output_limit_field", provider.get("output_limit_field", "max_tokens"))
    body = {
        **options, "model": model["model_id"], "messages": messages,
        output_field: min(max_output, model["max_output"]), "stream": False,
    }
    if structured and "json_object" in model["capabilities"]:
        body["response_format"] = {"type": "json_object"}
    return body


def usage_of(raw):
    if not isinstance(raw, dict):
        raw = {}

    def integer(obj, name):
        value = obj.get(name) if isinstance(obj, dict) else None
        return value if type(value) is int and value >= 0 else None

    total_in = integer(raw, "prompt_tokens")
    cached = integer(raw, "prompt_cache_hit_tokens")
    cached = cached if cached is not None else integer(raw.get("prompt_tokens_details"), "cached_tokens")
    miss = integer(raw, "prompt_cache_miss_tokens")
    if total_in is not None and cached is not None and cached <= total_in and miss is None:
        miss = total_in - cached
    return {
        "input": total_in,
        "output": integer(raw, "completion_tokens"),
        "hit": cached,
        "miss": miss,
        "reasoning": integer(raw.get("completion_tokens_details"), "reasoning_tokens"),
    }


def unit_rates(profile, input_tokens):
    for limit, base, output, cached in profile["tiers"]:
        if input_tokens <= limit:
            return tuple(Decimal(str(rate)) if rate is not None else None
                         for rate in (base, output, cached))
    raise ValueError("输入超过 profile 已配置的价格档位")


def max_cost(profile, input_tokens, output_tokens):
    base, output, _ = unit_rates(profile, input_tokens)
    return (base * input_tokens + output * output_tokens) / MILLION


def settle(profile, usage, timestamps):
    """Return a tariff amount or a conservative upper bound when a field is absent."""
    n, o, hit, miss = (usage[field] for field in ("input", "output", "hit", "miss"))
    if n is None or o is None:
        return None, "usage 缺失"
    try:
        base, output, cached = unit_rates(profile, n)
    except ValueError:
        return None, "价格档位缺失"
    certainty = "按返回用量和公开价计算"
    if hit is None or miss is None or hit + miss != n or (hit and cached is None):
        hit, miss = 0, n
        certainty = "缓存字段或缓存价缺失，按未命中上界"
    amount = (base * miss + (cached or ZERO) * hit + output * o) / MILLION
    if profile.get("tariff") == "deepseek_cny":
        dates = [datetime.fromisoformat(t).astimezone(timezone.utc) for t in timestamps]
        peak_possible = any(dt.weekday() < 5 and (1 <= dt.hour < 4 or 6 <= dt.hour < 10)
                            for dt in dates)
        if peak_possible:
            certainty += "；按高峰上界，节假日/计费时点以账单为准"
        else:
            amount /= 2
    return amount, certainty


class OpenAICompatibleProvider:
    def complete(self, provider, key, body, timeout):
        return request_json(provider, key, "/chat/completions", timeout, body)
