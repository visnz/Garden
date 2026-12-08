"""Local configuration, Windows credential protection and per-call usage."""

import base64
import ctypes
import json
import os
import sqlite3
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit
from uuid import uuid4

from garden_eval.api import OpenAICompatibleProvider, chat_body, encode, get_model, redact
from garden_eval.profiles import PROFILE_ID, load_profiles, validate_profiles
from garden_eval.runner import MockProvider, check_call, unpack


def utc():
    return datetime.now(timezone.utc)


def input_budget(model, output):
    # UTF-8 bytes are a conservative bound. Leave room for the request envelope and output.
    return min(16384, model["context_limit"] - min(output, model["max_output"])) - 256


def model_id_for(provider, endpoint, model_id):
    origin = urlsplit(endpoint)
    if (provider == "deepseek" and origin.scheme == "https"
            and origin.hostname == "api.deepseek.com" and origin.port in (None, 443)
            and origin.path.rstrip("/") in ("", "/v1")
            and model_id.casefold() in {"deepseek-v4.1-flash", "deepseek-v4.1-flash-1017"}):
        return "deepseek-flash"
    return model_id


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
        message = "无法连接供应商，或供应商返回了无效响应"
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

    def bound_key(self, provider, endpoint):
        entry = self.read().get(provider)
        if not entry:
            return ""
        data = json.loads(dpapi(base64.b64decode(entry), decrypt=True))
        return data["key"] if data["endpoint"] == endpoint else ""


