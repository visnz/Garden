"""A small event reducer for the offline P1 world boundary."""

import re
from dataclasses import dataclass
from datetime import date, timedelta, timezone
from copy import deepcopy
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from garden_eval.templates import ID

from .definitions import aware_time, checksum, life_form, stable_name, starting_state


CHARACTER_ACTIONS = {"idle", "observe", "move", "interest", "relationship", "activity"}
ITEM_ACTIONS = {"take", "use", "give"}
WORLD_ACTIONS = {"idle", "observe", "local_event", "thread", "discover", "inform", "suggest_npc",
                 "new_location"} | ITEM_ACTIONS
PROPOSAL = {"kind", "target", "detail", "refs", "visibility", "text"}
PROPOSAL_EVENT_FIELDS = {"op", "actor", "proposal"}
CHARACTER_RESPONSE_EXTRAS = {"inner_voice", "invite", "agenda"}
PLAYER_RP_LIMIT = 1000
TASK_ROUTES = {"character", "world", "summary"}
ROUTINE_PHASES = {
    "night": ("sleep", "进入夜间睡眠", (
        "就近找了个可以歇脚的位置，安静地睡下了。",
        "合上眼睛，不一会儿就沉进了睡梦里。",
        "蜷在熟悉的位置，呼吸慢慢变得绵长。",
    )),
    "breakfast": ("meal", "吃早餐", (
        "接着手边的事情前，先吃了几口早饭。",
        "趁着早晨的清静，简单吃了顿早饭。",
        "慢悠悠地解决了早饭，顺便发了会儿呆。",
    )),
    "lunch": ("meal", "吃午饭", (
        "先停下手里的事情，慢慢吃了些午饭。",
        "日头正高，搁下手头的事去吃了午饭。",
        "扒了几口午饭，算是给上午一个交代。",
    )),
    "dinner": ("meal", "吃晚饭", (
        "等手边安静下来，给自己留了一会儿吃晚饭。",
        "天黑前吃了顿踏实的晚饭。",
        "忙完一阵，终于坐下来好好吃了顿晚饭。",
    )),
    "evening": ("rest", "晚间休息", (
        "放缓了动作，留出一小段安静的时间歇息。",
        "靠着椅背闭目养神，让自己松了口气。",
        "把剩下的事推到明天，先歇一会儿。",
    )),
}
ROUTINE_COMPANY = (
    "给{name}留了个位置，自己也停下来吃了几口。",
    "和{name}凑了一桌，边吃边聊了几句。",
    "拉了拉椅子挨着{name}坐下，一起用了这顿饭。",
)
ROUTINE_RETURN = (
    "看时间不早，起身往家走。",
    "把手里的事收了个尾，踏上回家的路。",
    "打了个小小的哈欠，决定今天先回去。",
)
ROUTINE_SLEEP_AWAY = (
    "在{place}找了个能躺下的角落，将就睡下了。",
    "实在困得撑不住，就在{place}靠着睡了。",
)


def routine_pick(variants, *parts):
    return variants[int(checksum([*parts])[:8], 16) % len(variants)]


def visible(visibility, owner, viewer):
    return visibility == "public" or visibility == "world" and viewer == "world" or (
        visibility == "actor" and owner == viewer)


def event_visible(event, viewer, public_only=False):
    if event["event"]["op"] == "player_rp":
        return True
    if event["event"]["op"] != "propose":
        return False
    proposal = event["event"]["proposal"]
    return proposal["visibility"] == "public" if public_only else visible(
        proposal["visibility"], event["event"]["actor"], viewer)


def resolve_entity(entities, label):
    key = stable_name(label)
    matches = {e["id"] for e in entities.values() if key in map(stable_name, [e["name"], *e["aliases"]])}
    return next(iter(matches)) if len(matches) == 1 else None


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def forbidden_words(locked, events, viewer):
    yield from strings(locked["mod"].get("world_private", [])) if viewer != "world" else ()
    for id_, card in locked["actors"].items():
        if id_ != viewer:
            yield from strings(card.get("private_seeds", []))
    for rec in events:
        data = rec["event"]
        if data["op"] == "propose" and not event_visible(rec, viewer):
            yield data["proposal"]["detail"]


def unseen_in_text(text, words):
    normalized = stable_name(text)
    return any(needle in normalized for word in words if len(needle := stable_name(word)) >= 2)


