"""Editable source cards and module casts. Saves resolve these to immutable definitions."""

import json
import re
from copy import deepcopy
from threading import RLock
from uuid import uuid4

import yaml

from garden_engine.definitions import canonical, data_value, definition, stable_name
from garden_eval.api import encode
from garden_eval.templates import (ID, fields, load_template, parse_template, validate_card, validate_custom_fields,
                                   validate_public_profile)

from .card_assets import CardAssets, image_upload
from .runtime import atomic_text, utc


SOURCE_ID = re.compile(r"[a-z][a-z0-9_-]{0,95}")
PERSONA_ID = re.compile(r"[a-f0-9]{32}")
PERSONA_PREFIX = "persona-"
PROFILE_LIMITS = {"name": 60, "nickname": 60, "identity": 240, "species": 80, "gender": 30,
                  "appearance": 4000, "personality": 4000, "background": 4000}
NOTES_LIMIT = 4000
PERSONA_LIMITS = {**PROFILE_LIMITS, "notes": NOTES_LIMIT}
CHARACTER_LIMITS = {**PROFILE_LIMITS, "appearance": 16000, "personality": 16000, "background": 16000,
                    "player_address": 60, "player_calls_character": 60, "player_relationship": 400}
TIME_MODES = ("realistic", "dreamlike")
MODULE_WORLD_FIELDS = ("premise", "era", "culture", "technology_and_magic", "atmosphere")
PACKAGE_FORMAT = "garden_module"
PACKAGE_VERSION = "1.0"
CCV3_TEXT_FIELDS = ("name", "description", "personality", "scenario", "first_mes", "mes_example",
                   "creator_notes", "system_prompt", "post_history_instructions", "creator", "character_version")
CCV3_LIST_FIELDS = ("alternate_greetings", "group_only_greetings", "tags")
MAX_CATALOG_BODY = 2 * 1024 * 1024
MAX_CARD_BYTES = 250_000
MAX_V3_BYTES = 512 * 1024
EMPTY_PERSONALITY = "按角色的描述和经历行动。"
V3_GARDEN_FIELDS = ("identity", "species", "gender", "appearance", "background", "speech_style", "communication",
                    "player_address", "player_calls_character", "player_relationship", "intimacy_response", "custom_fields")
SOUNDSEA_EXTENSION = "soundsea"


def text_field(value, name, limit, *, required=False):
    if type(value) is not str or len(value) > limit:
        raise ValueError(f"{name} 需要不超过 {limit} 字的文字")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{name} 必填")
    return value


def source_id(value, kind):
    if type(value) is not str or not SOURCE_ID.fullmatch(value):
        raise ValueError(f"{kind} ID 无效")
    return value


def bounded_data(value, limit):
    value = data_value(value)
    if len(canonical(value).encode("utf-8")) > limit:
        raise ValueError("资源超过大小限制")
    return value


def native_template(template, kind):
    fields(template, {"schema_version": str}, kind)
    if template["schema_version"] != "0.1":
        raise ValueError("资源需要 Garden 定义格式 0.1")
    template = bounded_data(without_notes(template), MAX_CARD_BYTES)
    if "custom_fields" in template:
        template["custom_fields"] = validate_custom_fields(template["custom_fields"])
    validate_card(template, kind, draft=False)
    return template


def without_notes(obj):
    return {field: value for field, value in obj.items() if field != "notes"}


def card_view(id_, entry):
    template = entry["template"]
    profile = template.get("public_profile", {})
    return {"id": id_, "builtin": entry.get("builtin", False), "template": template, "assets": [],
            "private_exchange": SOUNDSEA_EXTENSION in entry.get("ccv3", {}).get("extensions", {}),
            "name": template["name"], "nickname": template.get("nickname", ""),
            "notes": entry.get("notes", ""), "identity": template.get("identity", ""),
            "species": template.get("species", ""), "gender": profile.get("gender", ""),
            "appearance": template["appearance"]["description"],
            "personality": template["core_personality"], "background": template["background"],
            "player_address": template.get("player_address", ""),
            "player_calls_character": template.get("player_calls_character", ""),
            "player_relationship": template.get("player_relationship", ""),
            "intimacy_response": template.get("intimacy_response", ""),
            "custom_fields": template.get("custom_fields", [])}


