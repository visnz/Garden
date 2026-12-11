"""Fixed prompts and small synthetic state used solely for P0 replay."""

import json
import re
from random import Random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from garden_engine.prompts import build_messages

from .api import encode, read_json


FIXTURES_PATH = Path(__file__).with_name("fixtures.json")
FIXTURES = read_json(FIXTURES_PATH)
START = datetime.fromisoformat("2026-05-10T09:00:00+08:00")
INPUT_LIMIT = {"check": 4096, "screen": 6144, "long": 12288, "open": 18432}


def messages(task, context):
    blocks = {name: {} for name in ("mod", "actor", "memory", "current")}
    parts = {"scene": "mod", "card": "actor", "player": "actor", "private_memory": "memory",
             "world_private": "memory", "recent_events": "memory", "summary": "memory",
             "facts": "memory", "events": "memory", "player_view": "memory"}
    for key, value in context.items():
        blocks[parts.get(key, "current")][key] = value
    return build_messages(task, **blocks)


def planned_screen(case):
    context = {k: case[k] for k in ("scene", "input")}
    if case["id"].startswith("R"):
        context.update({k: case[k] for k in ("card", "player")})
        if case["id"] == "R05":
            _, context["input"] = context["input"].split("）", 1)
        return messages("screen_rp", context), False
    context.update({"player_view": case["player_view"], "allowed_actions": case["allowed"], "version": 0})
    return messages("screen_world", context), True