def operation(obj, expected, *, label="事件"):
    if type(obj) is not dict:
        raise ValueError(f"{label}应为 JSON 对象")
    missing = expected - obj.keys()
    extra = obj.keys() - expected
    if missing or extra:
        problems = []
        if missing:
            problems.append("缺少 " + "、".join(sorted(missing)))
        if extra:
            # Keys supplied by a model may themselves contain private text.
            known = extra & (PROPOSAL_EVENT_FIELDS | PROPOSAL | CHARACTER_RESPONSE_EXTRAS | {"quantity", "recipient"})
            if known:
                problems.append("多出 " + "、".join(sorted(known)))
            if extra - known:
                problems.append(f"多出 {len(extra - known)} 个未定义字段")
        raise ValueError(f"{label}字段不符合契约：" + "，".join(problems))


def proposal_event(actor, proposal):
    fields = proposal.keys() - CHARACTER_RESPONSE_EXTRAS if actor != "world" else proposal.keys()
    event = {"op": "propose", "actor": actor, "proposal": {field: proposal[field] for field in fields}}
    operation(event, PROPOSAL_EVENT_FIELDS)
    return event


@dataclass
class Replay:
    locked: dict
    lineage: str = "fixture"

    def __post_init__(self):
        self.locked = deepcopy(self.locked)
        self.events = []
        self.commands = {}
        self.records = {}
        self.deleted_notes = set()
        self.routine_wakes = {}
        self.state = starting_state(self.locked)
        self.event_knowledge = {actor: {} for actor in self.locked["actors"]}

    def routine_of(self, actor):
        mod = self.locked["mod"]
        calendar = mod.get("calendar", {})
        card = self.locked["actors"].get(actor)
        if calendar.get("time_mode") != "realistic" or card is None:
            return None
        clock = aware_time(self.state["clock"])
        zone = calendar.get("timezone")
        if zone == "Asia/Shanghai":
            clock = clock.astimezone(timezone(timedelta(hours=8)))
        elif zone == "UTC":
            clock = clock.astimezone(timezone.utc)
        elif zone:
            try:
                clock = clock.astimezone(ZoneInfo(zone))
            except (ZoneInfoNotFoundError, ValueError):
                # Keep the clock's stored offset when the system has no matching time zone.
                pass
        needs = life_form(mod, card).get("needs")
        declared = " ".join(needs or []).casefold()
        sleeps = needs is None or re.search(r"睡|休眠|\bsleep(?:ing)?\b", declared)
        eats = needs is None or re.search(r"吃|食|进餐|\b(?:eat(?:ing)?|meals?|food|feed(?:ing)?)\b", declared)
        rests = sleeps or re.search(r"休息|\brest(?:ing)?\b", declared)
        hour, day = clock.hour, clock.date()
        if sleeps and (hour >= 23 or hour < 7):
            period = "night"
            if hour < 7:
                day -= timedelta(days=1)
            if self.routine_wakes.get(actor) == day.isoformat():
                return None
        elif eats and 7 <= hour < 9:
            period = "breakfast"
        elif eats and 12 <= hour < 14:
            period = "lunch"
        elif eats and 18 <= hour < 20:
            period = "dinner"
        elif rests and hour == 22:
            period = "evening"
        else:
            return None
        return {"phase": ROUTINE_PHASES[period][0], "period": period, "day": day.isoformat()}

    def wake_entry(self, actor):
        routine = self.routine_of(actor)
        if routine and routine["phase"] == "sleep":
            day = routine["day"]
            return ("wake-character-" + checksum([actor, day])[:24], {"op": "wake_character", "actor": actor, "day": day})
        return None

    def home_of(self, actor):
        card = self.locked["actors"].get(actor) or {}
        return card.get("initial_location_id") or self.locked["mod"]["opening"].get("location_id")

    def route_home(self, actor, home):
        """One step along the shortest public path home, if any."""
        start = self.state["position"].get(actor)
        if not start or not home or start == home:
            return None
        entities = self.state["entities"]
        queue, previous = [start], {start: None}
        for current in queue:
            for nxt in entities.get(current, {}).get("neighbors", []):
                if nxt in previous:
                    continue
                entity = entities.get(nxt, {})
                if entity.get("kind") != "location" or entity.get("visibility") != "public":
                    continue
                previous[nxt] = current
                if nxt == home:
                    step = nxt
                    while previous[step] != start:
                        step = previous[step]
                    return step
                queue.append(nxt)
        return None

    def routine_entries(self):
        """Record the current phase once, without backfilling every missed day."""
        if self.state["lifecycle"] != "active":
            return []
        entries = []
        positions = self.state["position"]
        site = positions["player"]
        actors = self.locked["actors"]
        routines = {actor: routine for actor in actors if (routine := self.routine_of(actor))}
        for actor in sorted(routines, key=lambda id_: positions[id_] != site):
            routine = routines[actor]
            period, day = routine["period"], routine["day"]
            location = positions[actor]
            if not location:
                continue
            if routine["phase"] in ("rest", "sleep"):
                step = self.route_home(actor, self.home_of(actor))
                if step:
                    command = "routine-" + checksum([actor, day, period, location])[:24]
                    if command in self.commands:
                        continue
                    text = actors[actor]["name"][:80] + routine_pick(ROUTINE_RETURN, actor, day, period, location)
                    if self.hidden_proposal_text("起身回家" + text, "player"):
                        continue
                    entries.append((command, {"op": "propose", "actor": actor,
                        "proposal": {"kind": "move", "target": step, "detail": "起身回家",
                                     "refs": [], "visibility": "public", "text": text}}))
                    if len(entries) == 2:
                        break
                    continue
            command = "routine-" + checksum([actor, day, period])[:24]
            if command in self.commands:
                continue
            _, detail, descriptions = ROUTINE_PHASES[period]
            scope = "public" if location == site else "actor"
            target = location
            description = routine_pick(descriptions, actor, day, period)
            if routine["phase"] == "meal":
                company = [other for other in actors if other != actor and positions[other] == location
                           and routines.get(other, {}).get("period") == period]
                company.extend(npc["id"] for npc in self.locked["mod"].get("residents", [])
                               if npc.get("visibility", "public") == "public" and npc.get("location_id") == location)
                partner = next(iter(company), None)
                if partner and (partner not in actors or actor < partner):
                    target = partner
                    name = self.state["entities"][partner]["name"]
                    description = routine_pick(ROUTINE_COMPANY, actor, partner, day, period).format(name=name[:80])
            if routine["phase"] == "sleep" and location != self.home_of(actor):
                place = self.state["entities"].get(location, {}).get("name") or "外面"
                description = routine_pick(ROUTINE_SLEEP_AWAY, actor, day, period, location).format(place=place[:80])
            text = actors[actor]["name"][:80] + description
            if scope == "actor":
                detail = f"{actor[:80]} {day} {period}"
            if self.hidden_proposal_text(detail + text, "player" if scope == "public" else actor):
                continue
            proposal = {"kind": "activity", "target": target, "detail": detail,
                        "refs": [], "visibility": scope, "text": text}
            entries.append((command, {"op": "propose", "actor": actor, "proposal": proposal}))
            if len(entries) == 2:
                break
        return entries

    def append(self, command, expected, event):
        if type(command) is not str or not command or len(command) > 160:
            raise ValueError("命令 ID 需要非空且不超过 160 字")
        if command in self.commands:
            if self.commands[command]["event"] != event:
                raise ValueError("命令 ID 已用于不同事件")
            return None
        if type(expected) is not int or expected != self.state["version"]:
            raise ValueError("存档版本冲突")
        event = deepcopy(event)
        op = event.get("op") if type(event) is dict else None
        id_ = "evt-" + checksum([self.lineage, command])[:24]
        if op == "propose":
            operation(event, PROPOSAL_EVENT_FIELDS)
            self.commit_proposal(event["actor"], event["proposal"], id_)
            self.record_knowledge(event["actor"], event["proposal"], id_)
        else:
            self.control(event, op)
        self.state["version"] += 1
        record = {"id": id_, "command": command, "version": self.state["version"],
                  "clock": self.state["clock"], "event": event}
        self.events.append(record)
        self.commands[command] = record
        self.records[id_] = record
        return record

    def is_note(self, record):
        if record["event"]["op"] == "player_note":
            return True
        command = record["command"]
        if record["event"]["op"] != "player_rp" or not command.startswith("turn-") or not command.endswith("-rp"):
            return False
        key = command[:-3]
        timing = self.commands.get(key + "-time")
        return ("move_to" not in record["event"] and timing is not None and "rp_timing" not in timing["event"]
                and key + "-character" not in self.commands
                and key + "-world" not in self.commands)

    def record_knowledge(self, actor, proposal, event_id):
        firsthand = {"kind": "firsthand", "event": event_id}
        if actor != "world":
            self.event_knowledge[actor][event_id] = firsthand
            return

        kind, target = proposal["kind"], proposal["target"]
        if kind == "inform":
            about = proposal["refs"][0]
            knowledge = self.event_knowledge[target]
            heard = {"kind": "heard", "event": event_id, "about": about}
            knowledge[event_id] = heard
            if knowledge.get(about, {}).get("kind") != "firsthand":
                knowledge[about] = heard
        elif kind == "local_event" and proposal["visibility"] == "public":
            if self.state["entities"][target]["kind"] == "location":
                for observer, knowledge in self.event_knowledge.items():
                    if self.state["position"][observer] == target:
                        knowledge[event_id] = firsthand

    def control(self, event, op):
        status = self.state["lifecycle"]
        if op == "advance":
            unit = "seconds" if "seconds" in event else "minutes"
            operation(event, {"op", unit})
            value = event[unit]
            limit = 31536000 if unit == "seconds" else 525600
            if status != "active" or type(value) is not int or not 0 < value <= limit:
                raise ValueError("时钟仅在运行态接受合法的正时间增量")
            self.state["clock"] = (aware_time(self.state["clock"]) + timedelta(**{unit: value})).isoformat()
        elif op == "lifecycle":
            operation(event, {"op", "status"})
            target = event["status"]
            allowed = {"active": ("sleeping", "archived"), "sleeping": ("active", "archived"), "archived": ()}
            if target not in allowed[status]:
                raise ValueError("生命周期切换无效")
            self.state["lifecycle"] = target
        elif op == "wake_character":
            operation(event, {"op", "actor", "day"})
            actor, day = event["actor"], event["day"]
            if (status != "active" or type(actor) is not str or actor not in self.locked["actors"]
                    or type(day) is not str or len(day) != 10 or date.fromisoformat(day).isoformat() != day
                    or self.locked["mod"].get("calendar", {}).get("time_mode") != "realistic"):
                raise ValueError("角色唤醒记录无效")
            self.routine_wakes[actor] = day
        elif op == "routes":
            operation(event, {"op", "routes"})
            routes = event["routes"]
            if (status == "archived" or type(routes) is not dict or routes.keys() - TASK_ROUTES
                    or any(type(v) is not str or not ID.fullmatch(v) for v in routes.values())):
                raise ValueError("模型路由无效")
            self.state["routes"] = dict(routes)
        elif op == "narration":
            operation(event, {"op", "settings"})
            settings = event["settings"]
            operation(settings, {"length", "playfulness", "emoji"}
                      | {key for key in ("status_bar", "auto_inspire") if key in settings})
            if (status == "archived" or type(settings["emoji"]) is not bool
                    or any(type(settings.get(key, False)) is not bool for key in ("status_bar", "auto_inspire"))
                    or any(type(settings[name]) is not int or not 0 <= settings[name] <= 100
                           for name in ("length", "playfulness"))):
                raise ValueError("叙事设置需要 0–100 的整数和有效的开关")
            self.state["narration"] = dict(settings)
        elif op == "weather":
            operation(event, {"op", "text"})
            text = event["text"]
            if (status != "active" or type(text) is not str or not 1 <= len(text.strip()) <= 30
                    or unseen_in_text(text, forbidden_words(self.locked, self.events, "player"))):
                raise ValueError("天气记录需要 1–30 字可公开的内容")
            self.state["weather"] = text.strip()
        elif op == "inner_voice":
            operation(event, {"op", "actor", "text"})
            actor, text = event["actor"], event["text"]
            if (status != "active" or type(actor) is not str or actor not in self.locked["actors"]
                    or type(text) is not str or not 1 <= len(text.strip()) <= 60
                    or unseen_in_text(text, forbidden_words(self.locked, self.events, actor))):
                raise ValueError("角色心声需要 1–60 字且不涉及他人私密")
            self.state["inner_voices"][actor] = text.strip()
        elif op == "agenda":
            operation(event, {"op", "actor", "text"})
            actor, text = event["actor"], event["text"]
            if (status != "active" or type(actor) is not str or actor not in self.locked["actors"]
                    or type(text) is not str or len(text.strip()) > 120
                    or unseen_in_text(text, forbidden_words(self.locked, self.events, actor))):
                raise ValueError("角色议程需要不超过 120 字且不涉及他人私密")
            if text.strip():
                self.state["agendas"][actor] = text.strip()
            else:
                self.state["agendas"].pop(actor, None)
        elif op == "digest":
            operation(event, {"op", "text", "refs"})
            text, refs = event["text"], event["refs"]
            if (status == "archived" or type(text) is not str or not 1 <= len(text.strip()) <= 200
                    or type(refs) is not list or not 1 <= len(refs) <= 12
                    or any(type(ref) is not str for ref in refs) or len(refs) != len(set(refs))
                    or unseen_in_text(text, forbidden_words(self.locked, self.events, "player"))):
                raise ValueError("阶段回顾需要 1–200 字可公开内容和 1–12 条不重复来源")
            public = {rec["id"] for rec in self.events if event_visible(rec, "player", public_only=True)}
            if set(refs) - public:
                raise ValueError("阶段回顾引用了未公开的事件")
        elif op == "narrator":
            operation(event, {"op", "question", "reply"})
            question, reply = event["question"], event["reply"]
            if (status == "archived" or type(question) is not str or not question.strip()
                    or len(question) > 500 or type(reply) is not str or not reply.strip()
                    or len(reply) > 600):
                raise ValueError("旁白问答记录无效")
        elif op == "wall_anchor":
            operation(event, {"op", "at"} | ({"request_hash"} if "request_hash" in event else set())
                      | ({"rp_timing"} if "rp_timing" in event else set()))
            if "rp_timing" in event:
                timing = event["rp_timing"]
                operation(timing, {"sent_at", "reply_at"})
                replied = aware_time(timing["reply_at"])
                if replied < aware_time(event["at"]) or (
                        timing["sent_at"] is not None and aware_time(timing["sent_at"]) > replied):
                    raise ValueError("消息时间顺序无效")
            if "request_hash" in event and (type(event["request_hash"]) is not str or len(event["request_hash"]) != 64):
                raise ValueError("回合标识无效")
            if status == "archived" or aware_time(event["at"]) < aware_time(self.state["wall_anchor"]):
                raise ValueError("现实时间锚点无效")
            self.state["wall_anchor"] = event["at"]
        elif op == "player_rp":
            operation(event, {"op", "text", "move_to"} if "move_to" in event else {"op", "text"})
            text = event["text"]
            if (status != "active" or type(text) is not str or not text.strip() or len(text) > PLAYER_RP_LIMIT
                    or unseen_in_text(text, forbidden_words(self.locked, self.events, "player"))):
                raise ValueError("玩家 RP 请求无效或涉及未公开信息")
            if "move_to" in event:
                self.move_subject("player", event["move_to"])
        elif op == "player_note":
            operation(event, {"op", "text", "after"})
            text, anchor = event["text"], event["after"]
            if (type(text) is not str or not text.strip() or len(text) > PLAYER_RP_LIMIT
                    or unseen_in_text(text, forbidden_words(self.locked, self.events, "player"))):
                raise ValueError("补写需要 1–1000 字可公开的内容。")
            if anchor not in (None, "opening"):
                row = self.records.get(anchor) if type(anchor) is str else None
                if not row or not event_visible(row, "player", public_only=True) or self.is_note(row):
                    raise ValueError("找不到可补写的历史位置。")
        elif op == "remove_note":
            operation(event, {"op", "target"})
            target = event["target"]
            row = self.records.get(target) if type(target) is str else None
            if not row or not self.is_note(row) or target in self.deleted_notes:
                raise ValueError("找不到可以删除的原话。")
            self.deleted_notes.add(target)
        elif op == "npc_decision":
            operation(event, {"op", "candidate", "approved"})
            id_, approved = event["candidate"], event["approved"]
            review = self.state["npc_suggestions"].get(id_) if type(id_) is str else None
            if status == "archived" or type(approved) is not bool or not review or review["dismissed"]:
                raise ValueError("找不到待确认的 NPC 卡")
            if approved:
                self.register_resident(id_, review)
                del self.state["npc_suggestions"][id_]
            else:
                review["dismissed"] = True
        else:
            raise ValueError("未知事件类型")

    def commit_proposal(self, actor, proposal, id_):
        action = proposal.get("kind") if type(proposal) is dict else None
        extra = {"quantity", "recipient"} if action == "give" else {"quantity"} if action in ("take", "use") else set()
        operation(proposal, PROPOSAL | extra, label="提议")
        if type(actor) is not str or (actor != "world" and actor not in self.locked["actors"]):
            raise ValueError("提议主体未获授权")
        if self.state["lifecycle"] != "active":
            raise ValueError("休眠或归档时不接收提议")
        kind, target, detail, refs, scope, text = (proposal[k] for k in
            ("kind", "target", "detail", "refs", "visibility", "text"))
        allowed_kinds = WORLD_ACTIONS | {"introduce_npc"} if actor == "world" else CHARACTER_ACTIONS
        if type(kind) is not str or kind not in allowed_kinds:
            raise ValueError("kind 应为当前 Agent 职责内的动作类型")
        if target is not None and type(target) is not str:
            raise ValueError("target 应为词条 ID 或 null")
        for field, value, limit in (("detail", detail, 180), ("text", text, 500)):
            if type(value) is not str or not value.strip() or len(value) > limit:
                raise ValueError(f"{field} 需要非空文字，最多 {limit} 字")
        if (type(refs) is not list or len(refs) > 8 or any(type(ref) is not str for ref in refs)
                or len(refs) != len(set(refs))):
            raise ValueError("refs 应为事件 ID 列表，最多 8 条且不能重复")
        private = "world" if actor == "world" else "actor"
        if scope not in ("public", private):
            raise ValueError(f"visibility 应为 public 或 {private}")
        public = scope == "public"
        allowed = {rec["id"] for rec in self.events if event_visible(rec, actor, public)}
        if set(refs) - allowed:
            raise ValueError("refs 引用了该 Agent 未获知或不可公开的事件")
        viewer = "player" if public else actor
        entities = self.state["entities"]
        if self.hidden_proposal_text(detail + text, viewer):
            raise ValueError("在提议中发现不可见信息")
        entity = entities.get(target)
        if kind in {"idle", "discover"}:
            if target is not None:
                raise ValueError("此动作的 target 必须为 null")
        elif not (kind in {"suggest_npc", "introduce_npc"} and target is None) and (
                not entity or not visible(entity["visibility"], "world", "player" if public else actor)):
            raise ValueError("target 需要指向本场景可见的已有词条")
        if kind == "inform" and (not public or target not in self.event_knowledge or len(refs) != 1):
            raise ValueError("转述需公开送达指定角色，并引用一条已公开的原事件")
        evidence = {"detail": detail, "source": id_, "visibility": scope, "actor": actor}
        if kind in ITEM_ACTIONS:
            self.apply_item(kind, target, proposal["quantity"], public, entity, proposal.get("recipient"))
        elif kind in {"discover", "suggest_npc", "introduce_npc", "new_location"}:
            key = stable_name(detail)
            if not key or any(key in map(stable_name, [e["name"], *e["aliases"]]) for e in entities.values()):
                raise ValueError("这个名称已有实体，应沿用稳定 ID")
            new_id = "entity_" + checksum(key)[:20]
            if new_id in entities or new_id in self.state["npc_suggestions"]:
                raise ValueError("新实体 ID 冲突")
            if kind == "discover":
                entities[new_id] = {"id": new_id, "name": detail, "kind": "object", "aliases": [],
                                    "visibility": scope, "neighbors": []}
            elif kind == "new_location":
                if not public or len(detail) > 60 or entity["kind"] != "location" \
                        or entity["visibility"] != "public":
                    raise ValueError("新地点需要公开，名称不超过 60 字，并毗邻一个已公开地点")
                entities[new_id] = {"id": new_id, "name": detail, "kind": "location", "aliases": [],
                                    "visibility": "public", "neighbors": [target]}
                entity["neighbors"] = [*entity.get("neighbors", []), new_id]
            else:
                if not public or len(detail) > 60 or (target is not None and entity["kind"] != "location"):
                    raise ValueError("剧情 NPC 需要可公开的姓名和已知地点，地点未知时可留空")
                review = {"name": detail, "description": text, "location": target, "source": id_, "refs": refs}
                if kind == "suggest_npc":
                    self.state["npc_suggestions"][new_id] = {**review, "dismissed": False}
                else:
                    self.register_resident(new_id, review)
        elif kind == "move":
            if not public:
                raise ValueError("位置更新需要可公开的移动事件")
            self.move_subject(actor, target)
        elif kind in {"interest", "relationship", "activity"}:
            if kind == "relationship" and (entity["kind"] not in {"npc", "character", "player"} or target == actor):
                raise ValueError("relationship 的 target 只能是其他人物的 ID（玩家、角色或 NPC）")
            self.state[{"interest": "interests", "relationship": "relationships", "activity": "activities"}[kind]][
                f"{actor}:{target}:{scope}"] = {**evidence, "target": target}
        elif kind in {"local_event", "thread"}:
            if kind == "local_event":
                key = f"{target}:{stable_name(detail)}"
                if key in self.state["incidents"]:
                    raise ValueError("同一独特事件已提交。请推进其后果或选用日常行动")
                self.state["incidents"][key] = id_
            else:
                self.state["threads"][f"{target}:{scope}"] = {**evidence, "target": target}

    def hidden_proposal_text(self, text, viewer):
        hidden_names = (name for entity in self.state["entities"].values()
                        if not visible(entity["visibility"], "world", viewer)
                        for name in [entity["name"], *entity["aliases"]])
        return (unseen_in_text(text, forbidden_words(self.locked, self.events, viewer))
                or unseen_in_text(text, hidden_names))


    def register_resident(self, id_, review):
        self.state["entities"][id_] = {"id": id_, "name": review["name"], "kind": "npc", "aliases": [],
                                       "visibility": "public", "neighbors": []}
        self.state["position"][id_] = review["location"]
        self.state["resident_cards"][id_] = {key: review[key] for key in ("description", "source", "refs")}

    def move_subject(self, actor, target):
        state = self.state
        if type(target) is not str:
            raise ValueError("移动目的地无效")
        position = state["position"][actor]
        current = state["entities"].get(position, {})
        destination = state["entities"].get(target, {})
        if (target == position or target not in current.get("neighbors", [])
                or destination.get("kind") != "location" or destination.get("visibility") != "public"):
            raise ValueError("从当前位置无法直接前往该地点")
        state["position"][actor] = target

    def apply_item(self, kind, target, quantity, public, entity, recipient):
        if (not public or entity["kind"] != "object" or type(quantity) is not int or not 1 <= quantity <= 999
                or not self.events or self.events[-1]["event"]["op"] != "player_rp"):
            raise ValueError("物品变更需要公开的玩家 RP、物品目标和有效数量")
        inventory = self.state["inventory"]
        held = inventory.get(target, 0)
        if kind == "take":
            stock = self.state["item_stock"].get(target)
            if not stock or stock["location_id"] != self.state["position"]["player"] or stock["quantity"] < quantity:
                raise ValueError("当前位置没有足够的物品可拾取")
            stock["quantity"] -= quantity
            inventory[target] = held + quantity
        elif held < quantity:
            raise ValueError("背包里的物品数量不足")
        elif kind == "give" or target in self.state["consumables"]:
            if kind == "give":
                person = self.state["entities"].get(recipient, {}) if type(recipient) is str else {}
                positions = self.state["position"]
                location = positions.get(recipient) if person else None
                if person and recipient not in positions:
                    location = next((npc.get("location_id") for npc in self.locked["mod"].get("residents", [])
                                     if npc["id"] == recipient), None)
                if (person.get("kind") not in {"character", "npc"} or person["visibility"] != "public"
                        or location is None or location != positions["player"]):
                    raise ValueError("赠送需要一个同场的已知收件人")
                received = self.state["resident_items"].setdefault(recipient, {})
                received[target] = received.get(target, 0) + quantity
            remaining = held - quantity
            if remaining:
                inventory[target] = remaining
            else:
                inventory.pop(target)


def replay_records(locked, records, lineage="fixture"):
    world = Replay(locked, lineage)
    for record in records:
        if type(record) is not dict or set(record) != {"id", "command", "version", "clock", "event"}:
            raise ValueError("存档事件格式无效")
        appended = world.append(record["command"], world.state["version"], record["event"])
        if appended != record:
            raise ValueError("存档事件序列、时间或 ID 不一致")
    return world