def module_view(id_, entry):
    mod = entry["mod"]
    world = mod["world"]
    opening = mod["opening"]
    inventory = opening.get("inventory", {})
    places = mod.get("locations", [])
    residents = mod.get("residents", [])
    items = mod.get("items", [])
    item_rows = [{"id": item["id"], "name": item["name"], "held": inventory.get(item["id"], 0),
                  "location_id": item.get("pickup", {}).get("location_id"),
                  "quantity": item.get("pickup", {}).get("quantity", 0)} for item in items]
    return {"id": id_, "builtin": entry.get("builtin", False), "manifest": mod["manifest"],
            "world": {key: world[key] for key in MODULE_WORLD_FIELDS if type(world.get(key)) is str},
            "tendencies": mod.get("narrative", {}).get("tendencies", []), "visual_style": mod["visual"]["style"],
            "cast": entry["cast"], "player_card_id": entry.get("player_card_id"), "opening": opening["text"],
            "opening_location_id": opening.get("location_id"),
            "locations": [{"id": place["id"], "name": place["name"]} for place in places
                          if place.get("visibility", "public") == "public"],
            "location_entries": [{"id": place["id"], "name": place["name"], "public": place.get("visibility", "public") == "public",
                                  "description": place["description"] if isinstance(place.get("description"), str) else "",
                                  "links": [{"to": target, "kind": place.get("exit_types", {}).get(target, "walk")}
                                            for target in place.get("neighbors", [])],
                                  "delete_effects": location_delete_effects(entry, place["id"])} for place in places],
            "residents": [{"id": row["id"], "name": row["name"], "location_id": row.get("location_id")} for row in residents],
            "items": [{**row, "public": item.get("visibility", "public") == "public"} for row, item in zip(item_rows, items)],
            "initial_items": [row for row in item_rows if row["quantity"] or row["held"]],
            "text": yaml.safe_dump(mod, allow_unicode=True, sort_keys=False),
            "time_mode": mod.get("calendar", {}).get("time_mode")}


def location_delete_effects(entry, id_):
    mod, player = entry["mod"], entry["player"]
    opening = mod["opening"]
    effects = []
    if opening.get("location_id") == id_ or player.get("initial_location_id") == id_:
        effects.append("开场地点")
    if any(row.get("location_id") == id_ for row in (*entry["cast"], *mod.get("residents", []))):
        effects.append("人物初始地点")
    if id_ in opening.get("known_locations", []) or any(
        id_ in place.get("neighbors", []) or place.get("parent_id") == id_ for place in mod.get("locations", [])
    ):
        effects.append("地图连接或地点层级")
    if any(item.get("pickup", {}).get("location_id") == id_ for item in mod.get("items", [])):
        effects.append("物品摆放")
    return effects


def add_module_location(mod, name):
    name = text_field(name, "地点名称", 120, required=True)
    places = mod.setdefault("locations", [])
    if type(places) is not list:
        raise ValueError("地点定义需要列表")
    for place in places:
        fields(place, {"id": str, "name": str}, "地点")
        if stable_name(place["name"]) == stable_name(name):
            if place.get("visibility", "public") != "public":
                raise ValueError("已有同名的隐藏地点，请另取名称")
            return place["id"]
    id_ = "place-" + uuid4().hex
    places.append({"id": id_, "name": name, "neighbors": []})
    return id_


def update_module_locations(mod, changes):
    if type(changes) is not list:
        raise ValueError("地点修改需要列表")
    places = {place["id"]: place for place in mod.get("locations", [])}
    for row in changes:
        fields(row, {"id": str}, "地点")
        place = places.get(row["id"])
        if place is None:
            raise ValueError("找不到要编辑的地点")
        if "description" in row:
            description = text_field(row["description"], "地点描述", 2000)
            if description:
                place["description"] = description
            else:
                place.pop("description", None)
        if "links" in row:
            if type(row["links"]) is not list:
                raise ValueError("地点路线需要列表")
            connections = {}
            for link in row["links"]:
                fields(link, {"to": str, "kind": str}, "地点路线")
                target, kind = link["to"], link["kind"]
                if target not in places or target == row["id"] or target in connections or kind not in {"walk", "portal", "pocket"}:
                    raise ValueError("路线需要不同的有效地点和通行方式，同一方向只需添加一次")
                connections[target] = kind
            place["neighbors"] = list(connections)
            place["exit_types"] = {target: kind for target, kind in connections.items() if kind != "walk"}
            place["visible_exits"] = list(connections)


def delete_module_location(entry, id_):
    if type(id_) is not str or not ID.fullmatch(id_):
        raise ValueError("地点 ID 无效")
    mod = entry["mod"]
    places = mod.get("locations", [])
    if not any(place["id"] == id_ for place in places):
        return
    opening = mod["opening"]
    mod["locations"] = [place for place in places if place["id"] != id_]
    for place in mod["locations"]:
        for field in ("neighbors", "visible_exits"):
            if id_ in place.get(field, []):
                place[field] = [neighbor for neighbor in place[field] if neighbor != id_]
        if "exit_types" in place:
            place["exit_types"].pop(id_, None)
        if place.get("parent_id") == id_:
            place.pop("parent_id")
    if id_ in opening.get("known_locations", []):
        opening["known_locations"] = [place for place in opening["known_locations"] if place != id_]
    for row in (opening, *entry["cast"], *mod.get("residents", [])):
        if row.get("location_id") == id_:
            row["location_id"] = None
    if entry["player"].get("initial_location_id") == id_:
        entry["player"]["initial_location_id"] = None
    for item in mod.get("items", []):
        if item.get("pickup", {}).get("location_id") == id_:
            item.pop("pickup")


