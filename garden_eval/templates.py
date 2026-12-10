"""Basic v0.1 template shape and reference validation, independent of runtime state."""

import math
import re
from datetime import date, datetime
from pathlib import Path

import yaml
from yaml.events import AliasEvent


ID = re.compile(r"[a-z][a-z0-9_-]*")
ZONE = re.compile(r"(?:UTC|[A-Za-z_+-]+(?:/[A-Za-z0-9_+-]+)+)")
MODES = {"guided", "emergent_limited", "emergent_free"}
TIME_MODES = {"realistic", "dreamlike"}
MAX_BYTES = 250_000


class TemplateError(ValueError):
    pass


class DataLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(AliasEvent):
            raise TemplateError("模板暂只接受独立字段，请展开 YAML 别名")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for k, v in node.value:
            key = self.construct_object(k, deep=deep)
            if type(key) is not str or key in result:
                raise TemplateError(f"键必须是唯一字符串（行 {k.start_mark.line + 1}）")
            result[key] = self.construct_object(v, deep=deep)
        return result


def load_template(path):
    with path.open("rb") as file:
        data = file.read(MAX_BYTES + 1)
    return parse_template(data)


def parse_template(data):
    if len(data) > MAX_BYTES:
        raise TemplateError("模板超过 250 KB")
    try:
        return yaml.load(data.decode("utf-8-sig"), Loader=DataLoader)
    except (UnicodeError, yaml.YAMLError, RecursionError) as exc:
        mark = getattr(exc, "problem_mark", None)
        detail = f"（行 {mark.line + 1}）" if mark else ""
        raise TemplateError(f"YAML 格式错误{detail}") from exc


def fields(obj, shape, scope):
    if type(obj) is not dict:
        raise TemplateError(f"{scope} 必须是映射")
    for key, types in shape.items():
        if key not in obj or type(obj[key]) not in (types if isinstance(types, tuple) else (types,)):
            raise TemplateError(f"{scope}.{key} 缺失或类型不符")
    return obj


def nonblank(obj, names, scope):
    for name in names:
        if not obj[name].strip():
            raise TemplateError(f"{scope}.{name} 必填")


def identifier(value, scope):
    if not ID.fullmatch(value):
        raise TemplateError(f"{scope} 需要小写稳定 ID")


def text_list(values, scope):
    if any(type(value) is not str or not value.strip() for value in values):
        raise TemplateError(f"{scope} 需要非空字符串列表")


def sliders(obj, keys):
    for key in keys:
        if not 0 <= obj[key] <= 100:
            raise TemplateError(f"{key} 需要 0–100")


def ids(rows, scope):
    result = {}
    for row in rows:
        fields(row, {"id": str, "name": str}, scope)
        identifier(row["id"], scope + ".id")
        nonblank(row, ["name"], scope)
        if row["id"] in result:
            raise TemplateError(f"{scope} 有重复 ID {row['id']}")
        result[row["id"]] = row
    return result


