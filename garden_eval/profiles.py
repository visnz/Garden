"""Provider/model configuration contract for the CLI and a future admin panel."""

import math
import re
from datetime import date
from urllib.parse import urlsplit

from .api import read_json


ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
PROFILE_ID = re.compile(r"[a-z][a-z0-9_-]*")
OPTIONS = {"thinking", "enable_thinking", "temperature", "top_p", "seed"}
OUTPUT_FIELDS = {"max_tokens", "max_completion_tokens"}


def check_endpoint(url):
    u = urlsplit(url)
    if u.port == 0 or any(c.isspace() for c in url):
        raise ValueError("API 地址的端口或空白无效")
    loopback = u.hostname in {"127.0.0.1", "::1", "localhost"}
    if not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError("API 地址缺失或含用户名、凭据、查询或片段")
    if u.scheme != "https" and not (u.scheme == "http" and loopback):
        raise ValueError("API 地址需要 HTTPS，HTTP 仅支持本机回环地址")
    return loopback


def number(n):
    return type(n) in (int, float) and math.isfinite(n)


def load_profiles(path):
    return validate_profiles(read_json(path))


def safe_options(profile, name):
    options = profile.get("options", {})
    if not isinstance(options, dict) or options.keys() - OPTIONS:
        raise ValueError(f"{name} 含不支持的请求参数")
    output_field = profile.get("output_limit_field", "max_tokens")
    if type(output_field) is not str or output_field not in OUTPUT_FIELDS:
        raise ValueError(f"{name} 的输出限额字段不受支持")
    thinking = options.get("thinking")
    if thinking is not None and (not isinstance(thinking, dict) or thinking.keys() != {"type"}
                                 or thinking["type"] not in ("enabled", "disabled")):
        raise ValueError(f"{name} 的 thinking 参数不符合契约")
    if "enable_thinking" in options and type(options["enable_thinking"]) is not bool:
        raise ValueError(f"{name} 的 enable_thinking 必须是布尔值")
    if "seed" in options and type(options["seed"]) is not int:
        raise ValueError(f"{name} 的 seed 必须是整数")
    for k, limit in (("temperature", 2), ("top_p", 1)):
        if k in options and (not number(options[k]) or not 0 <= options[k] <= limit):
            raise ValueError(f"{name} 的 {k} 超范围")


def validate_profiles(config, *, require_prices=True):
    if not isinstance(config, dict) or config.keys() != {"providers", "models"}:
        raise ValueError("配置根段需包含 providers 和 models")
    providers, models = config["providers"], config["models"]
    if not isinstance(providers, dict) or not isinstance(models, dict) or not providers or not models:
        raise ValueError("至少配置一个供应商和模型")
    for name, profile in providers.items():
        keys = {"base_url", "region", "api_key_env", "models_path", "options", "output_limit_field", "label",
                "prompt_review"}
        if not PROFILE_ID.fullmatch(name) or not isinstance(profile, dict) or profile.keys() - keys:
            raise ValueError("供应商 ID 或配置字段不符合契约")
        if "prompt_review" in profile and type(profile["prompt_review"]) is not bool:
            raise ValueError("提示词审查开关需要是布尔值")
        if any(not isinstance(profile.get(k), str) or not profile[k] for k in ("base_url", "region", "api_key_env")):
            raise ValueError(f"{name} 缺少地址、地域或密钥环境变量名")
        check_endpoint(profile["base_url"])
        if not ENV_NAME.fullmatch(profile["api_key_env"]):
            raise ValueError(f"{name} 的 API Key 以环境变量名引用")
        if "label" in profile and (type(profile["label"]) is not str
                                   or not 1 <= len(profile["label"].strip()) <= 60
                                   or not profile["label"].isprintable()):
            raise ValueError(f"{name} 的接入名称无效")
        catalog = profile.get("models_path")
        if catalog is not None and (not isinstance(catalog, str) or not re.fullmatch(r"/[a-zA-Z0-9/_-]+", catalog)
                                    or catalog.startswith("//")):
            raise ValueError(f"{name} 的 models_path 需要站内 API 路径")
        safe_options(profile, name)
    for name, model in models.items():
        required = {"provider", "model_id", "version", "capabilities", "context_limit",
                    "timeout_seconds", "max_output", "price_date", "currency", "price_source", "tariff", "tiers"}
        if (not PROFILE_ID.fullmatch(name) or not isinstance(model, dict) or required - model.keys()
                or model.keys() - (required | {"options", "output_limit_field", "web_input_kib", "web_output_tokens"})):
            raise ValueError("模型 ID 或配置字段不符合契约")
        if any(not isinstance(model.get(k), str) or not model[k] for k in (
                "provider", "model_id", "version", "price_date", "currency", "price_source", "tariff")):
            raise ValueError(f"{name} 的模型元数据不完整")
        if model["provider"] not in providers or model["currency"] != "CNY":
            raise ValueError(f"{name} 需要有效的 provider 和 CNY 价格")
        if model["tariff"] not in {"standard", "deepseek_cny"}:
            raise ValueError(f"{name} 的计价方式不受支持")
        try:
            date.fromisoformat(model["price_date"])
        except ValueError as exc:
            raise ValueError(f"{name} 的价格日期无效") from exc
        if any(type(model[k]) is not int or model[k] <= 0 for k in ("context_limit", "max_output")):
            raise ValueError(f"{name} 的上下文和输出限额需为正整数")
        if model["max_output"] > model["context_limit"]:
            raise ValueError(f"{name} 的输出限额大于上下文")
        if "web_input_kib" in model and (type(model["web_input_kib"]) is not int or model["web_input_kib"] < 1):
            raise ValueError(f"{name} 的 Garden 输入上限需为正整数 KB")
        if "web_output_tokens" in model and (type(model["web_output_tokens"]) is not int
                or not 1 <= model["web_output_tokens"] <= min(8192, model["context_limit"] - 512)):
            raise ValueError(f"{name} 的剧情输出上限需在 1–8192 Token 内，且要给输入保留空间")
        if not number(model["timeout_seconds"]) or model["timeout_seconds"] <= 0:
            raise ValueError(f"{name} 的超时设置无效")
        capabilities = model["capabilities"]
        if not isinstance(capabilities, list) or "text" not in capabilities or any(type(v) is not str for v in capabilities):
            raise ValueError(f"{name} 需要声明文本能力")
        tiers = model["tiers"]
        if not isinstance(tiers, list) or (require_prices and not tiers):
            raise ValueError(f"{name} 需要至少一个价格档位")
        last_limit, last_input, last_output = 0, 0, 0
        for tier in tiers:
            if not isinstance(tier, list) or len(tier) != 4:
                raise ValueError(f"{name} 价格档位格式无效")
            limit, base, output, cached = tier
            if (type(limit) is not int or limit <= last_limit or not number(base) or not number(output)
                    or base < last_input or output < last_output
                    or (cached is not None and (not number(cached) or not 0 <= cached <= base))):
                raise ValueError(f"{name} 的价格档位需按输入量和单价递增")
            last_limit, last_input, last_output = limit, base, output
        if tiers and last_limit < model["context_limit"]:
            raise ValueError(f"{name} 的价格档位未覆盖上下文")
        safe_options(model, name)
    return config