def delete_module_items(mod, ids):
    if type(ids) is not list or any(type(id_) is not str or not ID.fullmatch(id_) for id_ in ids):
        raise ValueError("物品 ID 无效")
    removed = set(ids)
    mod["items"] = [item for item in mod.get("items", []) if item["id"] not in removed]
    inventory = mod["opening"].get("inventory", {})
    for id_ in removed:
        inventory.pop(id_, None)


def set_initial_items(mod, rows):
    if type(rows) is not list:
        raise ValueError("开场物品需要列表")
    items = mod.setdefault("items", [])
    if type(items) is not list:
        raise ValueError("物品定义需要列表")
    by_id, prior_pickups = {}, {}
    for item in items:
        fields(item, {"id": str, "name": str}, "物品")
        previous = item.pop("pickup", None)
        if type(previous) is dict:
            prior_pickups[item["id"]] = previous
        by_id[item["id"]] = item
    inventory, seen = {}, set()
    for row in rows:
        fields(row, {"id": str, "name": str, "held": int, "quantity": int, "location_id": (str, type(None))}, "开场物品")
        id_, site, held, quantity = (row[field] for field in ("id", "location_id", "held", "quantity"))
        if not ID.fullmatch(id_) or not 0 <= held <= 999 or not 0 <= quantity <= 999 or bool(site) != bool(quantity):
            raise ValueError("背包数量可填 0–999。选择摆放地点时，摆放数量需要 1–999")
        name = text_field(row["name"], "物品名称", 120, required=True)
        item = by_id.get(id_)
        if item is None:
            item = {"id": id_, "name": name}
            items.append(item)
            by_id[id_] = item
        if item["id"] in seen:
            raise ValueError("同一开场物品只需填写一行")
        if item.get("visibility", "public") != "public" and (held or site):
            raise ValueError("开场物品需要公开可见")
        seen.add(item["id"])
        item["name"] = name
        if held:
            inventory[item["id"]] = held
        if site:
            prior = prior_pickups.get(item["id"], {})
            item["pickup"] = {**prior, "location_id": site, "quantity": quantity}
            if (site, quantity) != (prior.get("location_id"), prior.get("quantity")):
                item["pickup"]["visible_on_arrival"] = True
    if inventory:
        mod["opening"]["inventory"] = inventory
    else:
        mod["opening"].pop("inventory", None)


def v3_data(document):
    fields(document, {"spec": str, "spec_version": str, "data": dict}, "角色卡")
    if document["spec"] != "chara_card_v3" or document["spec_version"] != "3.0":
        raise ValueError("请选择 Character Card V3（3.0）JSON 文件")
    value = bounded_data(document["data"], MAX_V3_BYTES)
    fields(value, {"name": str}, "data")
    fields(value, {name: str for name in CCV3_TEXT_FIELDS if name in value}, "data")
    fields(value, {name: list for name in CCV3_LIST_FIELDS if name in value}, "data")
    if any(type(item) is not str for name in CCV3_LIST_FIELDS for item in value.get(name, [])):
        raise ValueError("V3 标签与问候语需要文字列表")
    if "extensions" in value:
        fields(value, {"extensions": dict}, "data")
        if SOUNDSEA_EXTENSION in value["extensions"]:
            exchange = fields(value["extensions"][SOUNDSEA_EXTENSION],
                              {"version": str, "source": dict}, "extensions.soundsea")
            origin = fields(exchange["source"], {"card_id": str}, "extensions.soundsea.source")
            text_field(origin["card_id"], "源卡 ID", 160, required=True)
            if "revision" in origin:
                text_field(origin["revision"], "源卡版本", 160, required=True)
    return v3_without_notes(value)


def v3_without_notes(source):
    source = without_notes(source)
    extensions = source.get("extensions", {})
    garden = extensions.get("garden")
    if isinstance(garden, dict) and "notes" in garden:
        source["extensions"] = {**extensions, "garden": without_notes(garden)}
    return source


def description_for(appearance, background):
    return "\n\n".join(filter(None, (appearance, background)))


