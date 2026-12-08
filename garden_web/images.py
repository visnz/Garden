"""Owner-managed illustration transport and local card previews."""

import base64
import binascii
import json
import re
from io import BytesIO
from pathlib import Path
from threading import RLock
from uuid import uuid4

from PIL import Image, ImageOps

from garden_engine.definitions import checksum
from garden_eval.api import encode, request_json

from .runtime import atomic_text, failure_detail


PREVIEW_SIZE = (600, 300)
MAX_RESPONSE = 16_000_000
SIZE = re.compile(r"[1-9][0-9]{1,3}x[1-9][0-9]{1,3}")


class Illustrations:
    def __init__(self, data, models):
        self.models = models
        self.root = Path(data) / "illustrations"
        self.file = Path(data) / "illustration_config.json"
        self.lock = RLock()

    def settings(self):
        with self.lock:
            if not self.file.is_file():
                return {"provider": "", "model_id": "", "size": "", "request_base64": True}
            return json.loads(self.file.read_text(encoding="utf-8"))

    def source(self, provider_id):
        with self.models.lock:
            if type(provider_id) is not str or provider_id not in self.models.config["providers"]:
                raise ValueError("请选择已保存的 API 接入")
            provider = self.models.config["providers"][provider_id]
            return provider, self.models.connection_key(provider_id, provider["base_url"])

    def configure(self, fields):
        provider = fields.get("provider")
        model_id = fields.get("model_id")
        size = fields.get("size", "")
        request_base64 = fields.get("request_base64", True)
        if type(model_id) is not str or not 1 <= len(model_id.strip()) <= 150 or not model_id.isprintable():
            raise ValueError("请填写网关提供的生图模型 ID")
        if type(size) is not str or (size and not SIZE.fullmatch(size)):
            raise ValueError("生成尺寸请留空或填写宽x高，例如 1200x600")
        if type(request_base64) is not bool:
            raise ValueError("图片响应格式设置无效")
        self.source(provider)
        settings = {"provider": provider, "model_id": model_id.strip(), "size": size, "request_base64": request_base64}
        with self.lock:
            atomic_text(self.file, encode(settings))
        return settings

    def path(self, world, entry):
        return self.root / checksum(world) / (checksum(entry) + ".webp")

    def generate(self, world, entry, prompt, *, consent):
        if not consent:
            raise ValueError("请确认发起生图请求")
        if type(prompt) is not str or not 1 <= len(prompt.strip()) <= 1800:
            raise ValueError("请填写 1–1800 字的生图描述")
        settings = self.settings()
        provider, key = self.source(settings["provider"])
        body = {"model": settings["model_id"], "prompt": prompt.strip() + "\n2:1 横构图，主体保留在画面中间。", "n": 1}
        if settings["size"]:
            body["size"] = settings["size"]
        if settings["request_base64"]:
            body["response_format"] = "b64_json"
        result = request_json(provider, key, "/images/generations", timeout=90, body=body, max_response_bytes=MAX_RESPONSE)
        status = result["status"]
        if status is None or not 200 <= status < 300 or result.get("error"):
            raise ValueError(failure_detail(result, result, key))
        try:
            encoded = result["body"]["data"][0]["b64_json"]
            if type(encoded) is not str:
                raise TypeError("invalid base64")
            raw = base64.b64decode(encoded, validate=True)
        except (IndexError, KeyError, TypeError, binascii.Error) as error:
            raise ValueError("网关没有返回 Base64 图片。请核对生图接口及响应格式。") from error
        target = self.path(world, entry)
        target.parent.mkdir(parents=True, exist_ok=True)
        stage = target.with_name(f"{target.stem}-{uuid4().hex}.tmp")
        try:
            with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as image:
                if image.width * image.height > 16_000_000:
                    raise ValueError("生成的图片超过本机预览尺寸限制")
                native = [image.width, image.height]
                crop = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), PREVIEW_SIZE, Image.Resampling.LANCZOS)
                crop.save(stage, format="WEBP", quality=88)
            stage.replace(target)
        except (OSError, Image.DecompressionBombError) as error:
            raise ValueError("无法读取网关返回的图片") from error
        finally:
            stage.unlink(missing_ok=True)
        return {"generated_size": native, "preview_size": list(PREVIEW_SIZE)}
