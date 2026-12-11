"""Local configuration, credential protection and per-call usage."""

import base64
import ctypes
import json
import os
import sqlite3
import stat
import sys
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hmac import compare_digest, digest
from pathlib import Path
from secrets import token_bytes
from tempfile import NamedTemporaryFile
from threading import RLock
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from garden_eval.api import OpenAICompatibleProvider, chat_body, encode, get_model, redact, request_json
from garden_eval.profiles import PROFILE_ID, check_endpoint, load_profiles, validate_profiles
from garden_eval.runner import MockProvider, check_call, unpack

from .diagnostics import response_metadata
from .screening import review_incoming, review_outgoing


def utc():
    return datetime.now(timezone.utc)


PROMPT_TARGET_BYTES = 49_152
DRAFT_CHECK_SECONDS = 600
DEFAULT_SCENE_OUTPUT = 1024


def default_input_budget(model, output):
    # UTF-8 bytes are a conservative bound. Leave room for the request envelope and output.
    return model["context_limit"] - min(output, model["max_output"]) - 256


def input_budget(model, output):
    if "web_input_kib" in model:
        return model["web_input_kib"] * 1024
    return default_input_budget(model, output)


def scene_output_limit(model):
    configured = model.get("web_output_tokens", DEFAULT_SCENE_OUTPUT)
    return min(configured, max(1, model["context_limit"] - 512))


def scene_model(model):
    return {**model, "max_output": scene_output_limit(model)}


def model_id_for(provider, endpoint, model_id):
    origin = urlsplit(endpoint)
    if (provider == "deepseek" and origin.scheme == "https"
            and origin.hostname == "api.deepseek.com" and origin.port in (None, 443)
            and origin.path.rstrip("/") in ("", "/v1")
            and model_id.casefold() in {"deepseek-v4.1-flash", "deepseek-v4.1-flash-1017"}):
        return "deepseek-flash"
    return model_id


def provider_input(provider_id, obj):
    if type(provider_id) is not str or len(provider_id) > 60 or provider_id == "mock" or not PROFILE_ID.fullmatch(provider_id):
        raise ValueError("供应商 ID 无效")
    endpoint = obj.get("endpoint")
    if type(endpoint) is not str or not 1 <= len(endpoint) <= 400:
        raise ValueError("请填写 Base URL")
    endpoint = endpoint.rstrip("/").removesuffix("/chat/completions").rstrip("/")
    check_endpoint(endpoint)
    key = obj.get("key", "")
    if type(key) is not str or len(key) > 600 or any(c.isspace() for c in key):
        raise ValueError("API Key 格式无效")
    return endpoint, key


HTTP_HINTS = {
    400: "请求参数或模型 ID 无效", 401: "API Key 未通过认证",
    402: "供应商报告账户余额不足", 403: "账户权限或工作空间不允许调用",
    404: "找不到模型或接口，请核对模型 ID 和 Base URL",
    408: "请求超时", 413: "请求内容超过供应商限额", 422: "供应商拒绝请求参数",
    429: "供应商请求频率或用量达到上限", 500: "供应商服务异常",
    502: "供应商网关异常", 503: "供应商暂不可用", 504: "供应商网关超时",
}


def failure_detail(raw, result, key):
    status = result["status"]
    body = raw.get("body")
    error = raw.get("error") or (body.get("error") if isinstance(body, dict) else None)
    if isinstance(error, str):
        try:
            decoded = json.loads(error)
        except (ValueError, RecursionError):
            decoded = None
        if isinstance(decoded, dict):
            error = decoded.get("error", decoded)
    code = None
    if isinstance(error, dict):
        code = error.get("code")
        error = error.get("message") or error.get("msg")
    detail = " ".join(redact(error, [key]).split())[:280] if isinstance(error, str) else ""
    code = " ".join(redact(code, [key]).split())[:80] if isinstance(code, str) else ""
    if status is None:
        message = "等待供应商回复超时" if raw.get("error_code") == "timeout" else "无法连接供应商，或供应商返回了无效响应"
    elif not 200 <= status < 300:
        message = f"HTTP {status} · {HTTP_HINTS.get(status, '供应商拒绝请求')}"
    elif result.get("finish_reason") == "length":
        message = f"HTTP {status} · 模型回复达到输出上限"
    elif result.get("finish_reason") not in (None, "stop"):
        finish = redact(str(result["finish_reason"]), [key])[:60]
        message = f"HTTP {status} · 模型以 {finish} 结束"
    else:
        message = f"HTTP {status} · 供应商未返回可读取的回复"
    if code and code not in detail:
        message += f" · {code}"
    if detail:
        message += f"。供应商详情：{detail}"
    return message