class Catalog:
    def __init__(self, root, data, builtin_sources):
        self.root = root
        self.file = data / "authoring.json"
        self.persona_folder = data / "personas"
        self.builtin_sources = builtin_sources
        self.lock = RLock()
        self.assets = CardAssets(data)

    def _local(self):
        if self.file.is_file():
            local = json.loads(self.file.read_text(encoding="utf-8"))
            for entry in local["characters"].values():
                template = entry["template"]
                template.pop("notes", None)
                if "ccv3" in entry:
                    entry["ccv3"] = v3_without_notes(entry["ccv3"])
                    nickname = entry["ccv3"].get("nickname")
                    if isinstance(nickname, str) and len(nickname) <= CHARACTER_LIMITS["nickname"]:
                        template.setdefault("nickname", nickname.strip())
            for entry in local["modules"].values():
                entry["player"].pop("notes", None)
            return local
        return {"modules": {}, "characters": {}}

    def _write(self, local):
        atomic_text(self.file, encode(local))

    def _entries(self, local):
        modules, characters = {}, {}
        for id_, (mod, source_cards, player) in self.builtin_sources().items():
            cast = []
            for card in source_cards:
                actor_id = card["card_id"]
                card_id = f"builtin-{id_}-{actor_id}"
                characters[card_id] = {"builtin": True, "template": without_notes(card)}
                cast.append({"actor_id": actor_id, "card_id": card_id, "location_id": card.get("initial_location_id")})
            modules[id_] = {"builtin": True, "mod": mod, "cast": cast, "player": without_notes(player)}
        return {**modules, **local["modules"]}, {**characters, **local["characters"]}

    def library(self):
        with self.lock:
            modules, characters = self._entries(self._local())
            assets = self.assets.groups()
            personas = [{**p, "assets": assets.get(("self", p["id"]), [])} for p in self.personas(include_notes=True)]
            npcs = [{**card_view(id_, entry), "assets": assets.get(("npc", id_), [])}
                    for id_, entry in characters.items()]
            options = [{"id": PERSONA_PREFIX + p["id"], "name": p["name"], "nickname": p["nickname"],
                        "kind": "self", "builtin": False} for p in personas]
            options.extend({"id": c["id"], "name": c["name"], "nickname": c["nickname"],
                            "kind": "npc", "builtin": c["builtin"]} for c in npcs)
            return {"personas": personas, "characters": npcs, "card_options": options,
                    "modules": [module_view(id_, entry) for id_, entry in modules.items()]}

    def _card_sources(self, characters):
        return {**characters, **{PERSONA_PREFIX + p["id"]: {"persona": p} for p in self.personas()}}

    def _check_asset_card(self, kind, id_):
        if kind == "self":
            if not self._persona_file(id_).is_file():
                raise ValueError("找不到这张自设卡")
        elif kind == "npc":
            _, characters = self._entries(self._local())
            self._character(characters, id_)
        else:
            raise ValueError("请选择自设卡或角色卡")

    def upload_asset(self, obj):
        kind, id_ = obj.get("kind"), obj.get("card")
        metadata, raw = image_upload(obj)
        with self.lock:
            self._check_asset_card(kind, id_)
            return {"assets": self.assets.add(kind, id_, metadata, raw)}

    def read_asset(self, kind, id_, asset):
        with self.lock:
            self._check_asset_card(kind, id_)
            return self.assets.read(kind, id_, asset)

    def delete_asset(self, obj):
        kind, id_ = obj.get("kind"), obj.get("card")
        with self.lock:
            self._check_asset_card(kind, id_)
            return {"assets": self.assets.delete(kind, id_, obj.get("asset"))}

    def demos(self):
        with self.lock:
            modules, characters = self._entries(self._local())
            sources = self._card_sources(characters)
            demos = []
            for entry in modules.values():
                id_ = entry.get("player_card_id")
                source = sources.get(id_, {})
                card = source.get("persona", source.get("template", {}))
                label = {"name": card["name"], "nickname": card.get("nickname", "")} if card else None
                demos.append({**entry["mod"]["manifest"], "builtin": entry.get("builtin", False),
                              "player_card_id": id_, "player_card": label})
            return demos

    def resolve(self, id_, *, player_override=None):
        with self.lock:
            modules, characters = self._entries(self._local())
            entry = self._module(modules, id_)
            sources = self._card_sources(characters)
            if player_override is not None:
                entry = {**entry, "player_card_id": self._player_reference(player_override)}
            return entry["mod"], self._cast_templates(entry["cast"], sources), self._default_player(entry, sources)

    @staticmethod
    def _player_reference(id_):
        if type(id_) is str and PERSONA_ID.fullmatch(id_):
            return PERSONA_PREFIX + id_
        return id_

    def player_card_template(self, id_, base):
        with self.lock:
            _, characters = self._entries(self._local())
            source = self._character(self._card_sources(characters), self._player_reference(id_))
            return self._player_template(source, base)

    def _persona_file(self, id_):
        if type(id_) is not str or not PERSONA_ID.fullmatch(id_):
            raise ValueError("自设卡 ID 无效")
        return self.persona_folder / (id_ + ".json")

    def _read_persona(self, path):
        info = json.loads(path.read_text(encoding="utf-8"))
        return {"id": path.stem, **{name: info.get(name, "") for name in PERSONA_LIMITS},
                "custom_fields": info.get("custom_fields", [])}

    def personas(self, *, include_notes=False):
        with self.lock:
            personas = [self._read_persona(path) for path in sorted(self.persona_folder.glob("*.json"))
                        if PERSONA_ID.fullmatch(path.stem)]
            return personas if include_notes else [without_notes(persona) for persona in personas]

    def save_persona(self, obj):
        with self.lock:
            id_ = obj.get("id")
            if id_ is None:
                id_, previous = uuid4().hex, {}
            else:
                path = self._persona_file(id_)
                if not path.is_file():
                    raise ValueError("找不到这张自设卡")
                previous = self._read_persona(path)
            values = {name: text_field(obj.get(name, previous.get(name, "")), name, limit, required=name == "name")
                      for name, limit in PERSONA_LIMITS.items()}
            custom = validate_custom_fields(obj.get("custom_fields", previous.get("custom_fields", [])))
            persona = {"id": id_, **values, "custom_fields": custom}
            modules, characters = self._entries(self._local())
            sources = self._card_sources(characters)
            reference = PERSONA_PREFIX + id_
            sources[reference] = {"persona": without_notes(persona)}
            self._validate_used_card(reference, modules, sources)
            self.persona_folder.mkdir(exist_ok=True)
            atomic_text(self._persona_file(id_), encode(persona))
            return {**persona, "assets": self.assets.list("self", id_)}

    def delete_persona(self, id_):
        with self.lock:
            path = self._persona_file(id_)
            if not path.is_file():
                raise ValueError("找不到这张自设卡")
            modules, _ = self._entries(self._local())
            self._require_unused(PERSONA_PREFIX + id_, modules)
            path.unlink()
            self.assets.delete_card("self", id_)
        return {"ok": True}

    def _character(self, characters, id_):
        if source_id(id_, "角色卡") not in characters:
            raise ValueError("找不到这张角色卡")
        return characters[id_]

    def _character_template(self):
        return load_template(self.root / "templates/character_template.yaml")

    def _edit_card(self, template, obj):
        values = {name: text_field(obj[name], name, CHARACTER_LIMITS[name], required=name == "name")
                  for name in CHARACTER_LIMITS if name in obj}
        profile = template.get("public_profile", {}).copy()
        for name in ("name", "nickname", "identity", "species", "background", "player_address", "player_calls_character",
                     "player_relationship"):
            if name in values:
                if name == "identity" and profile.get(name) == template.get(name):
                    if len(values[name]) <= 60:
                        profile[name] = values[name]
                    else:
                        profile.pop(name, None)
                template[name] = values[name]
        if "gender" in values:
            profile["gender"] = values["gender"]
        if profile:
            template["public_profile"] = validate_public_profile(profile)
        if "appearance" in values:
            template["appearance"]["description"] = values["appearance"]
        if "personality" in values:
            template["core_personality"] = values["personality"]
        if "speech_style" in obj:
            template["speech_style"] = text_field(obj["speech_style"], "说话方式", 4000)
        if "intimacy_response" in obj:
            template["intimacy_response"] = text_field(obj["intimacy_response"], "亲密行为反应", 2400)
        if "custom_fields" in obj:
            template["custom_fields"] = obj["custom_fields"]
        if "communication" in obj:
            communication = obj["communication"]
            form = template.get("life_form", {}).copy()
            if communication is None:
                form.pop("communication", None)
            elif type(communication) is list and len(communication) <= 20:
                form["communication"] = [text_field(line, "沟通方式", 120, required=True) for line in communication]
            else:
                raise ValueError("沟通方式需要最多 20 条文字")
            if form:
                template["life_form"] = form
            else:
                template.pop("life_form", None)
        if not template["core_personality"] and (template["background"] or template["appearance"]["description"]):
            template["core_personality"] = EMPTY_PERSONALITY
        return native_template(template, "character")

    def _used_by(self, id_, modules):
        return [entry for entry in modules.values() if entry.get("player_card_id") == id_
                or any(slot["card_id"] == id_ for slot in entry["cast"])]

    def _validate_used_card(self, id_, modules, sources):
        for entry in self._used_by(id_, modules):
            self._validate_module(entry, sources)

    def _require_unused(self, id_, modules):
        used_by = [entry["mod"]["manifest"]["name"] for entry in self._used_by(id_, modules)]
        if used_by:
            raise ValueError("人设卡正在被模组引用：" + "、".join(used_by))

    def save_character(self, obj):
        with self.lock:
            local = self._local()
            modules, characters = self._entries(local)
            id_ = obj.get("id")
            if id_ is None:
                id_ = "card-" + uuid4().hex
                entry = {"template": self._character_template()}
                entry["template"]["card_id"] = id_
            else:
                entry = self._character(characters, id_)
                if entry.get("builtin"):
                    raise ValueError("请先复制内置角色卡再编辑")
            entry["template"] = self._edit_card(entry["template"], obj)
            if "notes" in obj:
                entry["notes"] = text_field(obj["notes"], "备注", NOTES_LIMIT)
            characters[id_] = entry
            self._validate_used_card(id_, modules, self._card_sources(characters))
            local["characters"][id_] = entry
            self._write(local)
            return {**card_view(id_, entry), "assets": self.assets.list("npc", id_)}

    def copy_character(self, id_):
        with self.lock:
            local = self._local()
            _, characters = self._entries(local)
            entry = deepcopy(self._character(characters, id_))
            id_ = "card-" + uuid4().hex
            entry.pop("builtin", None)
            template = entry["template"]
            template.update(card_id=id_, name=template["name"][:55] + " · 副本")
            local["characters"][id_] = entry
            self._write(local)
            return card_view(id_, entry)

    def delete_character(self, id_):
        with self.lock:
            local = self._local()
            modules, characters = self._entries(local)
            if self._character(characters, id_).get("builtin"):
                raise ValueError("内置角色卡由项目维护")
            self._require_unused(id_, modules)
            del local["characters"][id_]
            self._write(local)
            self.assets.delete_card("npc", id_)
        return {"ok": True}

    def import_character(self, document):
        source = v3_data(document)
        id_ = "card-" + uuid4().hex
        template = self._character_template()
        template["card_id"] = id_
        edits = {"name": source["name"], "background": source.get("description", ""),
                 "personality": source.get("personality", "") or EMPTY_PERSONALITY}
        if source.get("nickname") is not None:
            edits["nickname"] = source["nickname"]
        extension = source.get("extensions", {}).get("garden")
        if type(extension) is dict and extension.get("version") == PACKAGE_VERSION:
            edits.update({field: extension[field] for field in V3_GARDEN_FIELDS if field in extension})
            appearance = edits.get("appearance", "")
            background = edits["background"]
            if (type(appearance) is not str or type(background) is not str
                    or description_for(appearance, background) != source.get("description", "")):
                edits["background"] = source.get("description", "")
                edits.pop("appearance", None)
        template = self._edit_card(template, edits)
        with self.lock:
            local = self._local()
            entry = {"template": template, "ccv3": source}
            local["characters"][id_] = entry
            self._write(local)
            return card_view(id_, entry)

    def export_character(self, id_):
        with self.lock:
            _, characters = self._entries(self._local())
            entry = self._character(characters, id_)
            template = entry["template"]
            source = {name: "" for name in CCV3_TEXT_FIELDS}
            source.update((name, []) for name in CCV3_LIST_FIELDS)
            source.update(extensions={})
            source.update(entry.get("ccv3", {}))
            appearance = template["appearance"]["description"]
            source.update(name=template["name"], description=description_for(appearance, template["background"]),
                          personality=template["core_personality"] if template["core_personality"] != EMPTY_PERSONALITY else "")
            if template.get("nickname"):
                source["nickname"] = template["nickname"]
            elif "nickname" in template:
                source.pop("nickname", None)
            local_fields = {"identity": template.get("identity"), "species": template.get("species"),
                            "gender": template.get("public_profile", {}).get("gender"), "appearance": appearance,
                            "speech_style": template.get("speech_style"), "player_address": template.get("player_address"),
                            "player_calls_character": template.get("player_calls_character"),
                            "player_relationship": template.get("player_relationship"),
                            "intimacy_response": template.get("intimacy_response"),
                            "custom_fields": template.get("custom_fields")}
            local_fields = {field: value for field, value in local_fields.items() if value}
            communication = template.get("life_form", {}).get("communication")
            if communication is not None:
                local_fields["communication"] = communication
            if local_fields or "garden" in source["extensions"]:
                garden = source["extensions"].get("garden")
                extras = {field: value for field, value in garden.items()
                          if field not in V3_GARDEN_FIELDS} if isinstance(garden, dict) else {}
                source["extensions"] = {**source["extensions"], "garden": {**extras, "version": PACKAGE_VERSION,
                                         "background": template["background"], **local_fields}}
            return {"spec": "chara_card_v3", "spec_version": "3.0", "data": bounded_data(source, MAX_V3_BYTES)}

    def _module(self, modules, id_):
        if source_id(id_, "模组") not in modules:
            raise ValueError("找不到这个模组")
        return modules[id_]

    def _cast(self, slots, sources):
        if type(slots) is not list or len(slots) > 32:
            raise ValueError("预设角色需要列表，最多 32 张")
        used_actors, used_cards, cast = set(), set(), []
        for slot in slots:
            fields(slot, {"card_id": str}, "预设角色")
            card_id = slot["card_id"]
            self._character(sources, card_id)
            actor_id = slot.get("actor_id")
            if actor_id is None:
                actor_id = "actor-" + uuid4().hex
            source_id(actor_id, "开场角色")
            location = slot.get("location_id")
            if location is not None and (type(location) is not str or not ID.fullmatch(location)):
                raise ValueError("开场角色的位置 ID 无效")
            if actor_id in used_actors or card_id in used_cards:
                raise ValueError("预设角色不能重复")
            used_actors.add(actor_id)
            used_cards.add(card_id)
            cast.append({"actor_id": actor_id, "card_id": card_id, "location_id": location})
        return cast

    def _cast_templates(self, cast, sources):
        return [{**self._role_source(sources, slot["card_id"])["template"],
                 "card_id": slot["actor_id"], "initial_location_id": slot.get("location_id")}
                for slot in cast]

    def _role_source(self, sources, id_):
        source = self._character(sources, id_)
        if "persona" not in source:
            return source
        persona = without_notes(source["persona"])
        template = self._character_template()
        template["card_id"] = id_
        return {"template": self._edit_card(template, {**persona, "personality": persona["personality"] or EMPTY_PERSONALITY})}

    def _player_template(self, source, base):
        if "persona" in source:
            profile = source["persona"]
        else:
            card = source["template"]
            profile = {**card, "appearance": card["appearance"]["description"],
                       "personality": card["core_personality"], "gender": card.get("public_profile", {}).get("gender", "")}
        own_fields = ("name", "nickname", "identity", "species", "gender", "appearance", "background")
        player = {**base, **{field: profile.get(field, "") for field in own_fields if type(profile.get(field, "")) is str},
                  "personality_optional": profile["personality"], "custom_fields": profile.get("custom_fields", [])}
        if not player["identity"]:
            player["identity"] = base["identity"]
        return native_template(player, "player")

    def _default_player(self, entry, sources):
        id_ = entry.get("player_card_id")
        if id_ is None:
            return entry["player"]
        if any(slot["card_id"] == id_ for slot in entry["cast"]):
            raise ValueError("玩家与开场角色不能使用同一张人设卡")
        return self._player_template(self._character(sources, id_), entry["player"])

    def _validate_module(self, entry, sources):
        mod = entry["mod"]
        fields(mod, {"opening": dict}, "模组")
        start = utc().isoformat(timespec="seconds") if mod["opening"].get("start_time") is None else None
        definition(mod, self._cast_templates(entry["cast"], sources), self._default_player(entry, sources), start=start,
                   allow_empty_cast=True)

    def _edit_module(self, mod, obj, id_):
        fields(mod, {"manifest": dict, "opening": dict, "world": dict, "visual": dict}, "模组")
        manifest = mod["manifest"]
        manifest["mod_id"] = id_
        if "name" in obj:
            manifest["name"] = text_field(obj["name"], "模组名称", 120, required=True)
        if "description" in obj:
            manifest["description"] = text_field(obj["description"], "模组简介", 500)
        world_changes = {key: obj[key] for key in MODULE_WORLD_FIELDS if key in obj}
        fields(world_changes, dict.fromkeys(world_changes, str), "世界设定")
        mod["world"].update({key: value.strip() for key, value in world_changes.items()})
        if "tendencies" in obj:
            narrative = mod.setdefault("narrative", {"dramatic_tension": None, "negative_event_probability": None})
            fields(mod, {"narrative": dict}, "模组")
            narrative["tendencies"] = obj["tendencies"]
        if "visual_style" in obj:
            mod["visual"]["style"] = text_field(obj["visual_style"], "美术风格", MAX_CARD_BYTES, required=True)
        if "opening" in obj:
            mod["opening"]["text"] = text_field(obj["opening"], "开场叙述", 12000, required=True)
        if "opening_location_id" in obj:
            id_value = obj["opening_location_id"]
            if id_value is not None and (type(id_value) is not str or not ID.fullmatch(id_value)):
                raise ValueError("请选择有效的开场地点")
            mod["opening"]["location_id"] = id_value
        if "new_location" in obj:
            add_module_location(mod, obj["new_location"])
        if "new_opening_location" in obj:
            mod["opening"]["location_id"] = add_module_location(mod, obj["new_opening_location"])
        if "location_updates" in obj:
            update_module_locations(mod, obj["location_updates"])
        if "initial_items" in obj:
            set_initial_items(mod, obj["initial_items"])
        if "deleted_item_ids" in obj:
            delete_module_items(mod, obj["deleted_item_ids"])
        if "new_resident" in obj:
            resident = fields(obj["new_resident"], {"name": str, "location_id": (str, type(None))}, "居民")
            name = text_field(resident["name"], "居民名称", 120, required=True)
            mod.setdefault("residents", []).append({"id": "resident-" + uuid4().hex, "name": name,
                                                   "location_id": resident["location_id"], "visibility": "public"})
        if "deleted_resident_id" in obj:
            resident_id = obj["deleted_resident_id"]
            if type(resident_id) is not str or not ID.fullmatch(resident_id):
                raise ValueError("居民 ID 无效")
            mod["residents"] = [resident for resident in mod.get("residents", []) if resident["id"] != resident_id]
        if "time_mode" in obj:
            mode = obj["time_mode"]
            if mode is not None and mode not in TIME_MODES:
                raise ValueError("请选择模组时间模式")
            if mode is None and "calendar" in mod:
                fields(mod, {"calendar": dict}, "模组")
                mod["calendar"].pop("time_mode", None)
            elif mode is not None:
                calendar = mod.setdefault("calendar", {"timezone": "Asia/Shanghai", "time_scale": 1,
                                                       "sync_real_holidays": True})
                fields(mod, {"calendar": dict}, "模组")
                calendar["time_mode"] = mode
        return bounded_data(mod, MAX_CARD_BYTES)

    def save_module(self, obj):
        with self.lock:
            local = self._local()
            modules, characters = self._entries(local)
            id_ = obj.get("id")
            if id_ is None:
                id_ = "module-" + uuid4().hex
                player = load_template(self.root / "templates/player_template.yaml")
                player.update(name="旅人", identity="来到这里的访客")
                entry = {"mod": {}, "cast": [], "player": player}
            else:
                entry = self._module(modules, id_)
                if entry.get("builtin"):
                    raise ValueError("请先复制内置模组再编辑")
            if "text" in obj:
                if type(obj["text"]) is not str:
                    raise ValueError("模组内容需要 YAML 文本")
                mod = parse_template(obj["text"].encode("utf-8"))
            else:
                mod = entry["mod"]
            sources = self._card_sources(characters)
            entry = {"mod": self._edit_module(mod, obj, id_), "player": entry["player"],
                     "cast": self._cast(obj.get("cast", entry["cast"]), sources),
                     "player_card_id": obj.get("player_card_id", entry.get("player_card_id"))}
            if "deleted_location_id" in obj:
                delete_module_location(entry, obj["deleted_location_id"])
            self._validate_module(entry, sources)
            local["modules"][id_] = entry
            self._write(local)
            return module_view(id_, entry)

    def copy_module(self, id_):
        with self.lock:
            local = self._local()
            modules, characters = self._entries(local)
            entry = deepcopy(self._module(modules, id_))
            id_ = "module-" + uuid4().hex
            entry.pop("builtin", None)
            manifest = entry["mod"]["manifest"]
            entry["mod"] = self._edit_module(entry["mod"], {"name": manifest["name"][:115] + " · 副本"}, id_)
            self._validate_module(entry, self._card_sources(characters))
            local["modules"][id_] = entry
            self._write(local)
            return module_view(id_, entry)

    def delete_module(self, id_):
        with self.lock:
            local = self._local()
            modules, _ = self._entries(local)
            if self._module(modules, id_).get("builtin"):
                raise ValueError("内置模组由项目维护")
            del local["modules"][id_]
            self._write(local)
        return {"ok": True}

    def export_module(self, id_):
        with self.lock:
            modules, characters = self._entries(self._local())
            entry = self._module(modules, id_)
            sources = self._card_sources(characters)
            cards = {}
            for slot in entry["cast"]:
                card = self._role_source(sources, slot["card_id"])
                exported = {"template": card["template"]}
                if "ccv3" in card:
                    source = card["ccv3"]
                    extensions = source.get("extensions", {})
                    if SOUNDSEA_EXTENSION in extensions:
                        source = {**source, "extensions": {key: value for key, value in extensions.items()
                                                           if key != SOUNDSEA_EXTENSION}}
                    exported["ccv3"] = source
                cards[slot["card_id"]] = exported
            document = {"format": PACKAGE_FORMAT, "version": PACKAGE_VERSION, "module": entry["mod"],
                        "cast": entry["cast"], "cards": cards, "default_player": self._default_player(entry, sources)}
            return bounded_data(document, MAX_CATALOG_BODY - 1024)

    def import_module(self, document):
        fields(document, {"format": str, "version": str, "module": dict, "cast": list,
                          "cards": dict, "default_player": dict}, "模组包")
        if document["format"] != PACKAGE_FORMAT or document["version"] != PACKAGE_VERSION:
            raise ValueError("请选择 Garden 模组包 1.0")
        document = bounded_data(document, MAX_CATALOG_BODY - 1024)
        imported = document["cards"]
        if len(imported) > 32:
            raise ValueError("模组包最多包含 32 张预设角色卡")
        cast = self._cast(document["cast"], imported)
        if imported.keys() != {slot["card_id"] for slot in cast}:
            raise ValueError("模组包中的角色卡与引用不一致")
        cards = {}
        for slot in cast:
            source = fields(imported[slot["card_id"]], {"template": dict}, "角色卡")
            id_ = "card-" + uuid4().hex
            template = {**source["template"], "card_id": id_}
            entry = {"template": native_template(template, "character")}
            if "ccv3" in source:
                entry["ccv3"] = v3_data({"spec": "chara_card_v3", "spec_version": "3.0", "data": source["ccv3"]})
            cards[id_] = entry
            slot["card_id"] = id_
        id_ = "module-" + uuid4().hex
        entry = {"mod": self._edit_module(document["module"], {}, id_), "cast": cast,
                 "player": native_template(document["default_player"], "player")}
        self._validate_module(entry, cards)
        with self.lock:
            local = self._local()
            local["characters"].update(cards)
            local["modules"][id_] = entry
            self._write(local)
        return module_view(id_, entry)