class Models:
    def __init__(self, root, config_path, mock_responder, *, vault=None, adapter=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.file = self.root / "model_config.json"
        self.vault = vault or KeyVault(self.root / "credentials.dpapi.json")
        self.lock = RLock()
        self.mock = MockProvider(mock_responder)
        self.adapter = adapter or OpenAICompatibleProvider()
        self.db = self.root / "usage.sqlite3"
        self.settings = json.loads(self.file.read_text(encoding="utf-8")) if self.file.is_file() else {}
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
            for column, sql_type in (("provider", "TEXT"), ("model_id", "TEXT"), ("http_status", "INTEGER")):
                if column not in columns:
                    db.execute(f"ALTER TABLE usage ADD COLUMN {column} {sql_type}")

    def public(self):
        with self.lock:
            key_ids = set(self.vault.read())
            return {"providers": {id_: {"endpoint": value["base_url"], "region": value["region"],
                                        "has_key": id_ in key_ids} for id_, value in self.config["providers"].items()},
                    "models": [{"id": key, "provider": model["provider"], "model_id": model["model_id"],
                                "json_mode": "json_object" in model["capabilities"]}
                               for key, model in self.config["models"].items()],
                    "usage": self.usage()}

    def save(self, obj):
        with self.lock:
            config = deepcopy(self.config)
            self.update_provider(config, obj.get("provider"), obj)
            settings = {**self.settings, "profiles": config}
            atomic_text(self.file, encode(settings))
            self.config, self.settings = config, settings
            return self.public()

    def update_provider(self, config, provider_id, obj):
        if provider_id not in ("deepseek", "bailian", "custom"):
            raise ValueError("供应商 ID 无效")
        endpoint = obj.get("endpoint")
        profile_id = obj.get("profile_id")
        model_id = obj.get("model_id")
        if (type(endpoint) is not str or not 1 <= len(endpoint) <= 400
                or type(profile_id) is not str or not PROFILE_ID.fullmatch(profile_id)
                or profile_id == "mock" or len(profile_id) > 60
                or type(model_id) is not str or not 1 <= len(model_id.strip()) <= 150):
            raise ValueError("请填写服务地址、模型标识和本地档位名称")
        endpoint = endpoint.rstrip("/")
        model_id = model_id_for(provider_id, endpoint, model_id.strip())
        original = config["models"].get(profile_id)
        if original and original["provider"] != provider_id:
            raise ValueError("这个档位已属于另一供应商")
        old = config["providers"].get(provider_id, {})
        api_key = obj.get("key", "")
        if type(api_key) is not str or len(api_key) > 600 or any(c.isspace() for c in api_key):
            raise ValueError("API Key 格式无效")
        if old and old["base_url"] != endpoint and provider_id in self.vault.read() and not api_key:
            raise ValueError("接入地址已变化，请提供与新地址对应的 API Key")
        config["providers"][provider_id] = {**({"region": "自定义", "api_key_env": "GARDEN_WEB_CUSTOM"} if not old else old),
                                             "base_url": endpoint}
        matching = original and original["model_id"] == model_id and old.get("base_url") == endpoint
        if matching:
            model = {**original}
        else:
            model = {"provider": provider_id, "model_id": model_id, "version": model_id,
                     "capabilities": ["text"],
                     "context_limit": 32768, "timeout_seconds": 60, "max_output": 512, "currency": "CNY",
                     "price_date": utc().date().isoformat(), "price_source": "价格待配置",
                     "tariff": "standard", "tiers": []}
        if type(obj.get("json_mode")) is bool:
            capabilities = [cap for cap in model["capabilities"] if cap != "json_object"]
            model["capabilities"] = capabilities + (["json_object"] if obj["json_mode"] else [])
        config["models"][profile_id] = model
        validate_profiles(config, require_prices=False)
        if api_key:
            self.vault.put(provider_id, endpoint, api_key)

    def choose(self, replay, task):
        return replay.state["routes"].get(task, "mock")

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

    def trace(self, world):
        with closing(sqlite3.connect(self.db)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT stamp,job,model AS profile,provider,model_id,http_status,outcome,input,output,cache,seconds
                                 FROM usage WHERE job GLOB ? ORDER BY stamp DESC LIMIT 60""", (world + ":*",))
            return [dict(row) for row in rows]

    def context_budget(self, profile, output=512):
        if profile == "mock":
            return None
        with self.lock:
            return input_budget(self.config["models"][profile], output)

    def call(self, profile, conversation, job, *, consent=False, automated=False, output=512, structured=True):
        with self.lock:
            is_mock = profile == "mock"
            if is_mock:
                provider, model, key = {}, {}, ""
                body = {"messages": conversation}
            else:
                if automated or not consent:
                    raise ValueError("真实模型目前只支持已确认的手动调用")
                if profile not in self.config["models"]:
                    raise ValueError("找不到指定模型档位")
                provider, model = get_model(self.config, profile)
                key = self.vault.bound_key(model["provider"], provider["base_url"])
                if not key:
                    raise ValueError("当前地址缺少可用 API Key")
                if len(encode(conversation).encode("utf-8")) > input_budget(model, output):
                    raise ValueError("本轮上下文超过模型限额")
                body = chat_body(provider, model, conversation, structured, output)
            stamp = utc().isoformat()
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM usage WHERE job=?", (job,)).fetchone():
                    raise ValueError("已有此请求记录，请先查看历史")
                db.execute("INSERT INTO usage(stamp,job,model,reserved,provider,model_id) VALUES (?,?,?,?,?,?)",
                           (stamp, job, profile, "0", "mock" if is_mock else model["provider"],
                            "Mock" if is_mock else model["model_id"]))
        try:
            transport = self.mock if is_mock else self.adapter
            raw = transport.complete(provider, key, body, model.get("timeout_seconds", 30))
            result = unpack(raw)
        except (OSError, ValueError, TypeError) as exc:
            raw = {"status": None, "seconds": 0, "error": str(exc)}
            result = unpack(raw)
        usage = result["usage"]
        status = result["status"]
        error = result.get("error") or status is None or not 200 <= status < 300
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""UPDATE usage SET amount=?,outcome=?,input=?,output=?,cache=?,reasoning=?,seconds=?,http_status=?
                          WHERE job=?""",
                       ("0" if is_mock else None, "error" if error else "ok", usage["input"],
                        usage["output"], usage["hit"], usage["reasoning"], result["seconds"], status, job))
        if error:
            raise ValueError(f"{profile} · {failure_detail(raw, result, key)}")
        return result["content"]

    def check(self, profile, *, consent=False):
        mock = profile == "mock"
        conversation = check_call() if mock else [{"role": "user", "content": "Reply with OK."}]
        self.call(profile, conversation, "check-" + uuid4().hex, consent=consent,
                  output=32, structured=False)
        model_id = "Mock" if mock else self.config["models"][profile]["model_id"]
        return {"ok": True, "model_id": model_id, "usage": self.usage()}