def atomic_text(target, content):
    stage = target.parent / (target.name + "." + uuid4().hex + ".tmp")
    try:
        stage.write_text(content, encoding="utf-8", newline="\n")
        os.replace(stage, target)
    finally:
        stage.unlink(missing_ok=True)


class Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def dpapi(data, *, decrypt=False):
    if os.name != "nt":
        raise ValueError("界面保存的 API Key 需要 Windows 用户凭据保护")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, target = Blob(len(data), buf), Blob()
    transform = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    transform.argtypes = (ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob))
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    if not transform(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ValueError("Windows 无法使用当前用户凭据读取或保存 API Key")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


class KeyVault:
    def __init__(self, path):
        self.path = path

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def put(self, provider, endpoint, key):
        records = self.read()
        contents = encode({"endpoint": endpoint, "key": key}).encode()
        records[provider] = base64.b64encode(dpapi(contents)).decode("ascii")
        atomic_text(self.path, encode(records))

    def binding(self, provider):
        entry = self.read().get(provider)
        return json.loads(dpapi(base64.b64decode(entry), decrypt=True)) if entry else None

    def bound_key(self, provider, endpoint):
        data = self.binding(provider)
        return data["key"] if data and data["endpoint"] == endpoint else ""


class LinuxKeyVault(KeyVault):
    """Store endpoint-bound credentials in an owner-only file on Linux."""

    def read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, encoding="utf-8") as stream:
            metadata = os.fstat(stream.fileno())
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                    or stat.S_IMODE(metadata.st_mode) & 0o077):
                raise ValueError("API Key 文件需要由 Garden 服务用户所有，且仅该用户可读写")
            return json.load(stream)

    def put(self, provider, endpoint, key):
        records = self.read()
        records[provider] = {"endpoint": endpoint, "key": key}
        with NamedTemporaryFile(dir=self.path.parent, prefix=".garden-credentials-",
                                mode="w", encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(encode(records))
                stream.flush()
                os.fsync(stream.fileno())
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)

    def binding(self, provider):
        return self.read().get(provider)


