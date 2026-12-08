"""Playable local turn loop using the shared history, context and proposal reducer."""

import json
import re
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from threading import RLock
from uuid import uuid4

import yaml

from garden_engine.admin import AdminService
from garden_engine.context import build_context, public_entities, role_view
from garden_engine.definitions import aware_time, checksum, definition, stable_name
from garden_engine.prompts import build_messages
from garden_engine.store import NotFound, WorldStore
from garden_engine.world import ITEM_ACTIONS, PROPOSAL, forbidden_words, replay_records, unseen_in_text
from garden_eval.api import encode
from garden_eval.cases import clean_object
from garden_eval.templates import fields, load_template, parse_template, validate_card, validate_mod, validate_public_profile

from .queue import MIN_TURN_GAP_SECONDS, TurnQueue
from .runtime import Models, atomic_text, utc


OWNER = "local"
DEMO_CARDS = {
    "window_cat": (
        {"card_id": "window_cat", "name": "窗团", "species": "家猫", "identity": "窗边打盹的小猫",
         "core_personality": "对声音和亮处好奇，按自己的步调行动。",
         "life_form": {"communication": ["动作", "眼神", "猫叫"]}},
        {"name": "阿岚", "identity": "同住的陪伴者"},
    ),
    "windbell": (
        {"card_id": "linli", "name": "林栗", "identity": "风铃镇住户",
         "core_personality": "会留意细节，对熟人热心。遇见新鲜事通常先观察，然后自己决定是否参加。",
         "public_profile": {"identity": "风铃镇住户"}},
        {"name": "青栗", "identity": "邻居"},
    ),
    "traveler": (
        {"card_id": "traveler", "name": "雾桐", "identity": "在旅馆歇脚的旅行者",
         "core_personality": "遇到陌生地方先观察，愿意聊旅途中见过的东西。"},
        {"name": "阿岚", "identity": "旅行同伴"},
    ),
}
DRAFTS = {"mod": "mods/greenhouse_no_0/mod.yaml",
          "character": "templates/character_template.yaml", "player": "templates/player_template.yaml"}
JOB_ID = re.compile(r"[a-zA-Z0-9_-]{8,80}")
VERDICT = {"decision": str, "reason": str, "initiative": (dict, type(None))}
OOC_INSPIRATION = re.compile(r"灵感|建议|启发|接下来|怎么继续|怎么接|做点什么|能做什么|可以做什么|没想法|下一步")
OOC_OPEN_TOPICS = {"这里", "这儿", "这个地方", "这个世界", "当前场景", "近况", "玩法", "规则"}
DISPLAY_TIMEZONES = {"Asia/Shanghai", "America/Chicago", "UTC"}
DEFAULT_DISPLAY_TIMEZONE = "Asia/Shanghai"


def elapsed_seconds(replay, current):
    return max(0, int(current.timestamp()) - int(aware_time(replay.state["wall_anchor"]).timestamp()))


def mock_item_action(current):
    items = current.get("player_items")
    if not items:
        return None, None
    player = items["player"]
    scene = current["input"]["text"]
    tracked = set(items["tracked"]) | set(items["held"])
    verbs = {"take": "拾起|拾取|捡起|拿起|拿走|收起", "use": "吃掉|吃下|吃了|用掉|使用",
             "observe": "看见|看看|看了看|留意到|注意到|端详|打量|看向"}
    for entry in current["entities"]:
        id_, name = entry["id"], entry["name"]
        if id_ not in tracked:
            continue
        names = "|".join(map(re.escape, sorted([name, *entry["aliases"]], key=len, reverse=True)))
        start = rf"^\s*(?:{re.escape(player)}\s*)?(?:先|伸手|轻轻|顺手|随后)*"
        for kind, choices in verbs.items():
            end = r"(?:[，,]?(?:并)?放(?:进|入)背包)?" if kind == "take" else ""
            match = re.fullmatch(start + rf"(?P<verb>{choices})(?:了)?(?:桌上|桌面上|篮子里|手里|背包里)?(?:的)?"
                                  rf"(?:(?P<number>[0-9]{{1,3}}|[一二两三四五六七八九十])\s*[个只份件枚])?"
                                  rf"(?:{names})" + end + r"[。！!\s]*", scene)
            if not match:
                continue
            number = match["number"]
            quantity = int(number) if number and number.isascii() else dict(zip("一二两三四五六七八九十",
                         [1, 2, 2, 3, 4, 5, 6, 7, 8, 9, 10])).get(number, 1)
            held = items["held"].get(id_, 0)
            nearby = items["nearby"].get(id_, 0)
            if kind == "observe":
                if not (held or nearby):
                    return None, None
                line = f"{name}就在{player}眼前。"
                return action_of(kind, id_, line, line), None
            if not 1 <= quantity <= (nearby if kind == "take" else held):
                return None, "当前位置没有足够的物品可拾取。" if kind == "take" else "背包里的物品数量不足。"
            if kind == "use" and match["verb"].startswith("吃") and id_ not in items["consumables"]:
                return None, "这件物品不能吃。"
            if kind == "take":
                verb = "收起了"
            elif match["verb"].startswith("吃"):
                verb = "吃掉了"
            else:
                verb = "用掉了" if id_ in items["consumables"] else "使用了"
            line = f"{player}{verb}{quantity}份{name}。"
            return {**action_of(kind, id_, line, line), "quantity": quantity}, None
    return None, None