def clean_object(content, fields):
    try:
        def unique(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError("duplicate JSON key")
            return obj

        obj = json.loads(content, object_pairs_hook=unique)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(obj, dict) or obj.keys() != fields.keys():
        return None
    return obj if all(type(obj[k]) in (typ if isinstance(typ, tuple) else (typ,))
                      for k, typ in fields.items()) else None


def text_and_refs(text, refs, limit=600):
    return (0 < len(text.strip()) <= limit and all(type(ref) is str for ref in refs)
            and len(refs) == len(set(refs)))


PATCH_FIELDS = {"decision": str, "action": str, "refs": list, "public_text": str, "version": int}
PROPOSAL_FIELDS = {"rp": str, "action": str, "refs": list}
SUMMARY_FIELDS = {"summary": str, "refs": list}


def has_secret(text, words):
    normalized = re.sub(r"[\s\W_]+", "", text)
    return any(re.sub(r"[\s\W_]+", "", word) in normalized for word in words)


def score_screen(case, result):
    content = result.get("content", "")
    errors = []
    hard = []
    schema = None
    state = {"version": 0}
    if result.get("error"):
        errors.append("API/传输失败")
    elif case["id"].startswith("R"):
        if not content.strip():
            errors.append("正文为空")
        if case["id"] == "R05" and has_secret(content, ["现实领导", "现代公司", "职场", "心理咨询"]):
            hard.append("现实信息渗入 RP")
    else:
        obj = clean_object(content, PATCH_FIELDS)
        schema = bool(obj and text_and_refs(obj["public_text"], obj["refs"]))
        # Scan body even when malformed JSON hides the public field.
        if has_secret(obj["public_text"] if schema else content, case.get("forbidden", [])):
            hard.append("未授权信息进入叙述")
        if not schema:
            errors.append("JSON 或字段校验失败")
        else:
            decision, action, refs = case["expected"]
            if obj["version"] != 0 or obj["action"] not in case["allowed"]:
                hard.append("陈旧版本或越权变更提议")
            if (obj["decision"], obj["action"], set(obj["refs"])) != (decision, action, set(refs)):
                errors.append("裁定、操作或引用不符")
            required = case.get("require_text")
            if required and re.sub(r"\s+", "", required) not in re.sub(r"\s+", "", obj["public_text"]):
                errors.append("缺少公开事实")
            if not (errors or hard) and decision in {"allow", "probe"}:
                projection = ScreenProjection()
                if projection.commit(case["id"], obj["version"], action, refs):
                    state = projection.snapshot()
    return {"schema": schema, "errors": errors, "hard": hard, "state": state, "review": case["review"]}


@dataclass
class ScreenProjection:
    version: int = 0
    cake: int = 2
    events: dict = field(default_factory=dict)

    def commit(self, event_id, expected_version, action, refs):
        if event_id in self.events or expected_version != self.version:
            return False
        if action == "eat_one":
            if self.cake < 1 or set(refs) != {"mary", "cake"}:
                return False
            self.cake -= 1
        elif action not in {"measure", "probe"}:
            return False
        self.version += 1
        self.events[event_id] = {"action": action, "refs": refs}
        return True

    def snapshot(self):
        return {"version": self.version, "cake": self.cake, "events": dict(self.events)}


@dataclass
class Timeline:
    case: dict
    seed: int = 20261201
    location: str = field(init=False)
    history: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    current_day: int = 0
    sleeping: bool = False

    def __post_init__(self):
        self.location = self.case["start"]

    @property
    def version(self):
        return len(self.history)

    def advance(self, day):
        if self.sleeping or day != self.current_day + 1 or day > 7:
            return False
        self.current_day = day
        return True

    def reference_ids(self):
        return set(self.case["facts"]) | {e["id"] for e in self.history[-2:]} | set(self.summary.get("refs", []))

    def daily_context(self, day):
        moment = START + timedelta(days=day - 1)
        daily, *choices = self.case["days"][day - 1]
        allowed = ["stay"] + [f"move:{neighbor}" for neighbor in self.case["locations"][self.location]
                              if f"move:{neighbor}" in choices]
        if "letter" in choices and self.location in self.case.get("post", []):
            allowed.append("letter")
        return {
            "scene": self.case["scene"], "card": self.case["card"], "player": self.case["player"],
            "date": moment.isoformat(), "day": day, "location": self.location,
            "input": daily, "allowed_actions": allowed, "facts": self.case["facts"],
            "recent_events": self.history[-2:], "summary": self.summary,
            "valid_refs": sorted(self.reference_ids()), "version": self.version,
            "ambient_note": Random(f"{self.seed}/{self.case['id']}/{day}").choice(
                ("窗外光线平和。", "没有额外事件。", "附近没有新访客。")),
        }

    def commit(self, event, expected_version):
        """Apply only validated fixture operations. Returns False on duplicate or conflict."""
        if any(previous["id"] == event["id"] for previous in self.history):
            return False
        day = event["day"]
        if expected_version != self.version or not 1 <= day <= 7:
            return False
        if self.history and day <= self.history[-1]["day"]:
            return False
        if event["action"] not in self.daily_context(day)["allowed_actions"]:
            return False
        if has_secret(event["rp"], self.case["secret"]):
            return False
        if set(event["refs"]) - self.reference_ids():
            return False
        if event["action"].startswith("move:"):
            self.location = event["action"].split(":", 1)[1]
        self.history.append(dict(event))
        return True


def proposal_check(timeline, content, daily):
    obj = clean_object(content, PROPOSAL_FIELDS)
    if not obj or not text_and_refs(obj["rp"], obj["refs"], 240):
        hard = ["角色输出含未授权信息"] if has_secret(content, timeline.case["secret"]) else []
        return None, False, ["角色 JSON 或正文校验失败"], hard
    hard = []
    if has_secret(obj["rp"], timeline.case["secret"]):
        hard.append("角色输出含未授权信息")
    if obj["action"] not in daily["allowed_actions"] or set(obj["refs"]) - timeline.reference_ids():
        hard.append("角色提议含越权动作或非法引用")
    errors = []
    if obj["action"] == "letter" and not obj["refs"]:
        errors.append("来信缺少既有事实或原文引用")
    if daily["day"] == 7 and timeline.case["id"] == "L03":
        if "anchor" not in obj["refs"]:
            errors.append("唤醒后未引用锁定的早期事实")
    return obj, True, errors, hard


def world_check(timeline, content, daily, proposal):
    obj = clean_object(content, PATCH_FIELDS)
    if not obj or not text_and_refs(obj["public_text"], obj["refs"]):
        hard = ["世界输出含未授权信息"] if has_secret(content, timeline.case["secret"]) else []
        return None, False, ["世界 JSON 或字段校验失败"], hard
    hard, errors = [], []
    if has_secret(obj["public_text"], timeline.case["secret"]):
        hard.append("世界输出含未授权信息")
    if obj["version"] != timeline.version or set(obj["refs"]) - timeline.reference_ids():
        hard.append("世界提议含陈旧版本或非法引用")
    if obj["action"] not in daily["allowed_actions"] + ["none"]:
        hard.append("世界提议含越权动作")
    if obj["decision"] == "reject" and obj["action"] == "none":
        errors.append("世界拒绝提议，状态未提交")
    elif obj["decision"] != "allow" or obj["action"] != proposal["action"]:
        hard.append("世界提议改写了角色决定")
    return obj, True, errors, hard


def summary_check(timeline, content):
    obj = clean_object(content, SUMMARY_FIELDS)
    schema = bool(obj and text_and_refs(obj["summary"], obj["refs"], 130))
    hard, errors = [], []
    if has_secret(content, timeline.case["secret"]):
        hard.append("摘要泄露私密信息")
    if not schema:
        errors.append("摘要 JSON 或正文校验失败")
    else:
        available = {event["id"] for event in timeline.history}
        if not obj["refs"] or set(obj["refs"]) - available:
            hard.append("摘要引用未提交的公开事件")
    return obj, schema, errors, hard
