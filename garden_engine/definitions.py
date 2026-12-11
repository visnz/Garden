"""Canonical, version-locked data snapshots for new Garden saves."""

import hashlib
import json
import re
import unicodedata
from copy import deepcopy
from datetime import date, datetime

from garden_eval.templates import ID, fields, load_template, validate_card, validate_mod, validate_style


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def checksum(data):
    return hashlib.sha256(canonical(data).encode("utf-8")).hexdigest()


def stable_name(name):
    return "".join(c for c in unicodedata.normalize("NFKC", name).casefold() if c.isalnum())


def data_value(data):
    """Keep definitions as plain finite JSON data and exclude credential fields."""
    if isinstance(data, dict):
        for key in data:
            if not isinstance(key, str) or re.sub("[^a-z]", "", key.lower()) in {
                "apikey", "apikeyenv", "authorization", "accesstoken", "refreshtoken",
                "secretkey", "password", "sessiontoken", "providerkey",
            }:
                raise ValueError("存档定义不能包含凭据字段")
        return {k: data_value(v) for k, v in data.items()}
    if isinstance(data, list):
        return [data_value(v) for v in data]
    if isinstance(data, (datetime, date)):
        return data.isoformat()
    if data is None or type(data) in (bool, str, int, float):
        return data
    raise ValueError("定义只接受普通 JSON 数据")


def aware_time(value):
    if type(value) is not str:
        raise ValueError("模拟起点需要带时区的 ISO 时间")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("模拟起点需要带时区的 ISO 时间") from exc
    if moment.utcoffset() is None:
        raise ValueError("模拟起点需要带时区的 ISO 时间")
    return moment


def definition_from_files(mod_path, card_paths, player_path, style_path=None, start=None):
    return definition(load_template(mod_path), [load_template(path) for path in card_paths],
                      load_template(player_path), load_template(style_path) if style_path else None, start)


def definition(mod, cards, player, style=None, start=None, *, allow_empty_cast=False):
    for entry in [mod, player, *cards] + ([style] if style is not None else []):
        fields(entry, {"schema_version": str}, "definition")
        if entry["schema_version"] != "0.1":
            raise ValueError("定义格式版本不受支持")
    validate_mod(mod)
    validate_card(player, "player", draft=False)
    if style is not None:
        validate_style(style)
    if not cards and not allow_empty_cast:
        raise ValueError("开档至少需要一张角色卡")
    actors = {}
    for card in cards:
        validate_card(card, "character", draft=False)
        card_id = card["card_id"]
        if card_id in actors or card_id in {"world", "player", "system"}:
            raise ValueError("角色卡使用了重复或保留 ID")
        form = card.get("life_form_id")
        if form is not None and form not in mod.get("life_forms", {}):
            raise ValueError("角色卡引用未知生命形态")
        actors[card_id] = card
    value = data_value({"mod": mod, "actors": actors, "player": player, "style": style})
    value["start"] = aware_time(start or value["mod"]["opening"].get("start_time")).isoformat()
    starting_state(value)
    if len(canonical(value).encode("utf-8")) > 512 * 1024:
        raise ValueError("组合定义超过 512 KiB")
    return value


def life_form(mod, card):
    return {**mod.get("life_forms", {}).get(card.get("life_form_id"), {}), **card.get("life_form", {})}


def starting_state(locked):
    mod = locked["mod"]
    entities, owners = {}, {}
    groups = (("location", mod.get("locations", [])), ("npc", mod.get("residents", [])),
              ("object", mod.get("items", [])),
              ("character", [{**card, "id": card_id, "visibility": "public"} for card_id, card in locked["actors"].items()]),
              ("player", [{"id": "player", "name": locked["player"]["name"]}]))
    for kind, rows in groups:
        for row in rows:
            id_ = row["id"]
            if not ID.fullmatch(id_) or id_ in entities or id_ in {"world", "system"}:
                raise ValueError("实体 ID 重复或保留")
            aliases = row.get("aliases", [])
            if type(aliases) is not list or any(type(alias) is not str for alias in aliases):
                raise ValueError("实体别名需要字符串数组")
            visibility = row.get("visibility", "public")
            if visibility not in {"public", "world"}:
                raise ValueError("实体可见范围无效")
            for label in [row["name"], *aliases]:
                key = stable_name(label)
                if not key:
                    raise ValueError("实体名称或别名为空")
                # Homonyms can use different categories; alias reuse within a category is unambiguous.
                alias_key = (kind, key)
                if alias_key in owners and owners[alias_key] != id_:
                    raise ValueError("实体别名在同类别内冲突")
                owners[alias_key] = id_
            entities[id_] = {"id": id_, "kind": kind, "name": row["name"], "aliases": aliases,
                             "visibility": visibility, "neighbors": row.get("neighbors", [])}
    default_location = mod["opening"].get("location_id")
    locations = {p["id"] for p in entities.values() if p["kind"] == "location" and p["visibility"] == "public"}
    position = {id_: card.get("initial_location_id") or default_location for id_, card in locked["actors"].items()}
    position["player"] = locked["player"].get("initial_location_id") or default_location
    if any(loc is not None and loc not in locations for loc in position.values()):
        raise ValueError("角色开场位置需要已公开的地点 ID")
    items = {item["id"]: item for item in mod.get("items", [])}
    return {"entities": entities, "position": position, "resident_cards": {}, "npc_suggestions": {},
            "interests": {}, "relationships": {}, "activities": {},
            "item_stock": {id_: deepcopy(item["pickup"]) for id_, item in items.items() if "pickup" in item},
            "consumables": {id_: True for id_, item in items.items() if item.get("consumable")},
            "inventory": dict(mod["opening"].get("inventory", {})), "resident_items": {},
            "threads": {}, "routes": {}, "incidents": {}, "clock": locked["start"], "wall_anchor": locked["start"],
            "weather": None, "inner_voices": {}, "agendas": {},
            "narration": {key: mod.get("narration", {}).get(key, default)
                          for key, default in {"length": 50, "playfulness": 50, "emoji": False}.items()},
            "lifecycle": "active", "version": 0}