def mock_ooc(current, events):
    prompt = stable_name(current["question"])
    related = set(current["related_refs"])
    reference = next((item for item in events if item["id"] in related), None)
    if current["mode"] == "inspiration":
        person = current["focus"] if current["focus_kind"] in ("npc", "character") else next(
            (item["name"] for item in current["entities"] if item["kind"] == "character"), None)
        location = current["location"]
        opener = f"可以先问{person}现在在忙什么，顺着回应决定要不要帮忙。" if person else "可以从眼前一个动作开场：停下来听听周围，再决定往哪里走。"
        follow = f"也可以从{location}附近一个你注意到的细节写起，先留个话头，看看谁会接。" if location else "如果想留一点余地，可以只写一段观察，让其他角色自行回应。"
        return {"reply": opener + "\n\n" + follow, "refs": []}
    if current["location"] and re.search(r"介绍.{0,3}(?:这里|这儿|这个地方|当前场景)|现在在哪|这是哪", prompt):
        return {"reply": f"你目前在{current['location']}。附近有哪些已知路线，可以打开地点图查看。", "refs": []}
    if re.search(r"怎么玩|怎么发|操作|规则|括号|怎么用|玩法", prompt):
        return {"reply": "用第三人称写你想做的动作或想说的话。双层括号内可以问旁白，例如询问遇到的人，或请我给下一个行动一些灵感。", "refs": []}
    if re.search(r"刚才|之前|回顾|总结|发生|说了", prompt) and events:
        picked = reference or events[0]
        return {"reply": f"可以从这条公开记录接下去：{picked['speaker']}写的是「{picked['text']}」",
                "refs": [picked["id"]]}
    if reference:
        return {"reply": f"相关原文是「{reference['text']}」。这段记录之外暂时没有更多可以确认的细节。",
                "refs": [reference["id"]]}
    return {"reply": "我还没找到能确认这件事的公开记录。你可以指出是哪段情节，或者问我从眼前的场景可以怎样继续。",
            "refs": []}