class Models:
    def __init__(self, root, config_path, mock_responder, *, vault=None, adapter=None, diagnostics=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.file = self.root / "model_config.json"
        if vault is not None:
            self.vault = vault
        elif sys.platform == "linux":
            self.vault = LinuxKeyVault(self.root / "credentials.linux.json")
        else:
            self.vault = KeyVault(self.root / "credentials.dpapi.json")
        self.lock = RLock()
        self.draft_checks = {}
        self.draft_check_key = token_bytes(32)
        self.mock = MockProvider(mock_responder)
        self.adapter = adapter or OpenAICompatibleProvider()
        self.diagnostics = diagnostics
        self.db = self.root / "usage.sqlite3"
        self.settings = json.loads(self.file.read_text(encoding="utf-8")) if self.file.is_file() else {}
        self.proxy_url = self.settings.get("proxy_url") or ""
        self.config = self.settings.get("profiles") or load_profiles(config_path)
        validate_profiles(self.config, require_prices=False)
        for model in self.config["models"].values():
            provider = self.config["providers"][model["provider"]]
            model["model_id"] = model_id_for(model["provider"], provider["base_url"], model["model_id"])
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS usage (
                 stamp TEXT NOT NULL, job TEXT PRIMARY KEY, model TEXT NOT NULL,
                 reserved TEXT NOT NULL, amount TEXT, outcome TEXT, input INTEGER, output INTEGER,
                 cache INTEGER, reasoning INTEGER, seconds REAL
            )""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(usage)")}
            for column, sql_type in (("provider", "TEXT"), ("model_id", "TEXT"), ("http_status", "INTEGER"),
                                     ("diagnostic", "TEXT"), ("background_world", "TEXT")):
                if column not in columns:
                    db.execute(f"ALTER TABLE usage ADD COLUMN {column} {sql_type}")
            db.execute("CREATE INDEX IF NOT EXISTS usage_background ON usage(background_world, stamp)")
            db.execute("""CREATE TABLE IF NOT EXISTS background_routes (
                world TEXT NOT NULL, lineage TEXT NOT NULL, enabled INTEGER NOT NULL, character TEXT NOT NULL,
                world_profile TEXT NOT NULL, daily_limit INTEGER NOT NULL, PRIMARY KEY (world, lineage)
            )""")

    def public(self):
        with self.lock:
            providers = {}
            for id_, value in self.config["providers"].items():
                endpoint = value["base_url"]
                try:
                    has_key = bool(self.vault.bound_key(id_, endpoint))
                except (ValueError, OSError):
                    has_key = False
                providers[id_] = {"endpoint": endpoint, "region": value["region"], "has_key": has_key,
                                  "label": value.get("label"),
                                  "prompt_review": bool(value.get("prompt_review"))}
            verified = self.verified_profiles()
            return {"providers": providers, "proxy_url": self.proxy_url,
                    "models": [{"id": key, "provider": model["provider"], "model_id": model["model_id"],
                                "json_mode": "json_object" in model["capabilities"],
                                "web_input_kib": model.get("web_input_kib"),
                                "web_output_tokens": model.get("web_output_tokens"),
                                "default_input_bytes": default_input_budget(scene_model(model), scene_output_limit(model))}
                               for key, model in self.config["models"].items()],
                    "default_profile": self.default_profile(verified=verified), "verified_profiles": verified,
                    "usage": self.usage()}

    def profile_available(self, profile):
        try:
            self.connection(self.config, profile)
        except (ValueError, OSError):
            return False
        return True

    def verified_profiles(self):
        with self.lock, closing(sqlite3.connect(self.db)) as db:
            verified = [profile for profile in self.settings.get("verified_profiles", [])
                        if self.profile_available(profile)]
            rows = db.execute("""SELECT model, provider, model_id, diagnostic FROM usage
                                 WHERE job GLOB 'check-*' AND model != 'mock' AND outcome = 'ok'
                                 ORDER BY stamp DESC""")
            for profile, provider, model_id, raw in rows:
                model = self.config["models"].get(profile)
                if profile in verified or not model or (provider, model_id) != (model["provider"], model["model_id"]):
                    continue
                diagnostic = json.loads(raw or "{}")
                if diagnostic.get("check_draft") or (
                        "json_object" in model["capabilities"] and diagnostic.get("json") != "object"):
                    continue
                if self.profile_available(profile):
                    verified.append(profile)
            return verified

    def default_profile(self, *, verified=None):
        with self.lock:
            profile = self.settings.get("default_profile")
            if profile is not None and self.profile_available(profile):
                return profile
            return next(iter(self.verified_profiles() if verified is None else verified), "mock")

    def set_proxy(self, url):
        url = "" if url is None else url
        if type(url) is not str or len(url) > 200:
            raise ValueError("代理地址无效")
        url = url.strip()
        if url:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError("代理地址需要以 http:// 或 https:// 开头，例如 http://127.0.0.1:7890")
        with self.lock:
            settings = {**self.settings, "proxy_url": url}
            if settings != self.settings:
                atomic_text(self.file, encode(settings))
                self.settings = settings
            self.proxy_url = url
            return self.public()

    def set_default_profile(self, profile):
        with self.lock:
            if profile not in self.verified_profiles():
                raise ValueError("请选择已保存且通过连接测试的档位")
            self.remember_default(profile)
            return self.public()

    def remember_default(self, profile):
        verified = self.settings.get("verified_profiles", [])
        settings = {**self.settings, "default_profile": profile,
                    "verified_profiles": [profile, *(item for item in verified if item != profile)]}
        if settings != self.settings:
            atomic_text(self.file, encode(settings))
            self.settings = settings

    def draft_fingerprint(self, profile, connection):
        return digest(self.draft_check_key, encode((profile, connection)).encode(), "sha256")

    def save(self, obj, *, owner_session=None):
        with self.lock:
            config = deepcopy(self.config)
            provider_id = obj.get("provider")
            key = self.update_provider(config, provider_id, obj)
            if owner_session is not None:
                profile = obj["profile_id"]
                checked = self.draft_checks.get(owner_session)
                if not checked or checked[0] <= monotonic() or checked[1] is None:
                    raise ValueError("请先测试当前填写，测试通过后才能保存档位。")
                connection = self.connection(config, profile, key)
                if not compare_digest(checked[1], self.draft_fingerprint(profile, connection)):
                    raise ValueError("模型配置已变化，请重新测试后保存。")
            if key:
                self.vault.put(provider_id, config["providers"][provider_id]["base_url"], key)
            settings = {**self.settings, "profiles": config}
            if owner_session is not None:
                settings["default_profile"] = profile
                settings["verified_profiles"] = [profile, *(item for item in settings.get("verified_profiles", []) if item != profile)]
            atomic_text(self.file, encode(settings))
            self.config, self.settings = config, settings
            if owner_session is not None:
                self.draft_checks.pop(owner_session, None)
            return self.public()

    def update_provider(self, config, provider_id, obj):
        endpoint, api_key = provider_input(provider_id, obj)
        profile_id = obj.get("profile_id")
        model_id = obj.get("model_id")
        if (type(profile_id) is not str or not PROFILE_ID.fullmatch(profile_id)
                or profile_id == "mock" or len(profile_id) > 60):
            raise ValueError("档位名称须以小写字母开头，可以包含小写字母、数字、短横线或下划线，且不能是 mock")
        if type(model_id) is not str or not 1 <= len(model_id.strip()) <= 150:
            raise ValueError("请填写供应商提供的模型 ID")
        model_id = model_id_for(provider_id, endpoint, model_id.strip())
        original = config["models"].get(profile_id)
        if original and original["provider"] != provider_id:
            raise ValueError("这个档位已属于另一供应商")
        old = config["providers"].get(provider_id, {})
        if old and old["base_url"] != endpoint and provider_id in self.vault.read() and not api_key:
            raise ValueError("接入地址已变化，请提供与新地址对应的 API Key")
        config["providers"][provider_id] = {**({"region": "自定义",
            "api_key_env": "GARDEN_WEB_" + provider_id.upper().replace("-", "_")} if not old else old),
                                             "base_url": endpoint}
        label = obj.get("provider_label")
        if label is not None:
            if type(label) is not str:
                raise ValueError("请填写有效的接入名称")
            config["providers"][provider_id]["label"] = label.strip()
        if type(obj.get("prompt_review")) is bool:
            if obj["prompt_review"]:
                config["providers"][provider_id]["prompt_review"] = True
            else:
                config["providers"][provider_id].pop("prompt_review", None)
        matching = original and original["model_id"] == model_id and old.get("base_url") == endpoint
        if matching:
            model = {**original}
        else:
            model = {"provider": provider_id, "model_id": model_id, "version": model_id,
                     "capabilities": ["text"],
                     "context_limit": 131072, "timeout_seconds": 60, "max_output": 512, "currency": "CNY",
                     "price_date": utc().date().isoformat(), "price_source": "价格待配置",
                     "tariff": "standard", "tiers": []}
        if type(obj.get("json_mode")) is bool:
            capabilities = [cap for cap in model["capabilities"] if cap != "json_object"]
            model["capabilities"] = capabilities + (["json_object"] if obj["json_mode"] else [])
        if "web_input_kib" in obj:
            if obj["web_input_kib"] is None:
                model.pop("web_input_kib", None)
            else:
                model["web_input_kib"] = obj["web_input_kib"]
        if "web_output_tokens" in obj:
            if obj["web_output_tokens"] is None:
                model.pop("web_output_tokens", None)
            else:
                model["web_output_tokens"] = obj["web_output_tokens"]
        config["models"][profile_id] = model
        validate_profiles(config, require_prices=False)
        return api_key

    def catalog(self, obj):
        provider_id = obj.get("provider")
        endpoint, supplied = provider_input(provider_id, obj)
        with self.lock:
            saved = self.config["providers"].get(provider_id, {})
            path = (saved.get("models_path") if saved.get("base_url") == endpoint else None) or "/models"
            key = self.connection_key(provider_id, endpoint, supplied)
        target = {"base_url": endpoint}
        if self.proxy_url:
            target["proxy"] = self.proxy_url
        result = request_json(target, key, path, timeout=12)
        status, body = result["status"], result.get("body")
        manual = "可手动填写供应商提供的模型 ID。"
        if status is None or not 200 <= status < 300:
            raise ValueError(f"获取模型列表失败。{failure_detail(result, result, key)}。{manual}")
        entries = body.get("data") if isinstance(body, dict) else None
        if not isinstance(entries, list):
            raise ValueError(f"网关没有返回标准模型列表。{manual}")
        ids = (item.get("id") for item in entries if isinstance(item, dict))
        return sorted({value for value in ids if isinstance(value, str) and 1 <= len(value) <= 150
                       and value == value.strip() and value.isprintable() and key not in value})

    def choose(self, replay, task):
        return replay.state["routes"].get(task, "mock")

    @staticmethod
    def read_background(db, world, lineage, default="mock"):
        row = db.execute("""SELECT enabled,character,world_profile,daily_limit FROM background_routes
                            WHERE world=? AND lineage=?""", (world, lineage)).fetchone()
        if row is None:
            return {"enabled": False, "character": default, "world": default, "daily_limit": 6}
        return {"enabled": bool(row[0]), "character": row[1], "world": row[2], "daily_limit": row[3]}

    @staticmethod
    def background_used(db, world, now):
        return db.execute("""SELECT COUNT(*) FROM usage
                             WHERE background_world=? AND stamp>=? AND outcome='ok'""",
                          (world, (now - timedelta(hours=24)).isoformat())).fetchone()[0]

    def background(self, world, lineage, *, default="mock"):
        with closing(sqlite3.connect(self.db)) as db:
            policy = self.read_background(db, world, lineage, default)
            return {**policy, "used": self.background_used(db, world, utc())}

    def set_background(self, world, lineage, settings, *, default="mock"):
        if type(settings) is not dict or not settings or settings.keys() - {"enabled", "character", "world", "daily_limit"}:
            raise ValueError("后台档位设置不完整")
        with self.lock, closing(sqlite3.connect(self.db)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            updated = {**self.read_background(db, world, lineage, default), **settings}
            enabled, character, world_profile, limit = (updated[k] for k in ("enabled", "character", "world", "daily_limit"))
            if type(enabled) is not bool or type(limit) is not int or not 1 <= limit <= 240:
                raise ValueError("请选择后台开关和 1–240 次的 24 小时调用上限")
            if any(type(profile) is not str for profile in (character, world_profile)):
                raise ValueError("后台模型档位无效")
            if enabled and character == world_profile == "mock":
                raise ValueError("开启真实后台调用时，请至少选择一个真实模型档位")
            for profile in {character, world_profile} - {"mock"}:
                if profile not in self.config["models"]:
                    raise ValueError("找不到指定后台模型档位")
                if enabled:
                    self.connection(self.config, profile)
            db.execute("INSERT OR REPLACE INTO background_routes VALUES (?,?,?,?,?,?)",
                       (world, lineage, enabled, character, world_profile, limit))
            return updated

    def existing_attempt(self, job):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("SELECT 1 FROM usage WHERE job=? LIMIT 1", (job,)).fetchone() is not None

    def usage(self):
        day = utc().date().isoformat()
        with closing(sqlite3.connect(self.db)) as db:
            rows = list(db.execute("""SELECT model,input,output,cache
                                    FROM usage WHERE stamp LIKE ? ORDER BY stamp DESC""", (day + "%",)))
        real = [row for row in rows if row[0] != "mock"]
        return {"day_utc": day, "calls": len(rows), "api_calls": len(real), "mock_calls": len(rows) - len(real),
                "input": sum(row[1] or 0 for row in real), "output": sum(row[2] or 0 for row in real),
                "cached": sum(row[3] or 0 for row in real),
                "unknown": sum(row[1] is None or row[2] is None for row in real)}

    def trace(self, world=None):
        with closing(sqlite3.connect(self.db)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT stamp,job,model AS profile,provider,model_id,http_status,outcome,input,output,
                                        cache,reasoning,seconds,diagnostic
                                 FROM usage WHERE (? IS NULL OR job GLOB ?) ORDER BY stamp DESC LIMIT ?""",
                              (world, (world or "") + ":*", 60 if world is not None else 120))
            return [dict(row) for row in rows]

    def calls_for(self, jobs):
        if not jobs:
            return {}
        placeholders = ",".join("?" for _ in jobs)
        with closing(sqlite3.connect(self.db)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(f"""SELECT job,model AS profile,provider,model_id,http_status,outcome,input,output,cache
                                  FROM usage WHERE job IN ({placeholders})""", tuple(jobs))
            return {row["job"]: {**dict(row), "role": row["job"].rsplit(":", 1)[1]} for row in rows}

    def context_budget(self, profile):
        if profile == "mock":
            return None
        with self.lock:
            model = scene_model(self.config["models"][profile])
            return min(PROMPT_TARGET_BYTES, input_budget(model, model["max_output"]))

    def review(self, job, profile, model, findings):
        if self.diagnostics is None or not findings:
            return
        world, turn_job, role = job.split(":", 2) if job.count(":") == 2 else (None, job, None)
        for finding in findings:
            try:
                self.diagnostics.write("model", "prompt_review", "flagged", world=world, job=turn_job,
                                       role=role, profile=profile, model_id=model.get("model_id"), **finding)
            except (TypeError, ValueError):
                # Screening must never break an otherwise valid call.
                pass

    def connection_key(self, provider_id, endpoint, key=""):
        key = key or self.vault.bound_key(provider_id, endpoint)
        if not key:
            raise ValueError("当前 Base URL 缺少可用 API Key。请在模型接入填写此地址对应的 Key。")
        return key

    def connection(self, config, profile, key=""):
        if type(profile) is not str or profile not in config["models"]:
            raise ValueError("找不到指定模型档位")
        provider, model = get_model(config, profile)
        return provider, model, self.connection_key(model["provider"], provider["base_url"], key)

    def call(self, profile, conversation, job, *, consent=False, automated=False, output=512, structured=True,
             connection=None, background=None, accept_complete_json_at_limit=False, check_draft=False):
        prompt_bytes = len(encode(conversation).encode("utf-8"))
        with self.lock:
            is_mock = profile == "mock"
            if is_mock:
                provider, model, key = {}, {}, ""
                body = {"messages": conversation}
            else:
                if (automated and background is None) or (not automated and not consent):
                    raise ValueError("真实模型需要手动确认或已启用的存档后台授权")
                provider, model, key = connection or self.connection(self.config, profile)
                if self.proxy_url:
                    provider = {**provider, "proxy": self.proxy_url}
                if output is None:
                    model = scene_model(model)
                    output = model["max_output"]
                budget = input_budget(model, output)
                if prompt_bytes > budget:
                    world, turn_job, role = job.split(":", 2) if job.count(":") == 2 else (None, job, None)
                    if self.diagnostics is not None:
                        self.diagnostics.write("model", "context_limit", "error", profile=profile,
                                               job=turn_job, world=world, role=role,
                                               model_id=model["model_id"], prompt_bytes=prompt_bytes,
                                               input_budget_bytes=budget)
                    label = {"character": "角色", "world": "世界", "support": "同场角色"}.get(role)
                    context = f"{label}档位 {profile} · " if label else f"{profile} · "
                    raise ValueError(context + "本轮上下文超过 Garden 的本地输入上限")
                body = chat_body(provider, model, conversation, structured, output)
            diagnostic = {"prompt_bytes": prompt_bytes, "structured": structured,
                          "json_mode": "response_format" in body, "automated": automated,
                          "output_limit": min(output, model["max_output"]) if not is_mock else None}
            if check_draft:
                diagnostic["check_draft"] = True
            stamp = utc().isoformat()
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM usage WHERE job=?", (job,)).fetchone():
                    raise ValueError("已有此请求记录，请先查看历史")
                background_world = None
                if automated and background is not None:
                    world, lineage, role = background
                    policy = self.read_background(db, world, lineage)
                    if is_mock:
                        diagnostic["background_route"] = "mock_selected" if policy["enabled"] else "real_disabled"
                    else:
                        if not policy["enabled"] or policy[role] != profile:
                            raise ValueError("此档位未获后台调用授权")
                        if self.background_used(db, world, datetime.fromisoformat(stamp)) >= policy["daily_limit"]:
                            raise ValueError("此存档已达到 24 小时后台调用上限")
                        background_world = world
                db.execute("""INSERT INTO usage(stamp,job,model,reserved,provider,model_id,diagnostic,background_world)
                              VALUES (?,?,?,?,?,?,?,?)""",
                           (stamp, job, profile, "0", "mock" if is_mock else model["provider"],
                            "Mock" if is_mock else model["model_id"], encode(diagnostic), background_world))
        try:
            if not is_mock and provider.get("prompt_review"):
                self.review(job, profile, model, review_outgoing(conversation))
            transport = self.mock if is_mock else self.adapter
            raw = transport.complete(provider, key, body, model.get("timeout_seconds", 30))
            result = unpack(raw)
        except (OSError, ValueError, TypeError) as exc:
            raw = {"status": None, "seconds": 0, "error": str(exc)}
            if isinstance(exc, TimeoutError):
                raw["error_code"] = "timeout"
            result = unpack(raw)
        usage = result["usage"]
        status = result["status"]
        if not is_mock and provider.get("prompt_review"):
            self.review(job, profile, model, review_incoming(result.get("content")))
        diagnostic.update(response_metadata(result, structured))
        if raw.get("error_code") == "timeout":
            diagnostic["failure"] = "timeout"
        complete_at_limit = (accept_complete_json_at_limit and result.get("finish_reason") == "length"
                             and diagnostic.get("json") == "object")
        error = status is None or not 200 <= status < 300 or (result.get("error") and not complete_at_limit)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""UPDATE usage SET amount=?,outcome=?,input=?,output=?,cache=?,reasoning=?,seconds=?,http_status=?,diagnostic=?
                          WHERE job=?""",
                       ("0" if is_mock else None, "error" if error else "ok", usage["input"],
                        usage["output"], usage["hit"], usage["reasoning"], result["seconds"], status, encode(diagnostic), job))
        if error:
            detail = failure_detail(raw, result, key)
            if status is not None and 200 <= status < 300 and result.get("finish_reason") == "length" and not is_mock:
                detail += f"（本次上限 {diagnostic['output_limit']} Token）"
            raise ValueError(f"{profile} · {detail}")
        return result["content"]

    def check(self, profile, *, draft=None, consent=False, owner_session=None):
        mock = draft is None and profile == "mock"
        if not mock and not consent:
            raise ValueError("真实模型目前只支持已确认的手动调用")
        with self.lock:
            connection = None
            pending = None
            if draft is not None:
                if owner_session is not None:
                    now = monotonic()
                    self.draft_checks = {session: checked for session, checked in self.draft_checks.items()
                                         if checked[0] > now and session != owner_session}
                    pending = (now + DRAFT_CHECK_SECONDS, None)
                    self.draft_checks[owner_session] = pending
                if type(draft) is not dict:
                    raise ValueError("接入表单内容无效")
                config = deepcopy(self.config)
                key = self.update_provider(config, draft.get("provider"), draft)
                profile = draft["profile_id"]
                connection = self.connection(config, profile, key)
            elif not mock:
                connection = self.connection(self.config, profile)
            model = connection[1] if connection else {}
            model_id = model.get("model_id", "Mock")
            structured = mock or "json_object" in model["capabilities"]
        conversation = check_call() if structured else [{"role": "user", "content": "Reply with OK."}]
        result = self.call(profile, conversation, "check-" + uuid4().hex, consent=consent,
                           output=32, structured=structured, connection=connection, check_draft=draft is not None)
        if structured:
            try:
                valid = isinstance(json.loads(result), dict)
            except (ValueError, RecursionError):
                valid = False
            if not valid:
                raise ValueError("接口已响应，但没有返回 JSON 对象。若供应商不支持 JSON 模式，请取消勾选后重试。")
        if pending is not None:
            with self.lock:
                if self.draft_checks.get(owner_session) is pending:
                    self.draft_checks[owner_session] = (monotonic() + DRAFT_CHECK_SECONDS,
                                                        self.draft_fingerprint(profile, connection))
        elif draft is None and not mock:
            with self.lock:
                try:
                    unchanged = self.connection(self.config, profile) == connection
                except (ValueError, OSError):
                    unchanged = False
                if unchanged:
                    self.remember_default(profile)
        verified = self.verified_profiles()
        return {"ok": True, "model_id": model_id, "default_profile": self.default_profile(verified=verified),
                "verified_profiles": verified, "usage": self.usage()}
