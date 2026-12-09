"""Optional one-call character drafts from author-selected context."""

import json
import re
from uuid import uuid4

from garden_engine.prompts import build_messages
from garden_eval.cases import clean_object
from garden_eval.profiles import PROFILE_ID

from .catalog import CHARACTER_LIMITS, PROFILE_LIMITS, text_field
from .diagnostics import model_json


MAX_DRAFT_BODY = 48 * 1024
DRAFT_JOB = re.compile(r"[a-zA-Z0-9_-]{8,80}")
DETAIL_LIMITS = {"name": 60, "identity": 240, "motivation": 500, "relationships": 400, "tone": 500, "temperament": 500}
DRAFT_OPTIONS = {"kind", "profile", "module", "idea", "details", "consent", "job"}
OUTPUT_LIMITS = {"self": PROFILE_LIMITS, "npc": {**CHARACTER_LIMITS, "speech_style": 4000}}
MODULE_CONTEXT = (("name", "manifest", "name", 120), ("description", "manifest", "description", 500),
                  ("genre", "world", "genre", 120), ("premise", "world", "premise", 900),
                  ("atmosphere", "world", "atmosphere", 350))


def public_module(catalog, id_):
    if id_ is None or id_ == "":
        return {}
    mod, _, _ = catalog.resolve(id_)
    return {key: value[:limit] for key, section, field, limit in MODULE_CONTEXT
            if isinstance(value := mod.get(section, {}).get(field), str) and value.strip()}


def mock_character_draft(current):
    details = current["details"]
    npc = current["kind"] == "npc"
    draft = {"name": details.get("name") or "待命名的角色",
             "identity": details.get("identity", ""),
             "personality": details.get("temperament") or details.get("tone", ""),
             "background": "\n".join(filter(None, (current["idea"], details.get("motivation"))))}
    if npc and details.get("relationships"):
        draft["player_relationship"] = details["relationships"]
    return draft


def parse_draft(response, kind, details):
    limits = OUTPUT_LIMITS[kind]
    shape = {name: str for name in limits}
    if kind == "npc":
        shape["communication"] = list
    response = model_json(response)
    error = "模型返回的人设草稿格式无效，可以重试或手动填写。"
    try:
        raw = json.loads(response)
    except (ValueError, RecursionError) as exc:
        raise ValueError(error) from exc
    if type(raw) is not dict or not raw or raw.keys() - shape.keys():
        raise ValueError(error)
    checked = clean_object(response, {name: shape[name] for name in raw})
    if checked is None:
        raise ValueError(error)
    draft = {name: text_field(value, name, limits[name]) for name, value in checked.items() if name in limits}
    for key in ("name", "identity"):
        if details.get(key):
            draft[key] = details[key]
    if not draft.get("name"):
        raise ValueError("模型草稿缺少角色名字，可以重试或手动填写。")
    if "communication" in checked:
        if len(checked["communication"]) > 20:
            raise ValueError(error)
        draft["communication"] = [text_field(line, "沟通方式", 120, required=True) for line in checked["communication"]]
    return draft


def character_draft(garden, obj):
    if obj.keys() - DRAFT_OPTIONS:
        raise ValueError("创作向导请求含未知字段")
    if obj.get("consent") is not True:
        raise ValueError("请确认生成这次人设草稿")
    kind, profile = obj.get("kind"), obj.get("profile")
    if kind not in ("self", "npc"):
        raise ValueError("请选择自设卡或角色卡")
    if type(profile) is not str or len(profile) > 60 or not PROFILE_ID.fullmatch(profile):
        raise ValueError("请选择文字模型档位")
    details = obj.get("details", {})
    if type(details) is not dict or details.keys() - DETAIL_LIMITS.keys():
        raise ValueError("创作向导的补充资料无效")
    details = {name: text_field(value, name, DETAIL_LIMITS[name]) for name, value in details.items()}
    details = {name: value for name, value in details.items() if value}
    idea = text_field(obj.get("idea", ""), "角色构想", 1600)
    if not idea and not details:
        raise ValueError("先写一点角色想法或补充资料，再生成草稿")
    context = public_module(garden.catalog, obj.get("module"))
    job = obj.get("job")
    if job is None:
        job = uuid4().hex
    elif type(job) is not str or not DRAFT_JOB.fullmatch(job):
        raise ValueError("生成草稿请求编号无效")
    current = {"kind": kind, "idea": idea, "details": details}
    response = garden.models.call(profile, build_messages("character_draft", mod=context, current=current),
                                  f"_authoring:{job}:character_draft", consent=True, output=1024,
                                  accept_complete_json_at_limit=True)
    return {"fields": parse_draft(response, kind, details)}