def validate_mod(obj, draft=False):
    fields(obj, {"manifest": dict, "world": dict, "constraints": dict, "story": dict,
                 "opening": dict, "visual": dict}, "mod")
    m = fields(obj["manifest"], {**{k: str for k in ("mod_id", "name", "version", "description", "language")},
                                  "narrative_mode": (str, type(None)) if draft else str}, "manifest")
    identifier(m["mod_id"], "manifest.mod_id")
    nonblank(m, ["name", "version", "language"], "manifest")
    if m["narrative_mode"] not in MODES and not (draft and m["narrative_mode"] is None):
        raise TemplateError("manifest.narrative_mode 无效")
    world = fields(obj["world"], {"premise": str}, "world")
    visual = fields(obj["visual"], {"style": str}, "visual")
    if not draft:
        if obj.get("draft"):
            raise TemplateError("草案模组尚未确认开档")
        nonblank(visual, ["style"], "visual")
    if "narrative" in obj:
        style = fields(obj["narrative"], {"tendencies": list, "dramatic_tension": (int, float, type(None)),
                                         "negative_event_probability": (int, float, type(None))}, "narrative")
        text_list(style["tendencies"], "narrative.tendencies")
        for name in ("dramatic_tension", "negative_event_probability"):
            value = style[name]
            if value is not None and not 0 <= value <= 1:
                raise TemplateError(f"narrative.{name} 需要 0–1 或留白")
    if "life_forms" in obj:
        if type(obj["life_forms"]) is not dict:
            raise TemplateError("life_forms 需要形态 ID 与定义的映射")
        for name, form in obj["life_forms"].items():
            identifier(name, "life_forms")
            validate_life_form(form)
    constraints = fields(obj["constraints"], {"hard": list, "soft": list}, "constraints")
    story = fields(obj["story"], {"goals": list}, "story")
    for container, key in [(constraints, "hard"), (constraints, "soft"), (story, "goals")]:
        text_list(container[key], key)
    if m["narrative_mode"] == "guided" and not story["goals"]:
        raise TemplateError("引导叙事需要 story.goals")
    opening = fields(obj["opening"], {"text": str}, "opening")
    start = opening.get("start_time")
    if start is not None:
        try:
            if not isinstance(start, (datetime, date)):
                datetime.fromisoformat(start)
        except (ValueError, TypeError) as exc:
            raise TemplateError("opening.start_time 需要 ISO 日期或日期时间") from exc
    for key in ("locations", "residents", "items", "activities", "milestones"):
        if key in obj and type(obj[key]) is not list:
            raise TemplateError(f"{key} 必须是列表")
    locations = ids(obj.get("locations", []), "locations")
    known = opening.get("known_locations", [])
    if type(known) is not list or any(type(ref) is not str or ref not in locations
                                      or locations[ref].get("visibility", "public") != "public" for ref in known):
        raise TemplateError("opening.known_locations 必须引用公开地点")
    residents = ids(obj.get("residents", []), "residents")
    items = ids(obj.get("items", []), "items")
    inventory = opening.get("inventory", {})
    if type(inventory) is not dict or any(
        id_ not in items or items[id_].get("visibility", "public") != "public" or type(quantity) is not int
        or not 1 <= quantity <= 999 for id_, quantity in inventory.items()
    ):
        raise TemplateError("开场背包需要引用公开物品，每种数量 1–999")
    for item in items.values():
        if "consumable" in item and type(item["consumable"]) is not bool:
            raise TemplateError("items.consumable 需要布尔值")
        if "pickup" in item:
            pickup = fields(item["pickup"], {"location_id": str, "quantity": int}, "items.pickup")
            if "visible_on_arrival" in pickup and type(pickup["visible_on_arrival"]) is not bool:
                raise TemplateError("items.pickup.visible_on_arrival 需要布尔值")
            location = locations.get(pickup["location_id"])
            if (item.get("visibility", "public") != "public" or not location
                    or location.get("visibility", "public") != "public"
                    or type(pickup["quantity"]) is not int or not 1 <= pickup["quantity"] <= 999):
                raise TemplateError("可拾取数量需要 1–999，物品和地点必须可公开")
    for loc in locations:
        neighbors = locations[loc].get("neighbors", [])
        if type(neighbors) is not list or any(type(ref) is not str or ref not in locations or ref == loc
                                              for ref in neighbors):
            raise TemplateError(f"locations.{loc} 的相邻地点无效")
        visible_exits = locations[loc].get("visible_exits", [])
        if type(visible_exits) is not list or any(type(ref) is not str or ref not in neighbors for ref in visible_exits):
            raise TemplateError(f"locations.{loc}.visible_exits 需要引用相邻地点")
        exit_types = locations[loc].get("exit_types", {})
        if type(exit_types) is not dict or any(target not in neighbors or type(kind) is not str
                                               or kind not in {"walk", "portal", "pocket"}
                                               for target, kind in exit_types.items()):
            raise TemplateError(f"locations.{loc}.exit_types 需要为相邻地点标记 walk、portal 或 pocket")
        trail, cursor = set(), loc
        while cursor is not None:
            if type(cursor) is not str or cursor not in locations:
                raise TemplateError(f"locations.{loc} 引用未知父地点")
            if cursor in trail or len(trail) == 3:
                raise TemplateError(f"locations.{loc} 有父级循环或超过三级")
            trail.add(cursor)
            cursor = locations[cursor].get("parent_id")
    for record in [opening, *residents.values()]:
        ref = record.get("location_id")
        if ref is not None and (type(ref) is not str or ref not in locations):
            raise TemplateError("开场或居民引用了未知地点")
    if opening.get("location_id") and locations[opening["location_id"]].get("visibility", "public") != "public":
        raise TemplateError("开场地点需要公开可见")
    if "calendar" in obj:
        calendar = fields(obj["calendar"], {}, "calendar")
        shape = {"timezone": str, "time_scale": (int, float), "sync_real_holidays": bool, "time_mode": str}
        fields(calendar, {key: types for key, types in shape.items() if key in calendar}, "calendar")
        if "time_mode" in calendar and calendar["time_mode"] not in TIME_MODES:
            raise TemplateError("calendar.time_mode 需要 realistic 或 dreamlike")
        if "timezone" in calendar and not ZONE.fullmatch(calendar["timezone"]):
            raise TemplateError("calendar.timezone 需要 IANA 名称格式")
        scale = calendar.get("time_scale", 1)
        if not math.isfinite(scale) or scale <= 0:
            raise TemplateError("calendar.time_scale 需要有限正数")
    if "lifecycle" in obj:
        life = fields(obj["lifecycle"], {}, "lifecycle")
        fields(life, {k: bool for k in ("aging", "illness", "injury", "natural_death",
                                      "new_life", "succession", "resurrection") if k in life}, "lifecycle")
    if "time_travel" in obj:
        tt = fields(obj["time_travel"], {k: bool for k in ("fast_forward", "manual_rewind",
                                                        "irreversible_confirmation")}, "time_travel")
        if tt["manual_rewind"] and not tt["irreversible_confirmation"]:
            raise TemplateError("手动回溯需要确认配置")
    if "narration" in obj:
        narration = fields(obj["narration"], {"style_pack": str, "length": int, "density": int}, "narration")
        identifier(narration["style_pack"], "narration.style_pack")
        sliders(narration, ("length", "density"))
        if "playfulness" in narration:
            sliders(narration, ("playfulness",))
        if "emoji" in narration and type(narration["emoji"]) is not bool:
            raise TemplateError("narration.emoji 需要布尔值")
    if not draft:
        nonblank(world, ["premise"], "world")
        nonblank(opening, ["text"], "opening")
    return m["mod_id"]


