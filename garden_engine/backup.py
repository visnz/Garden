"""Versioned logical exports. ZIP inputs are read in place without extraction."""

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from uuid import uuid4

from .definitions import canonical, checksum
from .world import replay_records


FORMAT_VERSION = 1
PAYLOAD = ("definitions.json", "events.jsonl")
LIMIT = 12 * 1024 * 1024
MAX_EVENTS = 10000


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def open_json(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("备份 JSON 含重复字段")
        return obj

    return json.loads(raw, object_pairs_hook=unique)


def pack_save(store, owner, world):
    replay = store.load(owner, world)
    if len(replay.events) > MAX_EVENTS:
        raise ValueError("存档事件数量超过导出限制")
    data = {
        "definitions.json": canonical(replay.locked).encode("utf-8"),
        "events.jsonl": "".join(canonical(event) + "\n" for event in replay.events).encode("utf-8"),
    }
    manifest = {
        "format_version": FORMAT_VERSION, "source_world": world,
        "lineage": replay.lineage,
        "mod_hash": checksum(replay.locked["mod"]), "definition_hash": checksum(replay.locked),
        "version": replay.state["version"], "clock": replay.state["clock"], "lifecycle": replay.state["lifecycle"],
        "sha256": {name: sha(content) for name, content in data.items()},
    }
    data["manifest.json"] = canonical(manifest).encode("utf-8")
    if sum(map(len, data.values())) > LIMIT:
        raise ValueError("备份内容超过 12 MiB")
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, contents in data.items():
            archive.writestr(name, contents)
    return packed.getvalue(), manifest


def export_save(store, owner, world, destination):
    packed, manifest = pack_save(store, owner, world)
    with Path(destination).open("xb") as file:
        file.write(packed)
    return manifest


def read_save(path):
    source = io.BytesIO(path) if isinstance(path, bytes) else Path(path)
    size = len(path) if isinstance(path, bytes) else source.stat().st_size
    if size > LIMIT + 4096:
        raise ValueError("备份文件超过上限")
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if (len(entries) != 3 or set(archive.namelist()) != {*PAYLOAD, "manifest.json"}
                    or sum(info.file_size for info in entries) > LIMIT):
                raise ValueError("备份容器包含未知路径、重复成员或超过大小限制")
            files = {info.filename: archive.read(info) for info in entries}
        manifest = open_json(files["manifest.json"])
        if (type(manifest) is not dict or type(manifest.get("format_version")) is not int
                or manifest["format_version"] != FORMAT_VERSION
                or manifest.get("sha256") != {name: sha(files[name]) for name in PAYLOAD}):
            raise ValueError("备份版本或文件校验失败")
        locked = open_json(files["definitions.json"])
        lines = files["events.jsonl"].splitlines()
        if len(lines) > MAX_EVENTS:
            raise ValueError("备份事件数量超过上限")
        records = [open_json(line) for line in lines]
        if (manifest["mod_hash"] != checksum(locked["mod"])
                or manifest["definition_hash"] != checksum(locked)):
            raise ValueError("锁定定义校验失败")
        lineage = manifest.get("lineage")
        if type(lineage) is not str or not re.fullmatch("[a-f0-9]{32}", lineage):
            raise ValueError("存档来源 ID 无效")
        replay = replay_records(locked, records, lineage)
        if any(replay.state[k] != manifest[k] for k in ("version", "clock", "lifecycle")):
            raise ValueError("备份状态与事件回放不一致")
    except (zipfile.BadZipFile, RuntimeError, KeyError, OverflowError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError("备份损坏或格式不兼容") from exc
    return replay


def restore_save(store, owner, world, source):
    restored = read_save(source)
    if restored.state["lifecycle"] == "active":
        restored.append("restore-" + uuid4().hex, restored.state["version"], {"op": "lifecycle", "status": "sleeping"})
    return store.create(owner, world, restored.locked, restored.events, lineage=restored.lineage)