def mock_story(messages):
    if len(messages) == 1:
        text = '{"ok":true}'
    else:
        task = messages[0]["content"].split("【任务与输出契约 · ", 1)[1].split("】", 1)[0]
        data = json.loads(messages[1]["content"])
        current = data["current"]
        if task == "world_ooc":
            return mock_completion(messages, encode(mock_ooc(current, data["memory"]["events"])))
        here = current.get("location")
        entities = current["entities"]
        place = next((e for e in entities if e["id"] == here), None)
        speaker = data["actor"].get("name", "角色")
        mode = current.get("turn", {}).get("mode")
        if task == "open_character":
            cat = data["actor"].get("species") == "家猫"
            channels = data["actor"].get("life_form", {}).get("communication", [])
            speaks = not cat and (not channels or any(re.search("语言|说话|说|口语|人语|对白|语音|对话", channel)
                                                      for channel in channels))
            if mode == "rp":
                lines = ("竖起耳朵，鼻尖动了两下，往旁边挪出一点位置。", "回头看了一眼，轻轻甩了甩尾巴。") if cat else (
                    "朝来声的方向点了点头，顺手把身边的位置空了出来。",
                    "把手边的事情收了个尾，转过身看了过来。",
                    "放轻脚步挪近了一点，抬眼打了个招呼。")
                options = [speaker + line for line in lines]
                earlier = data["memory"]["events"]
                previous = next((event["text"] for event in reversed(earlier) if event["text"] in options), None)
                slot = (options.index(previous) + 1) % len(options) if previous else 0
                line = options[slot] if cat or speaks else f"{speaker}稍作停顿，让对方察觉到了回应。"
                prompt = current["input"]["text"]
                narration = current.get("narration", {})
                if speaks:
                    if re.search(r"shut\s+up\s+and\s+take\s+my\s+money", prompt, re.IGNORECASE):
                        joke = "好好好，甜甜圈还没长腿呢，给你留着一份。" if narration.get("playfulness", 50) >= 45 else "哈哈，看得出来你很急，我给你留着。"
                        emoji = " 🍩" if narration.get("emoji") else ""
                        line = f"{speaker}笑出了声：「{joke}」{emoji}"
                    elif re.search(r"你是谁|你是哪位|你的名字|你叫什么|怎么称呼你", prompt):
                        line = f"{speaker}转过身，说：「我叫{speaker}。」"
                    elif re.search(r"你在.{0,2}(?:干[嘛吗]|干什么|做什么|忙什么)|你忙什么", prompt):
                        line = f"{speaker}把手头的小事收了尾：「刚忙完一点杂事，正想歇口气。你呢？」"
                    elif re.search(r"你好|早上好|打了个招呼|问好", prompt):
                        line = f"{speaker}抬起眼，说：「你好。过来坐一会儿？」"
                action = action_of("observe" if place else "idle", here if place else None,
                                   "回应眼前的动静", line)
            elif place:
                if cat:
                    plans = ("换了个舒服的姿势，在窗台边伸了个懒腰。", "用前爪探了探窗沿，随后坐在光里。")
                else:
                    plans = ("把手边剩下的小事做完，给自己留了一会儿歇息。",
                             "在附近慢慢走了一段，回来看了看刚才放下的东西。",
                             "挑了个安静的位置坐了一会儿，随后起身。")
                past = data["memory"]["developments"]["activities"]
                previous = next((a["detail"] for a in reversed(past) if a["target"] == here), None)
                next_idx = (plans.index(previous) + 1) % len(plans) if previous in plans else current["turn"].get("cycle", 0) % len(plans)
                action = action_of("activity", here, plans[next_idx], speaker + plans[next_idx])
            else:
                action = action_of("idle", None, "歇一会儿", f"{speaker}暂且停在原地。")
            text = encode(action)
        else:
            npc = next((e for e in entities if e["kind"] == "npc"), None)
            initiative = None
            if mode != "rp":
                bakery = next((item for item in entities if item["id"] == "bakery"), None)
                if npc and bakery and npc["id"] == "mary":
                    steps = (f"玛丽把{bakery['name']}门口的木牌翻了一面。",
                             f"玛丽推开{bakery['name']}的窗，让屋里的热气散出去。",
                             f"玛丽在{bakery['name']}门口摆正了空篮子。")
                    line = steps[(current.get("turn", {}).get("cycle", 0) // 2) % len(steps)]
                    initiative = action_of("observe", npc["id"], line, line)
                elif place := next((item for item in entities
                                    if item["id"] == current.get("turn", {}).get("scene_site")), None):
                    steps = ("附近的声音渐渐稀了下来。", "一小片光从边上挪了过去。", "短短安静了一阵，又有细小的声响。")
                    line = place["name"] + steps[(current.get("turn", {}).get("cycle", 0) // 2) % len(steps)]
                    initiative = action_of("observe", place["id"], line, line)
            decision = "allow" if current.get("character_proposal") else "none"
            reason = "现场情境允许继续。"
            if mode == "rp":
                initiative, problem = mock_item_action(current)
                if problem:
                    decision, reason = "reject", problem
            text = encode({"decision": decision, "reason": reason, "initiative": initiative})
    return mock_completion(messages, text)


def mock_completion(messages, text):
    return {"status": 200, "seconds": 0, "body": {
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": max(1, len(encode(messages).encode()) // 4),
                  "completion_tokens": max(1, len(text.encode()) // 4)},
    }}


def action_of(kind, target, detail, text):
    return {"kind": kind, "target": target, "detail": detail, "text": text, "refs": [], "visibility": "public"}


class Garden:
    def __init__(self, root, data, *, vault=None, adapter=None):
        self.root = Path(root).resolve()
        self.data = Path(data).resolve()
        self.drafts = self.data / "drafts"
        self.drafts.mkdir(parents=True, exist_ok=True)
        self.models = Models(self.data, self.root / "profiles.json", mock_story, vault=vault, adapter=adapter)
        self.store = WorldStore(self.data / "worlds.sqlite3")
        self.queue = TurnQueue(self.store)
        self.locks = defaultdict(RLock)
        self.display_lock = RLock()
        self.display_file = self.data / "display.json"
        settings = json.loads(self.display_file.read_text(encoding="utf-8")) if self.display_file.is_file() else {}
        self.display_timezone = settings.get("timezone", DEFAULT_DISPLAY_TIMEZONE)
        if self.display_timezone not in DISPLAY_TIMEZONES:
            self.display_timezone = DEFAULT_DISPLAY_TIMEZONE

    def set_display_timezone(self, timezone):
        if type(timezone) is not str or timezone not in DISPLAY_TIMEZONES:
            raise ValueError("请选择有效的时间显示时区")
        with self.display_lock:
            atomic_text(self.display_file, encode({"timezone": timezone}))
            self.display_timezone = timezone
        return {"timezone": timezone}

    def admin(self):
        profiles = {"models": {**self.models.config["models"], "mock": {
            "model_id": "mock", "capabilities": ["text", "json_object"], "max_output": 512,
            "currency": "CNY", "price_date": "2026-12-01", "tiers": [[16384, 0, 0, 0]],
        }}}
        return AdminService(self.store, OWNER, profiles)

    def draft_text(self, kind):
        if kind not in DRAFTS:
            raise ValueError("未知草稿类型")
        local = self.drafts / (kind + ".yaml")
        return (local if local.is_file() else self.root / DRAFTS[kind]).read_text(encoding="utf-8")

    def draft_data(self, kind, text):
        if type(text) is not str:
            raise ValueError("编辑内容需要 YAML 文本")
        value = parse_template(text.encode())
        if fields(value, {"schema_version": str}, kind)["schema_version"] != "0.1":
            raise ValueError("草稿需要当前 schema_version")
        if kind == "mod":
            validate_mod(value, draft=True)
        else:
            validate_card(value, kind, draft=True)
        return value

    def draft_view(self, kind):
        text = self.draft_text(kind)
        result = {"text": text}
        if kind == "character":
            try:
                result["public_profile"] = validate_public_profile(self.draft_data(kind, text).get("public_profile", {}))
            except ValueError:
                # Keep the raw YAML repairable if the on-disk draft was edited outside the app.
                result["public_profile"] = {}
        return result

    def save_draft(self, kind, text, public_profile=None):
        if kind not in DRAFTS:
            raise ValueError("未知草稿类型")
        data = self.draft_data(kind, text)
        if public_profile is not None:
            if kind != "character":
                raise ValueError("只有角色卡可设置开场公开资料")
            profile = validate_public_profile(public_profile)
            node = yaml.compose(text, Loader=yaml.SafeLoader)
            if node.flow_style:
                raise ValueError("请在此 YAML 的 public_profile 字段内直接编辑")
            if "public_profile" not in data and not profile:
                atomic_text(self.drafts / (kind + ".yaml"), text)
                return {"kind": kind, "saved": True, "text": text}
            value = yaml.safe_dump(profile, allow_unicode=True, default_flow_style=True, sort_keys=False, width=400).strip()
            for key, current in node.value:
                if key.value == "public_profile":
                    # Replace only the value, keeping other authored YAML and comments untouched.
                    tail = current.end_mark.index
                    if isinstance(current, yaml.MappingNode) and not current.flow_style and current.value:
                        tail = current.value[-1][1].end_mark.index
                    if tail < key.end_mark.index:
                        raise ValueError("请直接编辑此 YAML 的 public_profile 别名")
                    prefix = text[:key.end_mark.index] + ": " + value
                    suffix = text[tail:]
                    text = prefix + ("\n" if suffix and suffix[0] not in ("\n", " ", "#") else "") + suffix
                    break
            else:
                point = node.end_mark.index
                prefix = text[:point].rstrip("\n")
                text = prefix + "\npublic_profile: " + value + "\n" + text[point:]
            self.draft_data(kind, text)
        atomic_text(self.drafts / (kind + ".yaml"), text)
        return {"kind": kind, "saved": True, "text": text}

    def demos(self):
        return [load_template(self.root / "templates/demo_mods" / (name + ".yaml"))["manifest"]
                for name in DEMO_CARDS]

    def create(self, world, mode):
        mode = "windbell" if mode == "trial" else mode
        if isinstance(mode, str) and mode in DEMO_CARDS:
            mod = load_template(self.root / "templates/demo_mods" / (mode + ".yaml"))
            mod["manifest"]["name"] += " · 本地试玩"
            card = load_template(self.root / "templates/character_template.yaml")
            player = load_template(self.root / "templates/player_template.yaml")
            card_data, player_data = DEMO_CARDS[mode]
            card.update(card_data)
            player.update(player_data)
            start = utc().isoformat(timespec="seconds")
        elif mode == "draft":
            mod, card, player = [self.draft_data(kind, self.draft_text(kind)) for kind in DRAFTS]
            start = None
        else:
            raise ValueError("未知开档来源")
        locked = definition(mod, [card], player, start=start)
        result = self.admin().create(world, locked)
        # A hand-authored historical start is allowed; schedule from creation wall time.
        self.store.apply(OWNER, world, "creation-anchor", result["version"], {
            "op": "wall_anchor", "at": max(utc(), aware_time(locked["start"])).isoformat(),
        })
        return self.status(world)

    def status(self, world):
        replay = self.store.load(OWNER, world)
        manifest = replay.locked["mod"]["manifest"]
        actors = {id_: card["name"] for id_, card in replay.locked["actors"].items()}
        events, older = self.public_records(replay)
        featured = [event for event in events if event["kind"] in {"activity", "relationship", "interest", "thread", "local_event", "inform"}][-12:]
        return {"world": world, "name": manifest["name"], "clock": replay.state["clock"],
                "wall_anchor": replay.state["wall_anchor"], "lifecycle": replay.state["lifecycle"], "version": replay.state["version"], "characters": list(actors.values()),
                "opening": replay.locked["mod"]["opening"]["text"], "featured": featured,
                "narration": replay.state["narration"],
                "history": events, "older": older, "pending": self.queue.visible(OWNER, world),
                "routes": {role: self.models.choose(replay, role) for role in ("character", "world")}}

    def guest_view(self, world):
        replay = self.store.load(OWNER, world)
        events = role_view(replay, "player", public_only=True, limit=30)
        clock = aware_time(replay.state["clock"])
        if replay.state["lifecycle"] == "active":
            clock += timedelta(seconds=elapsed_seconds(replay, utc()))
        return {"name": replay.locked["mod"]["manifest"]["name"], "clock": clock.isoformat(),
                "lifecycle": replay.state["lifecycle"], "opening": replay.locked["mod"]["opening"]["text"],
                "history": [{field: event[field] for field in ("clock", "speaker", "text")}
                            for event in self.display_records(replay, events)]}

    def public_records(self, replay, before=None):
        history = role_view(replay, "player", public_only=True, limit=max(1, len(replay.events)))
        if before:
            head = next((i for i, event in enumerate(history) if event["id"] == before), None)
            if head is None:
                raise ValueError("历史分页位置无效")
            history = history[:head]
        records = self.display_records(replay, history[-120:])
        return records, records[0]["id"] if len(history) > 120 else None

    def display_records(self, replay, history):
        actors = {id_: card["name"] for id_, card in replay.locked["actors"].items()}
        actors.update(world="世界", player=replay.locked["player"]["name"])
        return [{**{k: evt[k] for k in ("id", "clock", "text", "kind")},
                 "speaker": actors.get(evt["actor"], "世界")} for evt in history]

    def trace(self, world):
        replay = self.store.load(OWNER, world)
        pending = {item["job"]: item for item in self.queue.visible(OWNER, world)}
        batches = {}
        for call in self.models.trace(world):
            _, job, role = call.pop("job").split(":", 2)
            key = "turn-" + job
            rp = replay.commands.get(key + "-rp")
            queued = pending.get(job)
            if job not in batches:
                batches[job] = {
                    "kind": "rp" if rp or queued else next((kind for kind in ("auto", "ooc") if job.startswith(kind + "-")), "manual"),
                    "job": job, "event_id": rp["id"] if rp else None, "text": rp["event"]["text"] if rp else queued["text"] if queued else None,
                    "committed": key + "-time" in replay.commands, "calls": [],
                }
            record = replay.commands.get(key + "-" + role)
            proposal = record["event"]["proposal"] if record else None
            if call["profile"] == "mock":
                call.update(provider="mock", model_id="Mock")
            public = proposal is not None and proposal["visibility"] == "public"
            batches[job]["calls"].append({**call, "role": role, "event_id": record["id"] if public else None,
                                         "reply": proposal["text"] if public else None})
        for batch in batches.values():
            batch["calls"].reverse()
        unstarted = [{"kind": "rp", "job": job, "event_id": None, "text": item["text"], "committed": False,
                      "waiting": not item["error"], "calls": []}
                     for job, item in pending.items() if job not in batches]
        return {"turns": unstarted + list(batches.values())}

    def history(self, world, before):
        records, older = self.public_records(self.store.load(OWNER, world), before)
        return {"history": records, "older": older}

    def worlds(self):
        return [{k: status[k] for k in ("world", "name", "lifecycle")}
                for status in (self.status(key) for key in self.store.list(OWNER))]

    def entity_names(self, entity):
        return {term for name in (entity["name"], *entity["aliases"]) if (term := stable_name(name))}

    def related_public_records(self, replay, entity, terms, limit):
        if not entity and not terms:
            return []
        history = role_view(replay, "player", public_only=True, limit=max(1, len(replay.events)))
        related = [event for event in history if (
            entity and (event["actor"] == entity["id"] or event.get("target") == entity["id"])
        ) or any(term in stable_name(event["text"]) for term in terms)]
        return self.display_records(replay, related[-limit:])

    def known_entities(self, replay):
        public = public_entities(replay)
        mod = replay.locked["mod"]
        locations = {row["id"]: row for row in mod.get("locations", [])}
        start = replay.locked["player"].get("initial_location_id") or mod["opening"].get("location_id")
        known = {"player", *replay.locked["actors"]}
        for location in (start, mod["opening"].get("location_id")):
            while location in public and location not in known and location in locations:
                known.add(location)
                location = locations[location].get("parent_id")

        names = defaultdict(set)
        for id_, entity in public.items():
            for name in self.entity_names(entity):
                if len(name) >= 2:
                    names[name].add(id_)
        pattern = re.compile("|".join(map(re.escape, sorted(names, key=lambda word: (-len(word), word))))) if names else None
        excerpts = [mod["opening"]["text"]]
        for event in role_view(replay, "player", public_only=True, limit=max(1, len(replay.events))):
            if event["actor"] == "player":
                continue
            excerpts.append(event["text"])
            if event["kind"] in {"move", *ITEM_ACTIONS}:
                known.add(event["target"])
            elif event["kind"] == "discover":
                known.add("entity_" + checksum(stable_name(event["detail"]))[:20])
        if pattern:
            for excerpt in excerpts:
                for match in pattern.finditer(stable_name(excerpt)):
                    matches = names[match[0]]
                    if len(matches) == 1:
                        known.update(matches)
        return {id_: entity for id_, entity in public.items() if id_ in known}

    def known_places(self, replay, entities):
        known = {id_: entity for id_, entity in entities.items() if entity["kind"] == "location"}
        parents = {loc["id"]: loc.get("parent_id") for loc in replay.locked["mod"].get("locations", [])}
        positions = replay.state["position"]
        return [{"id": id_, "name": entity["name"], "parent": known.get(parents.get(id_), {}).get("name"),
                 "adjacent": [known[neighbor]["name"] for neighbor in replay.state["entities"][id_]["neighbors"]
                              if neighbor in known],
                 "present": [entities[actor]["name"] for actor, location in positions.items()
                             if location == id_ and actor in entities]}
                for id_, entity in known.items()]

    def describe_item(self, replay, entities, item):
        labels = sorted([item["name"], *item["aliases"]], key=len, reverse=True)
        names = "|".join(map(re.escape, labels))
        people = [entity for entity in entities.values() if entity["kind"] in ("character", "npc")]
        history = role_view(replay, "player", public_only=True, limit=max(1, len(replay.events)))
        fallback = None
        for event in reversed(history):
            if event["actor"] == "player":
                continue
            for clause in re.split(r"[。！？!?；;\n]", event["text"]):
                match = re.search(names, clause)
                if not match:
                    continue
                if fallback is None:
                    person = next((person["name"] for person in people if person["name"] in clause), None)
                    surroundings = next((place for place in ("柜台", "橱窗", "桌上", "篮子") if place in clause), None)
                    where = f"曾出现在{surroundings}附近。" if surroundings else "曾出现在公开剧情中。"
                    if re.match(r"[，, ]*(?:还)?(?:带着热气|热气还没散|冒着热气)", clause[match.end():]):
                        where = where.rstrip("。") + "，还带着热气。"
                    if person:
                        where = f"在与{person}有关的剧情中，" + item["name"] + where
                    else:
                        where = item["name"] + where
                    fallback = (where, event["id"])
                for entity in people:
                    person = re.escape(entity["name"])
                    mentioned = re.search(person, clause)
                    prefix = clause[max(0, mentioned.start() - 8):mentioned.start()] if mentioned else ""
                    if re.search(r"如果|要是|假如|听说|据说|猜(?:测|想)?|以为|问$", prefix):
                        continue
                    lead = r"(?:说(?:[：:]?\s*[「“\"]?\s*(?:我|她|他|它|自己))?|表示(?:自己)?|平时|一向|很|挺|最){0,3}"
                    object_ref = rf"(?:这款|这种|这个)?(?:{names})"
                    if re.search(rf"{person}{lead}(?:喜欢(?:吃)?|爱吃|钟爱)\s*{object_ref}", clause):
                        return f"是{entity['name']}喜欢吃的{item['name']}。", event["id"]
                    maker = r"(?:亲手|刚刚?|今天|刚才)?(?:烤了|烤制了|烤好(?:了)?|做了|做好(?:了)?)"
                    if (re.search(rf"{person}{maker}\s*(?:[一两二三四五六七八九十0-9]+[份个只])?{object_ref}", clause)
                            or re.search(rf"(?:{names})\s*是{person}(?:亲手)?(?:烤|做)的", clause)):
                        verb = "烤" if "烤" in clause else "做"
                        return f"是{entity['name']}{verb}的{item['name']}。", event["id"]
        return fallback or ("暂无可归纳的公开物品记录。", None)

    def directory(self, world, entry=None):
        replay = self.store.load(OWNER, world)
        entities = self.known_entities(replay)
        if entry is None:
            inventory = [{"id": id_, "name": entities[id_]["name"], "quantity": amount}
                         for id_, amount in replay.state["inventory"].items() if id_ in entities]
            visible = []
            for id_, entity in entities.items():
                profile = validate_public_profile(replay.locked["actors"].get(id_, {}).get("public_profile", {}))
                visible.append({**entity, "public_profile": profile} if profile else entity)
            return {"entities": visible, "places": self.known_places(replay, entities),
                    "inventory": sorted(inventory, key=lambda item: item["name"])}
        entity = entities.get(entry)
        if entity is None:
            raise NotFound("词条不存在")
        other_names = {name for other_id, other in entities.items() if other_id != entry
                       for name in self.entity_names(other)}
        terms = {name for name in self.entity_names(entity) - other_names if len(name) >= 2}
        sources = self.related_public_records(replay, entity, terms, limit=12)
        if entity["kind"] == "object":
            description, source_id = self.describe_item(replay, entities, entity)
            if source_id:
                snapshot = role_view(replay, "player", public_only=True, limit=max(1, len(replay.events)))
                evidence = next(record for record in snapshot if record["id"] == source_id)
                sources = self.display_records(replay, [evidence]) + [record for record in sources if record["id"] != source_id]
            return {"entity": entity, "identity": description, "sources": sources, "description_source": source_id}
        return {"entity": entity, "identity": self.public_identity(replay, entities, entity), "sources": sources}

    def ooc(self, world, text, *, consent=False):
        if type(text) is not str or not text.strip() or len(text) > 500:
            raise ValueError("旁白问题需要 1–500 字")
        replay = self.store.load(OWNER, world)
        query = stable_name(text)
        identity = re.fullmatch(
            r"(?:请问|请)?(?:(?:谁是|介绍一下|介绍)(.+)|(.+?)(?:是谁|是什么人|是什么身份|是做什么的|是干什么的)[啊呀呢吗]*)",
            query,
        )
        subject = (identity[1] or identity[2]) if identity else None
        if subject in OOC_OPEN_TOPICS:
            subject = None
        entities = self.known_entities(replay)
        matches = []
        for entity in entities.values():
            names = self.entity_names(entity)
            matching = [name for name in names if (name == subject if subject else name in query)]
            if matching:
                matches.append((max(map(len, matching)), entity, names))
        top_length = max((size for size, _, _ in matches), default=0)
        top = [(entity, names) for size, entity, names in matches if size == top_length]
        entity, terms = top[0] if len(top) == 1 else (None, set())
        if len(top) > 1 and (subject or any(query in names for _, names in top)):
            return {"reply": "有多个同名对象，可以再补一句你指的是哪一位。", "sources": []}
        if subject or entity and query in terms:
            if not entity:
                return {"reply": "目前还没有遇到这位人物或这个条目。", "sources": []}
            return {"reply": self.public_identity(replay, entities, entity),
                    "sources": self.related_public_records(replay, entity, terms, limit=3)}

        known_names = {name for visible in entities.values() for name in self.entity_names(visible)}
        undisclosed = {name for hidden_id, hidden in replay.state["entities"].items() if hidden_id not in entities
                       for name in self.entity_names(hidden)} - known_names
        withheld = (*forbidden_words(replay.locked, replay.events, "player"), *undisclosed)
        if unseen_in_text(text, withheld):
            return {"reply": "这部分目前没有可用的已知资料。可以从你已经见到的人或事情聊起。", "sources": []}

        public_history = role_view(replay, "player", public_only=True, limit=max(1, len(replay.events)))
        related = self.related_public_records(replay, entity, terms, limit=3)
        recent = self.display_records(replay, public_history[-5:])
        evidence = {}
        for record in [*reversed(related), *reversed(recent)]:
            if not unseen_in_text(record["text"], withheld):
                evidence.setdefault(record["id"], record)
        visible = list(entities.values())
        if entity:
            visible = [entity, *(item for item in visible if item["id"] != entity["id"])]
        position = entities.get(replay.state["position"].get("player"))
        opening = replay.locked["mod"]["opening"]["text"]
        current = {
            "question": text.strip(),
            "mode": "inspiration" if OOC_INSPIRATION.search(query) else "question",
            "focus": entity["name"][:80] if entity else None,
            "focus_kind": entity["kind"] if entity else None,
            "location": position["name"][:80] if position else None,
            "opening": opening[:300] if not unseen_in_text(opening, withheld) else None,
            "entities": [{"name": item["name"][:80], "kind": item["kind"]} for item in visible[:24]],
            "related_refs": [record["id"] for record in related if record["id"] in evidence],
        }
        excerpts = [{**record, "text": record["text"][:220]} for record in list(evidence.values())[:6]]
        profile = self.models.choose(replay, "world")
        if profile != "mock" and not consent:
            return self.narrator_fallback(current, excerpts, evidence, "本次用离线旁白回答。")
        job = "ooc-" + uuid4().hex
        try:
            response = self.models.call(profile, build_messages("world_ooc", current=current,
                                        memory={"events": excerpts}), f"{world}:{job}:world",
                                        consent=consent, output=420)
        except ValueError:
            return {**self.narrator_fallback(current, excerpts, evidence, "世界模型暂时不可用，已用离线旁白回答。"),
                    "call_id": job}
        answer = clean_object(response, {"reply": str, "refs": list})
        known_refs = {item["id"] for item in excerpts}
        if (not answer or not 1 <= len(answer["reply"].strip()) <= 550 or len(answer["refs"]) > 4
                or any(type(ref) is not str or ref not in known_refs for ref in answer["refs"])
                or unseen_in_text(answer["reply"], withheld)):
            return {**self.narrator_fallback(current, excerpts, evidence, "世界模型的答复未通过校验，已用离线旁白回答。"),
                    "call_id": job}
        return {"reply": answer["reply"].strip(),
                "sources": [evidence[ref] for ref in dict.fromkeys(answer["refs"])], "call_id": job}

    @staticmethod
    def narrator_fallback(current, excerpts, evidence, note):
        answer = mock_ooc(current, excerpts)
        return {"reply": answer["reply"], "sources": [evidence[ref] for ref in answer["refs"]], "note": note}

    def public_identity(self, replay, entities, entity):
        name = entity["name"]
        if entity["kind"] == "npc":
            resident = next((row for row in replay.locked["mod"].get("residents", [])
                             if row["id"] == entity["id"]), {})
            role = resident.get("role")
            location = entities.get(resident.get("location_id"))
            if isinstance(role, str) and role.strip():
                if location and location["kind"] == "location" and role.endswith("店主"):
                    return f"{name}是{location['name']}的店主。"
                return f"{name}是{role}。"
            return f"{name}是这个世界的居民，目前没有进一步的公开身份资料。"
        descriptions = {"character": "本存档中的角色", "player": "你的玩家角色",
                        "location": "已公开的地点", "object": "已公开的物品"}
        return f"{name}是{descriptions[entity['kind']]}。"

    def set_narration(self, world, version, settings):
        with self.locks[world]:
            self.store.apply(OWNER, world, "narration-" + uuid4().hex, version,
                             {"op": "narration", "settings": settings})
            return self.status(world)

    def lifecycle(self, world, requested, version):
        with self.locks[world]:
            replay = self.store.load(OWNER, world)
            now = utc()
            anchor = max(now, aware_time(replay.state["wall_anchor"]))
            entries = []
            if replay.state["lifecycle"] == "active" and requested in ("sleeping", "archived"):
                elapsed = elapsed_seconds(replay, now)
                if elapsed:
                    entries.append(("freeze-clock-" + uuid4().hex, {"op": "advance", "seconds": elapsed}))
            entries.append(("life-" + uuid4().hex, {"op": "lifecycle", "status": requested}))
            if requested == "active":
                entries.append(("wake-anchor-" + uuid4().hex, {"op": "wall_anchor", "at": anchor.isoformat()}))
            self.store.apply_batch(OWNER, world, version, entries)
            return self.status(world)

    def draft_round(self, replay, key, kind, text, minutes, current):
        pending = replay_records(replay.locked, replay.events, replay.lineage)
        entries = []
        anchor = aware_time(replay.state["wall_anchor"])
        elapsed = elapsed_seconds(replay, current)
        advance = elapsed + (minutes * 60 if kind == "advance" else 0)
        if advance:
            entries.append((key + "-clock", {"op": "advance", "seconds": advance}))
        entries.append((key + "-time", {"op": "wall_anchor", "at": max(anchor, current).isoformat(),
                                       "request_hash": checksum([kind, text, minutes])}))
        for command, event in entries:
            pending.append(command, pending.state["version"], event)
        if kind == "rp":
            # Validate the pending input without making it visible in history before the turn is accepted.
            probe = replay_records(replay.locked, replay.events, replay.lineage)
            probe.append(key + "-rp", probe.state["version"], {"op": "player_rp", "text": text})
        return pending, entries

    def turn(self, world, kind, job, version, *, text=None, minutes=None, consent=False, current=None):
        if kind not in {"rp", "advance", "auto"} or type(job) is not str or not JOB_ID.fullmatch(job):
            raise ValueError("请求类型或 ID 无效")
        if kind == "advance" and (type(minutes) is not int or not 1 <= minutes <= 1440):
            raise ValueError("手动推进需要 1–1440 分钟")
        with self.locks[world]:
            replay = self.store.load(OWNER, world)
            key = "turn-" + job
            if key + "-time" in replay.commands:
                if replay.commands[key + "-time"]["event"]["request_hash"] != checksum([kind, text, minutes]):
                    raise ValueError("回合 ID 已用于不同输入")
                return self.status(world)
            if type(version) is not int or replay.state["version"] != version:
                raise ValueError("存档已变化，请刷新后重试")
            if replay.state["lifecycle"] != "active":
                raise ValueError("请先唤醒存档")
            current = current or utc()
            pending, entries = self.draft_round(replay, key, kind, text, minutes, current)
            actor = next(iter(pending.locked["actors"]))
            if kind == "auto":
                return self.autonomous_step(world, job, version, pending, entries, actor, replay)
            scene_input = ("rp", text) if kind == "rp" else None
            turn = {"mode": kind, "commit_pending": True,
                    "player_action_is_proposal": kind == "rp", "npc_low_frequency": True,
                    "scene_site": pending.state["position"].get("player")}
            route_character = self.models.choose(pending, "character")
            route_world = self.models.choose(pending, "world")
            base = f"{world}:{job}"
            if any(route != "mock" for route in (route_character, route_world)):
                self.require_modes((route_character, route_world), kind, consent)
            response = self.models.call(route_character, build_context(
                pending, "open_character", actor=actor, scene_input=scene_input, turn=turn,
                input_bytes=self.models.context_budget(route_character)), base + ":character",
                consent=consent, automated=kind == "auto")
            try:
                proposal = self.parse_proposal(response)
            except ValueError as error:
                raise ValueError(f"角色档位 {route_character} 已返回。{error} 本轮未入档，尚未调用世界模型。") from error
            if proposal["kind"] == "observe" and proposal["target"] is None:
                location = pending.state["position"].get(actor)
                if location is not None:
                    proposal["target"] = location
            if proposal["visibility"] == "public":
                exposed = {field: value for field, value in proposal.items() if field != "text"}
            else:
                exposed = {field: proposal[field] for field in ("kind", "target", "visibility")}
            response = self.models.call(route_world, build_context(
                pending, "open_world", character_proposal=exposed, scene_input=scene_input, turn=turn,
                input_bytes=self.models.context_budget(route_world)), base + ":world",
                consent=consent, automated=kind == "auto")
            verdict = clean_object(response, VERDICT)
            hidden_entities = [name for e in replay.state["entities"].values() if e["visibility"] != "public"
                               for name in [e["name"], *e["aliases"]]]
            if (not verdict or verdict["decision"] not in {"allow", "reject"}
                    or not 1 <= len(verdict["reason"].strip()) <= 180
                    or unseen_in_text(verdict["reason"], forbidden_words(replay.locked, replay.events, "player"))
                    or unseen_in_text(verdict["reason"], hidden_entities)):
                raise ValueError("世界裁定格式或可见性无效，本轮未提交")
            if verdict["decision"] == "reject" and kind == "rp":
                return {"rejected": True, "reason": verdict["reason"], **self.status(world)}
            initiative = verdict["initiative"]
            if (kind == "rp" and initiative is not None and initiative.keys() == PROPOSAL
                    and initiative.get("kind") in ("observe", "idle")
                    and initiative["visibility"] == proposal["visibility"] == "public"
                    and type(initiative["text"]) is str and type(proposal["text"]) is str
                    and stable_name(initiative["text"]) == stable_name(proposal["text"])):
                initiative = None
            item_action = initiative is not None and initiative.get("kind") in ("take", "use")
            if item_action and (kind != "rp" or verdict["decision"] != "allow"):
                raise ValueError("物品变更必须来自已许可的玩家 RP")
            if kind == "rp":
                entries.append((key + "-rp", {"op": "player_rp", "text": text}))
            if item_action:
                entries.append((key + "-world", {"op": "propose", "actor": "world", "proposal": initiative}))
            if verdict["decision"] == "allow":
                entries.append((key + "-character", {"op": "propose", "actor": actor, "proposal": proposal}))
            if initiative is not None and not item_action:
                entries.append((key + "-world", {"op": "propose", "actor": "world", "proposal": initiative}))
            self.store.apply_batch(OWNER, world, version, entries)
            return self.status(world)

    def parse_proposal(self, raw):
        try:
            item = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ValueError("返回内容无法解析为 JSON。") from exc
        if type(item) is not dict:
            raise ValueError("返回内容需要是一个角色提议对象。")
        item.setdefault("refs", [])
        if item.get("kind") in ("idle", "observe"):
            item.setdefault("target", None)
        missing = PROPOSAL - item.keys()
        if missing:
            raise ValueError("角色提议缺少字段 " + "、".join(sorted(missing)) + "。")
        return {field: item[field] for field in PROPOSAL}

    def require_modes(self, routes, kind, consent):
        if kind == "auto" or not consent:
            raise ValueError("真实模型目前只支持已确认的手动调用")
        for route in routes:
            if route != "mock" and route not in self.models.config["models"]:
                raise ValueError("存档包含尚未配置的模型路由")

    def enqueue_rp(self, world, job, text, consent=False, routes=None, current=None):
        if type(job) is not str or not JOB_ID.fullmatch(job):
            raise ValueError("请求 ID 无效")
        replay = self.store.load(OWNER, world)
        if self.queue.received(OWNER, world, job, text):
            return self.status(world)
        done = replay.commands.get("turn-" + job + "-time")
        if done:
            if done["event"]["request_hash"] != checksum(["rp", text, None]):
                raise ValueError("回合 ID 已用于不同输入")
            return self.status(world)
        def validate(fragment):
            replay.control({"op": "player_rp", "text": fragment}, "player_rp")

        validate(text)
        chosen = {role: self.models.choose(replay, role) for role in ("character", "world")}
        if routes != chosen:
            raise ValueError("模型路由已经改变，请刷新再发送")
        if any(route != "mock" for route in chosen.values()):
            self.require_modes(chosen.values(), "rp", consent)
        self.queue.add(OWNER, world, job, text, chosen, (current or utc()).timestamp(), validate=validate)
        return self.status(world)

    def discard_rp(self, world, job):
        if type(job) is not str or not JOB_ID.fullmatch(job):
            raise ValueError("请求 ID 无效")
        self.store.load(OWNER, world)
        recovered = self.queue.discard(OWNER, world, job)
        if recovered is None:
            raise ValueError("这条 RP 已开始处理或已完成")
        return {**self.status(world), "recovered_text": recovered}

    def run_pending(self, current=None):
        current = current or utc()
        performed = []
        seen = set()
        for world, job in self.queue.ready(OWNER, current.timestamp()):
            if world in seen or not self.locks[world].acquire(blocking=False):
                continue
            seen.add(world)
            try:
                replay = self.store.load(OWNER, world)
                if replay.state["lifecycle"] == "sleeping":
                    continue
                work = self.queue.claim(OWNER, world, job, current.timestamp())
                if work is None:
                    continue
                text, routes = work
                if "turn-" + job + "-time" in replay.commands:
                    self.queue.finish(OWNER, world, job, next_at=current.timestamp() + MIN_TURN_GAP_SECONDS)
                    continue
                chosen = {role: self.models.choose(replay, role) for role in ("character", "world")}
                if chosen != routes:
                    raise ValueError("模型路由已变化，请取回后重新发送")
                result = self.turn(world, "rp", job, replay.state["version"], text=text, consent=True, current=current)
                reason = result.get("reason") if result.get("rejected") else None
                self.queue.finish(OWNER, world, job, reason,
                                  next_at=max(current, utc()).timestamp() + MIN_TURN_GAP_SECONDS)
                performed.append(world)
            except (ValueError, KeyError, OSError) as error:
                self.queue.finish(OWNER, world, job, str(error) or "本轮暂未提交")
            finally:
                self.locks[world].release()
        return performed

    def autonomy_schedule(self, replay):
        rolls = {record["id"] for record in replay.events if record["command"].startswith("turn-auto-")
                 and record["command"].endswith("-time")}
        anchor = next((record for record in reversed(replay.events) if record["event"]["op"] == "wall_anchor"
                       and (record["command"] == "creation-anchor" or record["command"].startswith("wake-anchor-")
                            or record["id"] in rolls)), None)
        number = len(rolls)
        at = anchor["event"]["at"] if anchor else replay.locked["start"]
        minutes = 65 + int(checksum([replay.lineage, at, number])[:6], 16) % 52
        return aware_time(at) + timedelta(minutes=minutes), number

    def autonomous_step(self, world, job, version, pending, entries, actor, replay):
        _, cycle = self.autonomy_schedule(replay)
        role = "character" if cycle % 2 else "world"
        turn = {"mode": "auto", "cycle": cycle, "scene_site": pending.state["position"].get("player")}
        messages = build_context(pending, "open_" + role, actor=actor if role == "character" else None, turn=turn)
        answer = self.models.call("mock", messages, f"{world}:{job}:{role}", automated=True)
        if role == "character":
            proposal = self.parse_proposal(answer)
            author = actor
        else:
            verdict = clean_object(answer, VERDICT)
            if not verdict or verdict["decision"] != "none":
                raise ValueError("离线世界步进返回无效")
            proposal = verdict["initiative"]
            author = "world"
        if proposal is not None:
            entries.append((f"turn-{job}-{role}", {"op": "propose", "actor": author, "proposal": proposal}))
        self.store.apply_batch(OWNER, world, version, entries)
        return self.status(world)

    def run_due(self, current=None):
        current = current or utc()
        performed = []
        for world in self.store.list(OWNER):
            if not self.locks[world].acquire(blocking=False):
                continue
            try:
                replay = self.store.load(OWNER, world)
                due, cycle = self.autonomy_schedule(replay)
                bucket = int(current.timestamp() // (30 * 60))
                job = f"auto-{cycle:08d}-{bucket:08d}"
                role = "character" if cycle % 2 else "world"
                if (replay.state["lifecycle"] != "active" or current < due
                        or self.models.existing_attempt(f"{world}:{job}:{role}")):
                    continue
                self.turn(world, "auto", job, replay.state["version"], current=current)
                performed.append(world)
            except (ValueError, KeyError):
                continue
            finally:
                self.locks[world].release()
        return performed