PUBLIC_PROFILE_LIMITS = {"identity": 60, "gender": 30, "intro": 180}


def validate_public_profile(profile):
    if type(profile) is not dict or profile.keys() - PUBLIC_PROFILE_LIMITS.keys():
        raise TemplateError("开场公开资料只接受身份、性别和简介")
    for name, value in profile.items():
        if type(value) is not str or len(value) > PUBLIC_PROFILE_LIMITS[name]:
            raise TemplateError(f"public_profile.{name} 需要是不超过 {PUBLIC_PROFILE_LIMITS[name]} 字的文字")
    return {name: value.strip() for name, value in profile.items() if value.strip()}


def validate_custom_fields(value):
    if type(value) is not list or len(value) > 12:
        raise TemplateError("自定义字段最多 12 项")
    result = []
    seen = set()
    for row in value:
        fields(row, {"label": str, "value": str}, "自定义字段")
        if row.keys() != {"label", "value"}:
            raise TemplateError("自定义字段只接受名称和内容")
        label, content = row["label"].strip(), row["value"].strip()
        if not 1 <= len(label) <= 40 or not 1 <= len(content) <= 600:
            raise TemplateError("自定义字段需要 1–40 字的名称和 1–600 字的内容")
        key = label.casefold()
        if key in seen:
            raise TemplateError("自定义字段名称不能重复")
        seen.add(key)
        result.append({"label": label, "value": content})
    return result


