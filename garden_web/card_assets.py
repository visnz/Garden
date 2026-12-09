"""Original owner-only images attached to source cards."""

import base64
import binascii
import re
import sqlite3
from contextlib import closing
from io import BytesIO
from uuid import uuid4

from PIL import Image

from garden_engine.store import NotFound


MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_BASE64 = (MAX_IMAGE_BYTES + 2) // 3 * 4
MAX_UPLOAD_BODY = MAX_BASE64 + 4096
MAX_CARD_IMAGES = 12
MAX_PIXELS = 16_000_000
MAX_EDGE = 8192
MAX_TOTAL_PIXELS = 128_000_000
MAX_FRAMES = 256
ASSET_ID = re.compile(r"[0-9a-f]{32}")
ROLES = ("reference", "portrait", "other")
IMAGE_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}
META = "id, filename, role, mime, width, height, size"


def image_upload(obj):
    filename = obj.get("filename")
    role = obj.get("role")
    encoded = obj.get("data")
    if type(filename) is not str or not 1 <= len(filename) <= 200 or not filename.isprintable():
        raise ValueError("请提供有效的图片文件名，最多 200 字")
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename or filename in (".", ".."):
        raise ValueError("请提供有效的图片文件名")
    if role not in ROLES:
        raise ValueError("请选择人设图、立绘或其他素材")
    if type(encoded) is not str or not 0 < len(encoded) <= MAX_BASE64:
        raise ValueError("请选择一张不超过 8 MiB 的图片")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("图片上传数据无效") from exc
    if not 0 < len(raw) <= MAX_IMAGE_BYTES:
        raise ValueError("请选择一张不超过 8 MiB 的图片")
    try:
        with Image.open(BytesIO(raw), formats=tuple(IMAGE_TYPES)) as image:
            mime = IMAGE_TYPES[image.format]
            width, height = image.size
            check_dimensions(width, height)
            image.verify()
        with Image.open(BytesIO(raw), formats=tuple(IMAGE_TYPES)) as image:
            pixels = 0
            while True:
                check_dimensions(*image.size)
                pixels += image.width * image.height
                if pixels > MAX_TOTAL_PIXELS or image.tell() >= MAX_FRAMES:
                    raise ValueError("动图帧数或总像素超过限制")
                image.load()
                try:
                    image.seek(image.tell() + 1)
                except EOFError:
                    break
    except (OSError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise ValueError("图片已损坏，或格式不是 PNG、JPEG、WebP、GIF") from exc
    return {"id": uuid4().hex, "filename": filename, "role": role, "mime": mime,
            "width": width, "height": height, "size": len(raw)}, raw


def check_dimensions(width, height):
    if not (0 < width <= MAX_EDGE and 0 < height <= MAX_EDGE and width * height <= MAX_PIXELS):
        raise ValueError("图片单边最多 8192 像素，每帧最多 1600 万像素")


class CardAssets:
    def __init__(self, data):
        self.file = data / "card_assets.sqlite3"
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS card_assets (
                kind TEXT NOT NULL, card TEXT NOT NULL, id TEXT NOT NULL,
                filename TEXT NOT NULL, role TEXT NOT NULL, mime TEXT NOT NULL,
                width INTEGER NOT NULL, height INTEGER NOT NULL, size INTEGER NOT NULL, content BLOB NOT NULL,
                PRIMARY KEY(kind, card, id)
            )""")

    def _connect(self):
        db = sqlite3.connect(self.file)
        db.row_factory = sqlite3.Row
        return db

    def groups(self):
        groups = {}
        with closing(self._connect()) as db:
            for row in db.execute(f"SELECT kind, card, {META} FROM card_assets ORDER BY rowid"):
                values = dict(row)
                scope = (values.pop("kind"), values.pop("card"))
                groups.setdefault(scope, []).append(values)
        return groups

    def _list(self, db, kind, card):
        return [dict(row) for row in db.execute(
            f"SELECT {META} FROM card_assets WHERE kind=? AND card=? ORDER BY rowid", (kind, card))]

    def list(self, kind, card):
        with closing(self._connect()) as db:
            return self._list(db, kind, card)

    def add(self, kind, card, metadata, raw):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = self._list(db, kind, card)
            if len(current) >= MAX_CARD_IMAGES:
                raise ValueError("每张卡最多保存 12 张图片")
            db.execute(f"""INSERT INTO card_assets (kind, card, {META}, content)
                           VALUES (:kind, :card, :id, :filename, :role, :mime, :width, :height, :size, :content)""",
                       {**metadata, "kind": kind, "card": card, "content": raw})
            return current + [metadata]

    def _validate_id(self, asset):
        if type(asset) is not str or not ASSET_ID.fullmatch(asset):
            raise ValueError("图片 ID 无效")

    def read(self, kind, card, asset):
        self._validate_id(asset)
        with closing(self._connect()) as db:
            row = db.execute("SELECT content, mime FROM card_assets WHERE kind=? AND card=? AND id=?",
                             (kind, card, asset)).fetchone()
        if row is None:
            raise NotFound("找不到这张图片")
        return row["content"], row["mime"]

    def delete(self, kind, card, asset):
        self._validate_id(asset)
        with closing(self._connect()) as db, db:
            result = db.execute("DELETE FROM card_assets WHERE kind=? AND card=? AND id=?", (kind, card, asset))
            if not result.rowcount:
                raise NotFound("找不到这张图片")
            return self._list(db, kind, card)

    def delete_card(self, kind, card):
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM card_assets WHERE kind=? AND card=?", (kind, card))