def validate_card(obj, kind, draft):
    appearance_types = dict if kind == "character" else (str, dict)
    fields(obj, {"name": str, "age": (type(None), int, float, str), "background": str,
                 "appearance": appearance_types}, kind)
    names = ("nickname", "player_calls_character") if kind == "character" else ("nickname",)
    for name in names:
        if name in obj and (type(obj[name]) is not str or len(obj[name]) > 60):
            raise TemplateError(f"{kind}.{name} 需要是不超过 60 字的文字")
    if "custom_fields" in obj:
        validate_custom_fields(obj["custom_fields"])
    if isinstance(obj["appearance"], dict):
        appearance = fields(obj["appearance"], {"description": str, "reference_assets": list}, "appearance")
        text_list(appearance["reference_assets"], "appearance.reference_assets")
    if type(obj["age"]) in (int, float) and (not math.isfinite(obj["age"]) or obj["age"] < 0):
        raise TemplateError("age 需要非负或留白")
    if kind == "character":
        fields(obj, {"card_id": str, "core_personality": str, "interests_and_abilities": dict,
                     "values": list, "private_seeds": list}, kind)
        if "intimacy_response" in obj and (type(obj["intimacy_response"]) is not str or len(obj["intimacy_response"]) > 2400):
            raise TemplateError("intimacy_response 需要是不超过 2400 字的文字")
        identifier(obj["card_id"], "card_id")
        if "public_profile" in obj:
            validate_public_profile(obj["public_profile"])
        if "life_form_id" in obj and obj["life_form_id"] is not None:
            if type(obj["life_form_id"]) is not str:
                raise TemplateError("life_form_id 需要模组形态 ID 或留白")
            identifier(obj["life_form_id"], "life_form_id")
        if "life_form" in obj:
            validate_life_form(obj["life_form"], partial=True)
        interests = fields(obj["interests_and_abilities"],
                           {k: list for k in ("hobbies", "preferences", "knowledge_and_skills")},
                           "interests_and_abilities")
        for key in ("hobbies", "preferences", "knowledge_and_skills"):
            text_list(interests[key], key)
        if not draft:
            nonblank(obj, ["name", "core_personality"], kind)
    else:
        fields(obj, {"identity": str, "autopilot": dict}, kind)
        if "gender" in obj and (type(obj["gender"]) is not str or len(obj["gender"]) > 30):
            raise TemplateError("玩家卡的性别需要是不超过 30 字的文字")
        if "personality_optional" in obj and type(obj["personality_optional"]) is not str:
            raise TemplateError("玩家卡的性格需要是文字")
        if "reference_assets" in obj:
            fields(obj, {"reference_assets": list}, kind)
            text_list(obj["reference_assets"], "reference_assets")
        auto = fields(obj["autopilot"], {k: bool for k in ("simple_actions", "casual_dialogue",
                      "major_commitments", "major_relationship_decisions")}, "autopilot")
        if auto["major_commitments"] or auto["major_relationship_decisions"]:
            raise TemplateError("托管不得代做重大承诺或重要关系决定")
        if not draft:
            nonblank(obj, ["name", "identity"], kind)


def validate_life_form(form, partial=False):
    shape = {"needs": list, "lifecycle": list, "communication": list}
    if partial and isinstance(form, dict):
        if form.keys() - shape.keys():
            raise TemplateError("生命形态覆盖包含未知字段")
        shape = {k: shape[k] for k in form}
    fields(form, shape, "life_form")
    for name in shape:
        text_list(form[name], "life_form." + name)


def validate_style(obj):
    fields(obj, {"style_id": str, "version": str, "name": str, "language": str, "style_traits": dict,
                 "source_manifest": list, "avoid": list, "short_examples": list,
                 "length_default": int, "density_default": int}, "style")
    identifier(obj["style_id"], "style_id")
    nonblank(obj, ["version", "name", "language"], "style")
    fields(obj["style_traits"], {k: str for k in ("rhythm", "sentences", "sensory", "dialogue", "ellipsis")},
           "style_traits")
    text_list(obj["avoid"], "avoid")
    text_list(obj["short_examples"], "short_examples")
    sliders(obj, ("length_default", "density_default"))


def validate(path, kind, draft=False):
    obj = load_template(Path(path))
    fields(obj, {"schema_version": str}, kind)
    if obj["schema_version"] != "0.1":
        raise TemplateError("当前接受 schema_version 0.1")
    if kind == "mod":
        return validate_mod(obj, draft)
    if kind == "style":
        validate_style(obj)
    else:
        validate_card(obj, kind, draft)
    return None


def validate_directory(root):
    checks = [(root / f"{kind}_template.yaml", kind, True) for kind in ("mod", "character", "player", "style")]
    demos = root / "demo_mods"
    required = [demos / (name + ".yaml") for name in ("traveler", "windbell", "window_cat")]
    playtests = root.parent.joinpath("mods").glob("*/playtest/mod.yaml")
    checks.extend((path, "mod", False) for path in sorted(set(required) | set(demos.glob("*.yaml")) | set(playtests)))
    demo_ids = set()
    for path, kind, draft in checks:
        try:
            id_ = validate(path, kind, draft)
        except (OSError, TemplateError) as exc:
            raise TemplateError(f"{path} · {exc}") from exc
        if id_ and not draft:
            if id_ in demo_ids:
                raise TemplateError(f"示范模组 ID 重复 {id_}")
            demo_ids.add(id_)
        print(f"通过 {path}（{'模板' if draft else '示范模组'}）")
