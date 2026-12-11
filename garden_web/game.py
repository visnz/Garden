"""Playable local turn loop using the shared history, context and proposal reducer."""

import json
import re
import shutil
from collections import defaultdict
from datetime import timedelta
from pathlib import Path
from threading import RLock
from uuid import uuid4

import yaml

from garden_engine.admin import AdminService
from garden_engine.context import build_context, event_view, player_notes, public_entities, role_view
from garden_engine.definitions import aware_time, checksum, definition, stable_name
from garden_engine.prompts import BOOK, build_messages
from garden_engine.references import resolve_references
from garden_engine.store import NotFound, ProposalError, WorldStore
from garden_engine.world import (ITEM_ACTIONS, PROPOSAL, event_visible, forbidden_words, proposal_event, replay_records,
                                 unseen_in_text)
from garden_eval.api import encode
from garden_eval.cases import clean_object
from garden_eval.templates import fields, load_template, parse_template, validate_card, validate_mod, validate_public_profile

from .authoring import mock_character_draft
from .catalog import Catalog
from .diagnostics import ServerLog, model_json
from .images import Illustrations
from .queue import MIN_TURN_GAP_SECONDS, SupersededRP, TurnQueue, attempt_id
from .runtime import Models, atomic_text, utc
from .screenplay import render_screenplay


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
GREENHOUSE = "greenhouse_trial"
DEMO_SOURCES = (GREENHOUSE, *DEMO_CARDS)
DRAFTS = {"mod": "mods/greenhouse_no_0/mod.yaml",
          "character": "templates/character_template.yaml", "player": "templates/player_template.yaml"}
JOB_ID = re.compile(r"[a-zA-Z0-9_-]{8,80}")
VERDICT = {"decision": str, "reason": str, "initiative": (dict, type(None))}
OOC_INSPIRATION = re.compile(r"灵感|建议|启发|接下来|怎么继续|怎么接|做点什么|能做什么|可以做什么|没想法|下一步")
AMBIENT_ASK = re.compile(r"催促|催更|催一催|催一下|转场|切一[些点]|推进剧情|往下走|继续走|描写|描绘|写一写"
                         r"|氛围|天气|下雪|落雪|(?:环境|场景|世界)描述")
OOC_OPEN_TOPICS = {"这里", "这儿", "这个地方", "这个世界", "当前场景", "近况", "玩法", "规则"}
ITEM_GUIDE = ("直接写动作就行，例如「行旅人拿起工作台上的黄铜铃」或「行旅人使用黄铜铃」。"
              "输入 @ 可从词条里选具体物品或人物，例如「行旅人把 @草莓蛋糕 递给 @女儿」。"
              "拾取要同场可拿，使用或赠送要先放在背包里。输入框下方的「指南」可以随时打开。")
DISPLAY_TIMEZONES = {"Asia/Shanghai", "America/Chicago", "UTC"}
DEFAULT_DISPLAY_TIMEZONE = "Asia/Shanghai"
SIGN_REPAIRED = "玛丽换好了招牌的挂绳"
SIGN_REHUNG = "玛丽把招牌挂回面包房，照常开门"
SCENE_IDLE = timedelta(minutes=10)
ROUTINE_LABELS = {"sleep": "睡觉中", "meal": "用餐中", "rest": "歇息中"}
AUTO_INSPIRE_QUESTION = "（主动灵感）接下来可以怎么写？"
DIGEST_INTERVAL = 20
MAP_RECENT_WINDOW = 80
MOVE_CUE = re.compile(r"移动|前往|走进|走到|来到|过去|去|回|赶|逛|溜")
CHARACTER_ROLES = ("character", "support")
WAKE_CHARACTER = re.compile(r"(?:不想|不要|没有|避免|别|没|不)?(?:叫醒|唤醒|喊醒|摇醒|推醒)")


def elapsed_seconds(replay, current):
    return max(0, int(current.timestamp()) - int(aware_time(replay.state["wall_anchor"]).timestamp()))


def is_asleep(replay, actor):
    routine = replay.routine_of(actor)
    return routine is not None and routine["phase"] == "sleep"


def model_format_error(raw):
    if not raw.strip():
        return "返回正文为空"
    try:
        item = json.loads(raw)
    except (ValueError, RecursionError):
        return "返回内容无法解析为 JSON"
    if type(item) is not dict:
        return "返回值需要是一个 JSON 对象"
    missing = [field for field in VERDICT if field not in item]
    if missing:
        return "缺少字段 " + "、".join(missing)
    extra = item.keys() - VERDICT.keys()
    if extra:
        return f"JSON 多出 {len(extra)} 个未定义字段"
    for field, expected in (("decision", "字符串"), ("reason", "字符串"), ("initiative", "对象或 null")):
        types = VERDICT[field]
        if type(item[field]) not in (types if isinstance(types, tuple) else (types,)):
            return f"{field} 应为{expected}"
    return "JSON 含重复字段"


def clean_verdict(raw):
    """Parse a world verdict; undeclared top-level extras are dropped (and reported) instead of
    failing the whole turn. Missing or mistyped declared fields still fail."""
    reserved = set(VERDICT) | {"split_after", "player_move_to"}
    try:
        def unique(pairs):
            obj = dict(pairs)
            if len(obj) != len(pairs):
                raise ValueError("duplicate JSON key")
            return obj
        parsed = json.loads(raw, object_pairs_hook=unique)
    except (TypeError, ValueError, RecursionError):
        return None, []
    if type(parsed) is not dict:
        return None, []
    dropped = sorted(key for key in parsed if key not in reserved)
    obj = {key: parsed[key] for key in parsed if key in reserved}
    for field, expected in VERDICT.items():
        if field not in obj or type(obj[field]) not in (expected if isinstance(expected, tuple) else (expected,)):
            return None, dropped
    if "split_after" in obj and type(obj["split_after"]) not in (int, type(None)):
        return None, dropped
    return obj, dropped


def recovery_hint(error):
    if error.startswith("事件字段不符合契约"):
        detail = error.removeprefix("事件字段不符合契约").strip("：: ")
        return ("点「重试」取回原文。可以按上面的字段提示排查，或直接重发。" if detail
                else "点「重试」取回原文。这条旧记录只保存了错误类别，可以直接重发。")
    if "本轮上下文超过" in error:
        return "点「重试」取回原文。若再次超限，可分成几轮发送，或在「全局管理 → 模型接入」调大该档位的输入上限。"
    if "模型回复达到输出上限" in error:
        return "模型的回复写到一半被截断。点「重试」取回原文，也可在「全局管理 → 模型接入」调高对应档位的剧情输出上限。"
    if "等待供应商回复超时" in error:
        return "这次等供应商回复超时。点「重试」可带回原文。"
    if " · HTTP 401 · " in error or " · HTTP 403 · " in error:
        return "先在「全局管理 → 模型接入」检查这个档位的 Key 与访问权限，再点「重试」。"
    if " · HTTP 429 · " in error:
        return "供应商暂时限制调用。稍等后可点「重试」，也可以切换存档档位。"
    if "格式" in error or "JSON" in error or "提议缺少字段" in error or "提议对象" in error:
        return "点「重试」可带回原文。若同一档位反复返回这种格式，可以在存档设置换一个档位。"
    if "提议引用了" in error or "refs 引用了" in error or "说明含未公开信息" in error:
        return "模型用了当前场景不能引用的信息。点「重试」后可直接重发原文。"
    if "提议校验失败" in error:
        return "点「重试」取回原文后可直接重发。若同一档位反复出现，可在存档设置切换对应模型。"
    return None


def public_proposal(proposal):
    if proposal["visibility"] == "public":
        return {field: value for field, value in proposal.items() if field not in ("text", "inner_voice", "agenda")}
    return {field: proposal[field] for field in ("kind", "target", "visibility")}


def pop_weather(raw):
    """Split the optional top-level weather phrase out of a world verdict body."""
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):
        return raw, None
    if type(obj) is not dict or type(obj.get("weather")) is not str:
        return raw, None
    weather = obj["weather"].strip()
    rest = {key: value for key, value in obj.items() if key != "weather"}
    return json.dumps(rest, ensure_ascii=False), weather or None


def world_portrays_character(initiative, cards):
    if not cards or not initiative or initiative.get("visibility") != "public" or type(initiative.get("text")) is not str:
        return False
    names = "|".join(re.escape(card["name"]) for card in cards.values())
    opening = re.compile(rf"^\s*(?:(?:这时|此时|随后|片刻后)[，,]?\s*)?(?:{names})")
    action = re.compile(r"^\s*(?:在|从|把|拿起|抬起|伸手|转身|迈步|走进|走出|开口|问道|说道|回答|点头|摇头)")
    for paragraph in re.split(r"\n\s*\n", initiative["text"]):
        if opening.match(paragraph) and re.search(r"[「『“]", paragraph):
            return True
        for sentence in re.split(r"[。！？\n]+", paragraph):
            match = opening.match(sentence)
            if match and action.match(sentence[match.end():]):
                return True
    return False


def player_move_target(replay, text, known):
    """Recognize an explicit move to one known neighboring location."""
    state = replay.state
    origin = state["entities"].get(state["position"]["player"], {})
    player = re.escape(replay.locked["player"]["name"])
    unquoted = re.sub(r'「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"', " ", text)
    # Read a completed/declared action at a clause boundary, never someone's reported dialogue.
    begin = rf"(?:^|[。！？；，、\n])\s*(?:(?:我|{player})\s*)?(?:已经|随后|然后|便|就)?\s*"
    move = (r"(?:(?:穿过|离开|走出|钻出)[^。！？；，\n]{1,24}?(?:来到|到达|走到|回到|下到|到了?)|"
            r"走到|走进|来到|前往|到达|回到|传送到|走去了?|跑到|下到|去了?|回了)了?")
    if len(list(re.finditer(begin + move, unquoted))) != 1:
        return None
    matches = set()
    for target in set(origin.get("neighbors", [])) & known.keys():
        place = known[target]
        names = "|".join(map(re.escape, sorted([place["name"], *place["aliases"]], key=len, reverse=True)))
        if re.search(begin + move + rf"\s*(?:了\s*)?(?:{names})(?=$|[。！？；，、\s上里内外旁边]|坐下|停下|站定)", unquoted):
            matches.add(target)
    return next(iter(matches)) if len(matches) == 1 else None

def mock_item_action(current):
    items = current.get("player_items")
    if not items:
        return None, None
    player = items["player"]
    scene = current["input"]["text"]
    refs = current.get("turn", {}).get("entity_refs", [])
    pinned_items = {ref["id"] for ref in refs if ref["kind"] == "object"}
    tracked = set(items["tracked"]) | set(items["held"])
    verbs = {"take": "拾起|拾取|捡起|拿起|拿走|收起", "use": "吃掉|吃下|吃了|用掉|使用",
             "observe": "看见|看看|看了看|留意到|注意到|端详|打量|看向"}
    for entry in current["entities"]:
        id_, name = entry["id"], entry["name"]
        if id_ not in tracked or (pinned_items and id_ not in pinned_items):
            continue
        names = "|".join(map(re.escape, sorted([name, *entry["aliases"]], key=len, reverse=True)))
        start = rf"^\s*(?:{re.escape(player)}\s*)?(?:先|伸手|轻轻|顺手|随后)*"
        give = re.fullmatch(start + rf"(?:把|将)\s*(?:(一)\s*[个只份件枚])?\s*(?:{names})\s*(?:递给|送给|交给|给)\s*(.+?)[。！!\s]*", scene)
        if give:
            peers = [person for person in current["entities"] if person["kind"] in ("character", "npc")
                     and any(stable_name(give[2]) == stable_name(label) for label in [person["name"], *person["aliases"]])]
            if len(peers) == 1 and items["held"].get(id_, 0) > 0:
                person, = peers
                line = f"{player}把{name}递给{person['name']}。"
                return {**action_of("give", id_, line, line), "quantity": 1, "recipient": person["id"]}, None
            return None, "请确认背包里有这件物品，并写清要送给哪一位同场人物。"
        for kind, choices in verbs.items():
            end = r"(?:[，,]?(?:并)?放(?:进|入)背包)?" if kind == "take" else ""
            match = re.fullmatch(start + rf"(?P<verb>{choices})(?:了)?\s*(?:桌上|桌面上|篮子里|手里|背包里)?(?:的)?"
                                  rf"(?:(?P<number>[0-9]{{1,3}}|[一二两三四五六七八九十])\s*[个只份件枚块])?\s*"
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
        present = current["present"]
        person = current["focus"] if current["focus"] in present else next(iter(present), None)
        location = current["location"]
        pause = "也可以暂时不接话，写下角色在这段停顿里注意到什么。"
        if "换一批" in prompt and stable_name(pause) not in prompt:
            opener = f"可以留心{person}手头的事，给对方一点先开口的空间。" if person else "可以先停下脚步，留意最容易被忽略的响动。"
            return {"reply": opener + "\n\n" + pause, "refs": []}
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


def windbell_sign(data, *, character):
    current = data["current"]
    entities = {entity["id"]: entity for entity in current["entities"]}
    if (data["mod"].get("id") != "windbell" or data["mod"].get("version") != "0.3"
            or not {"home", "bakery", "mary", "player"} <= entities.keys()):
        return None

    threads = data["memory"]["developments"]["threads"]
    progress = next((thread for thread in threads if thread["target"] == "bakery"
                     and thread["visibility"] == "public"), None)
    mode = current["turn"]["mode"]
    if mode == "rp":
        if current["turn"]["scene_site"] != "home" or (character and current["location"] != "home"):
            return None
        text = current["input"]["text"]
        player = re.escape(entities["player"]["name"])
        holds_sign = re.search(rf"(?:^|[。；！\n])\s*{player}(?:伸手|走过去|上前|轻轻|稳稳)*扶(?:住|稳)(?:了)?(?:木)?招牌(?=[。；！，、\s]|$)", text)
        if holds_sign and not progress:
            if character:
                name = data["actor"]["name"]
                return action_of("observe", "home", "清出窗台供修招牌",
                                 f"{name}赶紧把明信片拢进怀里，让出窗台：「压住左边就行，有个孔眼在你手底下。」")
            return action_of("thread", "bakery", SIGN_REPAIRED,
                             "玛丽趁招牌被扶稳，把新挂绳穿过磨圆的孔眼，打了两个结。她提起来试了试，木牌这回没再歪向一边。")
        question = re.search(r"(?:招牌|挂绳|短梯|木牌).{0,10}(?:怎么|为什么|要不要|吗|么|[？?])", text)
        if character and question:
            name = data["actor"]["name"]
            if progress and progress["detail"] in {SIGN_REPAIRED, SIGN_REHUNG}:
                return action_of("observe", "home", "记得门口那块招牌",
                                 f"{name}抬眼看了看门口：「是之前抱来换挂绳的那块？我后来没去店门口看过，得问玛丽。」")
            if progress:
                return None
            return action_of("observe", "home", "查看招牌断掉的旧挂绳",
                             f"{name}指着木牌边上露出的麻绳：「这头磨断了。要先换根绳子，才能重新挂回去。」")
        return None

    if character:
        return None
    if not progress:
        return action_of("thread", "bakery", SIGN_REPAIRED,
                         "玛丽没在门口多等。她回风铃面包房，把招牌平放在柜台上，自己换好了挂绳。")
    if progress["detail"] == SIGN_REPAIRED:
        return {**action_of("thread", "bakery", SIGN_REHUNG,
                            "玛丽从隔壁借来短梯，把招牌挂回了风铃面包房门口。她下梯后把梯子合拢，翻牌开门。"),
                "refs": [progress["source"]]}
    return None


def cat_reply_lines(prompt):
    if re.search(r"抓起|抱(?:起|进|住|着|它|猫|布偶)|拎起|捞起|举起|托起|当球", prompt):
        return ("把尾巴尖卷了起来，拿前爪抵住伸来的手，扭了扭身子想落回地面。",
                "被托起时缩了缩爪子，随即探着鼻子往手肘外够，像在找一处能站稳的地方。",
                "在手臂间转了个方向，用两只前爪撑出一点空隙，朝地面低低叫了一声。")
    if re.search(r"摸摸|轻摸|抚摸|顺毛|挠|贴贴|亲亲|蹭蹭|撸|rua", prompt, re.IGNORECASE):
        return ("低下头，把额头贴着手背蹭了过去，呼噜声紧跟着响起来。",
                "眯了一只眼，任手从耳根顺到肩背，再挪了半步，把另一边也递过来。",
                "朝靠近的手嗅了两下，侧过头把耳根让出来，尾巴在地上轻敲了一记。")
    return ("竖起耳朵，鼻尖动了两下，往旁边挪出一点位置。",
            "回头看了一眼，轻轻甩了甩尾巴。",
            "抬起一只前爪停了片刻，循着动静转过脑袋。")


def mock_story(messages):
    if len(messages) == 1:
        text = '{"ok":true}'
    else:
        task = messages[0]["content"].split("【任务与输出契约 · ", 1)[1].split("】", 1)[0]
        data = json.loads(messages[1]["content"])
        current = data["current"]
        if task == "character_draft":
            return mock_completion(messages, encode(mock_character_draft(current)))
        if task == "world_ooc":
            return mock_completion(messages, encode(mock_ooc(current, data["memory"]["events"])))
        here = current.get("location")
        entities = current["entities"]
        place = next((e for e in entities if e["id"] == here), None)
        speaker = data["actor"].get("name", "角色")
        mode = current.get("turn", {}).get("mode")
        sign = windbell_sign(data, character=task == "open_character")
        if task == "open_character":
            cat = data["actor"].get("species") == "家猫"
            dog = data["actor"].get("species") in {"狗", "犬", "家犬", "小狗", "狗狗"}
            channels = data["actor"].get("life_form", {}).get("communication", [])
            speaks = any(re.search("语言|说话|说|口语|人语|对白|语音|对话", channel) for channel in channels)
            speaks = speaks or not (channels or cat or dog)
            if mode == "rp" and current.get("input"):
                prompt = current["input"]["text"]
                lines = cat_reply_lines(prompt) if cat else (
                    "朝来声的方向点了点头，顺手把身边的位置空了出来。",
                    "把手边的事情收了个尾，转过身看了过来。",
                    "放轻脚步挪近了一点，抬眼打了个招呼。")
                if dog:
                    lines = ("朝来声的方向竖起耳朵，慢慢摇了摇尾巴。", "凑近嗅了一小会儿，抬眼望过来。",
                             "把前爪往前一伸，轻轻摇起了尾巴。")
                options = [speaker + line for line in lines]
                earlier = data["memory"]["events"]
                previous = current["turn"].get("last_reply")
                if previous is None:
                    previous = next((event["text"] for event in reversed(earlier) if event["text"] in options), None)
                slot = (options.index(previous) + 1) % len(options) if previous in options else 0
                line = options[slot] if cat or dog or speaks else f"{speaker}稍作停顿，让对方察觉到了回应。"
                if current["turn"].get("waking_actor") == data["actor"].get("id") and current["turn"].get("waking_actor"):
                    line = f"{speaker}迷迷糊糊睁开眼，循着声音望了过来。"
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
                        address = data["actor"].get("player_address")
                        greeting = f"你好，{address}" if address else "你好"
                        line = f"{speaker}抬起眼，说：「{greeting}。过来坐一会儿？」"
                action = sign or action_of("observe" if place else "idle", here if place else None,
                                           "回应眼前的动静", line)
            elif mode == "scene" and place and not cat:
                nearby = next((site for neighbor in current["neighbors"]
                               for site in entities if site["id"] == neighbor), None)
                if nearby:
                    action = action_of("move", nearby["id"], "交谈暂告一段落",
                                       f"{speaker}又待了片刻，收起手边的东西，转身往{nearby['name']}走去。")
                else:
                    line = f"{speaker}收起手边的东西，接着忙自己的事。"
                    action = action_of("activity", here, "结束短暂等候", line)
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
            parts = current.get("turn", {}).get("message_parts", [])
            for cut, part in enumerate(parts[1:], 1):
                if re.match(r"\s*(?:换个话题|另说一件事|另一件事|另外一件事)", part):
                    return mock_completion(messages, encode({"decision": "allow", "reason": "两件独立的事",
                                                            "initiative": None, "split_after": cut}))
            npc = next((e for e in entities if e["kind"] == "npc"), None)
            initiative = None
            if mode != "rp":
                bakery = next((item for item in entities if item["id"] == "bakery"), None)
                if (data["mod"].get("id"), data["mod"].get("version")) == ("windbell", "0.3"):
                    initiative = sign
                elif npc and bakery and npc["id"] == "mary":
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
            decision = "allow" if mode == "rp" or current.get("character_proposal") else "none"
            reason = "现场情境允许继续。"
            if mode == "rp":
                initiative, problem = mock_item_action(current)
                if problem:
                    decision, reason = "reject", problem
                elif initiative is None:
                    initiative = sign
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
        self.catalog = Catalog(self.root, self.data, lambda: {mode: self.demo_source(mode) for mode in DEMO_SOURCES})
        self.diagnostics = ServerLog(self.data)
        self.models = Models(self.data, self.root / "profiles.json", mock_story, vault=vault, adapter=adapter,
                             diagnostics=self.diagnostics)
        self.illustrations = Illustrations(self.data, self.models)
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
        return self.catalog.demos()

    def personas(self):
        return self.catalog.personas()

    def save_persona(self, name, identity, species):
        return self.catalog.save_persona({"name": name, "identity": identity, "species": species})

    def demo_source(self, mode):
        if mode == GREENHOUSE:
            folder = self.root / "mods/greenhouse_no_0/playtest"
            cards = [load_template(path) for path in sorted((folder / "characters").glob("*.yaml"))]
            return load_template(folder / "mod.yaml"), cards, load_template(folder / "player.yaml")
        mod = load_template(self.root / "templates/demo_mods" / (mode + ".yaml"))
        card = load_template(self.root / "templates/character_template.yaml")
        player = load_template(self.root / "templates/player_template.yaml")
        card_data, player_data = DEMO_CARDS[mode]
        card.update(card_data)
        player.update(player_data)
        return mod, [card], player

    def create(self, world, mode, persona_id=None, adaptation=None):
        mode = "windbell" if mode == "trial" else mode
        if type(mode) is not str:
            raise ValueError("未知开档来源")
        authored = mode not in DEMO_SOURCES and mode != "draft"
        if mode == "draft":
            mod, card, player = [self.draft_data(kind, self.draft_text(kind)) for kind in DRAFTS]
            cards = [card]
            if persona_id is not None:
                player = self.catalog.player_card_template(persona_id, player)
            start = None
        else:
            mod, cards, player = self.catalog.resolve(mode, player_override=persona_id)
            if not authored:
                mod["manifest"]["name"] += " · 本地试玩"
            start = mod["opening"].get("start_time") if authored else None
            start = start or utc().isoformat(timespec="seconds")
        calendar = mod.get("calendar", {})
        if calendar.get("time_mode") == "realistic" and "timezone" not in calendar:
            calendar["timezone"] = self.display_timezone
        if adaptation is not None:
            if type(adaptation) is not str or len(adaptation) > 240:
                raise ValueError("入场身份最多 240 字")
            player["identity"] = adaptation.strip() or player["identity"]
        locked = definition(mod, cards, player, start=start, allow_empty_cast=authored)
        lineage = uuid4().hex
        pending = replay_records(locked, [], lineage)
        pending.append("creation-anchor", 0, {"op": "wall_anchor",
                       "at": max(utc(), aware_time(locked["start"])).isoformat()})
        default_profile = self.models.default_profile()
        if default_profile != "mock":
            pending.append("creation-routes", pending.state["version"], {"op": "routes",
                           "routes": dict.fromkeys(("character", "world", "summary"), default_profile)})
        opening = locked["mod"]["opening"]
        if (mode == GREENHOUSE or authored) and opening.get("location_id") and 0 < len(opening["text"].strip()) <= 500:
            pending.append("prologue", pending.state["version"], {"op": "propose", "actor": "world",
                           "proposal": {"kind": "local_event", "target": opening["location_id"], "visibility": "public",
                                        "text": opening["text"], "detail": "模组开场", "refs": []}})
        self.store.create(OWNER, world, locked, pending.events, lineage=lineage)
        return self.status(world)

    def scene_status(self, replay):
        state = replay.state
        entities = state["entities"]
        site = state["position"].get("player")
        voices_on = state["narration"].get("status_bar", True)
        cast = []
        for id_, card in replay.locked["actors"].items():
            place = entities.get(state["position"].get(id_), {})
            activity = next((value["detail"][:40] for _, value in reversed(list(state["activities"].items()))
                             if value["actor"] == id_ and value["visibility"] == "public"), None)
            routine = replay.routine_of(id_)
            cast.append({"id": id_, "name": card["name"],
                         "location": place.get("name"), "here": state["position"].get(id_) == site,
                         "routine": ROUTINE_LABELS.get(routine["phase"]) if routine else None,
                         "activity": activity,
                         "inner_voice": state["inner_voices"].get(id_) if voices_on else None,
                         "agenda": state.get("agendas", {}).get(id_) if voices_on else None})
        scene = entities.get(site, {})
        return {"weather": state.get("weather"), "site": scene.get("name"), "cast": cast}

    def status(self, world):
        replay = self.store.load(OWNER, world)
        manifest = replay.locked["mod"]["manifest"]
        actors = {id_: card["name"] for id_, card in replay.locked["actors"].items()}
        inspiration = None
        if replay.state["narration"].get("auto_inspire", False):
            latest = next((record for record in reversed(replay.events)
                           if record["event"]["op"] == "narrator"
                           and record["event"]["question"] == AUTO_INSPIRE_QUESTION), None)
            if latest:
                inspiration = {"text": latest["event"]["reply"], "clock": latest["clock"]}
        events, older = self.public_records(replay)
        featured = [event for event in events if event["kind"] in {"activity", "relationship", "interest", "thread", "local_event", "inform"}][-12:]
        pending = self.queue.visible(OWNER, world)
        for item in pending:
            if item["error"]:
                item["hint"] = recovery_hint(item["error"])
        return {"world": world, "name": manifest["name"], "clock": replay.state["clock"],
                "wall_anchor": replay.state["wall_anchor"], "lifecycle": replay.state["lifecycle"], "version": replay.state["version"], "characters": list(actors.values()),
                "character_ids": list(actors),
                "authored_module": manifest["mod_id"].startswith("module-"),
                "opening_recorded": "prologue" in replay.commands, "opening": replay.locked["mod"]["opening"]["text"], "featured": featured,
                "narration": replay.state["narration"],
                "scene_status": self.scene_status(replay),
                "inspiration": inspiration,
                "history": events, "notes": player_notes(replay), "older": older, "pending": pending,
                "npc_suggestions": [{"id": id_, "name": review["name"], "description": review["description"]}
                                    for id_, review in replay.state["npc_suggestions"].items() if not review["dismissed"]],
                "call_marks": self.story_call_marks(world, replay, events),
                "background": self.models.background(world, replay.lineage, default=self.initial_profile(replay)),
                "routes": {role: self.models.choose(replay, role) for role in ("character", "world", "summary")}}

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
        rows = []
        for event in history:
            row = {**{k: event[k] for k in ("id", "clock", "text", "kind")},
                   "speaker_id": event["actor"],
                   "speaker": actors.get(event["actor"], "世界")}
            command = replay.records[event["id"]]["command"]
            if command.startswith("turn-"):
                turn = replay.commands.get(command.rsplit("-", 1)[0] + "-time")
                timing = turn["event"].get("rp_timing") if turn else None
                if timing:
                    timestamp = timing["sent_at" if event["kind"] == "rp" else "reply_at"]
                    if timestamp:
                        row["message_at"] = timestamp
            rows.append(row)
        return rows

    def story_call_marks(self, world, replay, rows):
        requested = {}
        for row in rows:
            command = replay.records[row["id"]]["command"]
            key, _, role = command.rpartition("-")
            if not key.startswith("turn-"):
                continue
            roles = (*CHARACTER_ROLES, "world") if role == "rp" else (role,)
            if all(part in (*CHARACTER_ROLES, "world") for part in roles):
                requested[row["id"]] = [f"{world}:{key.removeprefix('turn-')}:{part}" for part in roles]
        details = self.models.calls_for({job for jobs in requested.values() for job in jobs})
        marks = {}
        for row in rows:
            calls = [details[job] for job in requested.get(row["id"], ()) if job in details]
            if row["kind"] == "rp":
                calls = [call for call in calls if call["profile"] != "mock"]
            if calls:
                marks[row["id"]] = calls
        return marks

    def trace(self, world):
        replay = self.store.load(OWNER, world)
        pending = {item["call_job"]: item for item in self.queue.visible(OWNER, world)}
        failures = self.queue.failures(OWNER, world)
        batches = {}
        for call in self.models.trace(world):
            _, job, role = call.pop("job").split(":", 2)
            key = "turn-" + job
            rp = replay.commands.get(key + "-rp")
            queued = pending.get(job)
            if job not in batches:
                batches[job] = {
                    "kind": "rp" if rp or queued or job in failures else (
                        "auto" if job.startswith(("auto-", "scene-")) else "ooc" if job.startswith("ooc-") else "manual"),
                    "job": job, "event_id": rp["id"] if rp and rp["id"] not in replay.deleted_notes else None,
                    "text": rp["event"]["text"] if rp and rp["id"] not in replay.deleted_notes else queued["text"] if queued else None,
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
        for job, item in pending.items():
            batches.setdefault(job, {"kind": "rp", "job": job, "event_id": None, "text": item["text"],
                                     "committed": False, "waiting": not item["error"], "calls": []})
        for job, failure in failures.items():
            rp = replay.commands.get("turn-" + job + "-rp")
            turn = batches.setdefault(job, {"kind": "rp", "job": job, "event_id": rp["id"] if rp else None,
                                            "text": None, "committed": bool(rp), "calls": []})
            turn.update(failure)
            turn["hint"] = recovery_hint(failure["error"])

        def sort_key(turn):
            stamp = max([call["stamp"] for call in turn["calls"]] + [turn.get("stamp") or ""])
            return turn.get("waiting", False), stamp

        return {"turns": sorted(batches.values(), key=sort_key, reverse=True)}

    def server_log(self):
        rows = self.diagnostics.recent()
        for call in self.models.trace():
            stamp = call.pop("stamp")
            full_job = call.pop("job")
            world, job, role = full_job.split(":", 2) if full_job.count(":") == 2 else (None, full_job, "check")
            fields = {**(json.loads(call.pop("diagnostic") or "{}")), **call, "world": world, "job": job}
            rows.append({"stamp": stamp, "category": "model", "action": role,
                         "result": call["outcome"] or "running", "fields": fields})
        return {"format": "garden/server-log-v1", "exported_at": utc().isoformat(),
                "entries": sorted(rows, key=lambda row: row["stamp"], reverse=True)[:120]}

    def history(self, world, before):
        replay = self.store.load(OWNER, world)
        records, older = self.public_records(replay, before)
        return {"history": records, "older": older, "call_marks": self.story_call_marks(world, replay, records)}

    def screenplay(self, world, omniscient=False):
        replay = self.store.load(OWNER, world)
        return render_screenplay(replay, world, omniscient=omniscient, exported_at=utc().isoformat())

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
        known = {"player", *replay.locked["actors"], *replay.state["resident_cards"]}
        known.update(mod["opening"].get("inventory", {}))
        known.update(replay.state["inventory"])
        visited = {start, replay.state["position"]["player"]}
        opening_known = mod["opening"].get("known_locations", [])
        if "known_locations" not in mod["opening"] and mod["manifest"]["mod_id"] == "greenhouse_trial":
            # Existing trial saves already place the suitcase by this station.
            opening_known = ["platform"]
        for location in (start, mod["opening"].get("location_id"), *opening_known):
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
                target_entity = replay.state["entities"].get(event.get("target") or "")
                if target_entity and target_entity["kind"] == "location":
                    known.add(event["target"])
                    visited.add(event["target"])
                continue
            excerpts.append(event["text"])
            if event["kind"] in {"move", *ITEM_ACTIONS}:
                known.add(event["target"])
            elif event["kind"] in {"discover", "new_location"}:
                known.add("entity_" + checksum(stable_name(event["detail"]))[:20])
        if pattern:
            for excerpt in excerpts:
                for match in pattern.finditer(stable_name(excerpt)):
                    matches = names[match[0]]
                    if len(matches) == 1:
                        known.update(matches)
        known.update(id_ for id_, stock in replay.state["item_stock"].items()
                     if stock.get("visible_on_arrival", False) and stock["location_id"] in visited)
        known.update(target for place in visited for target in locations.get(place, {}).get("visible_exits", [])
                     if target in public)
        entities = {id_: entity for id_, entity in public.items() if id_ in known}
        for id_, card in {**replay.locked["actors"], "player": replay.locked["player"]}.items():
            aliases = [label for field in ("nickname", "player_calls_character")
                       if isinstance(label := card.get(field), str) and stable_name(label)]
            if aliases and id_ in entities:
                entity = entities[id_]
                entities[id_] = {**entity, "aliases": list(dict.fromkeys([*entity["aliases"], *aliases]))}
        return entities

    def known_places(self, replay, entities):
        mod = replay.locked["mod"]
        all_known = {id_: entity for id_, entity in entities.items() if entity["kind"] == "location"}
        locations = {loc["id"]: loc for loc in mod.get("locations", [])}
        positions = replay.state["position"]
        routes = replay.state["entities"].get(positions.get("player"), {}).get("neighbors", [])
        start = replay.locked["player"].get("initial_location_id") or mod["opening"].get("location_id")
        spine = {positions.get("player"), start, mod["opening"].get("location_id")}
        chain = start
        while chain in locations:
            chain = locations[chain].get("parent_id")
            spine.add(chain)
        spine.discard(None)
        history = role_view(replay, "player", public_only=True, limit=max(1, len(replay.events)))
        if len(history) <= MAP_RECENT_WINDOW:
            known = all_known
        else:
            recent = set()
            labels = {id_: [entity["name"], *entity["aliases"]] for id_, entity in all_known.items()}
            for event in history[-MAP_RECENT_WINDOW:]:
                if event.get("target") in all_known:
                    recent.add(event["target"])
                text = event.get("text") or ""
                for id_, names in labels.items():
                    if id_ not in recent and any(len(name) >= 2 and name in text for name in names):
                        recent.add(id_)
            known = {id_: entity for id_, entity in all_known.items() if id_ in spine or id_ in recent}
        places = []
        for id_, entity in known.items():
            location = locations.get(id_, {})
            types = location.get("exit_types", {})
            links = []
            for target in replay.state["entities"][id_]["neighbors"]:
                if target not in known:
                    continue
                legacy_pocket = (mod["manifest"]["mod_id"] == "greenhouse_trial"
                                 and {id_, target} == {"glasshouse", "platform"})
                links.append({"to": target, "kind": types.get(target, "pocket" if legacy_pocket else "walk")})
            occupants = [{"id": actor, "name": entities[actor]["name"]} for actor, site in positions.items()
                         if site == id_ and actor in entities]
            places.append({"id": id_, "name": entity["name"], "parent": all_known.get(location.get("parent_id"), {}).get("name"),
                           "adjacent": [known[edge["to"]]["name"] for edge in links], "links": links,
                           "current": positions.get("player") == id_, "reachable": id_ in routes,
                           "present": [person["name"] for person in occupants], "occupants": occupants})
        return places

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
        illustrated = entity["kind"] in ("object", "location") and self.illustrations.path(world, entry).is_file()
        other_names = {name for other_id, other in entities.items() if other_id != entry
                       for name in self.entity_names(other)}
        terms = {name for name in self.entity_names(entity) - other_names if len(name) >= 2}
        sources = self.related_public_records(replay, entity, terms, limit=12)
        if entity["kind"] == "object":
            description, source_id = self.describe_item(replay, entities, entity)
            stock = replay.state["item_stock"].get(entry)
            available = stock["quantity"] if stock and stock["location_id"] == replay.state["position"]["player"] else 0
            if source_id:
                snapshot = role_view(replay, "player", public_only=True, limit=max(1, len(replay.events)))
                evidence = next(record for record in snapshot if record["id"] == source_id)
                sources = self.display_records(replay, [evidence]) + [record for record in sources if record["id"] != source_id]
            return {"entity": entity, "identity": description, "sources": sources, "description_source": source_id,
                    "illustrated": illustrated, "item_access": {"held": replay.state["inventory"].get(entry, 0), "nearby": available}}
        return {"entity": entity, "identity": self.public_identity(replay, entities, entity), "sources": sources,
                "illustrated": illustrated}

    def illustration_entry(self, world, entry):
        if not isinstance(entry, str) or not entry:
            raise ValueError("请选择物品或地点")
        if self.directory(world, entry)["entity"]["kind"] not in ("object", "location"):
            raise ValueError("插画可用于已知物品或地点")
        return self.illustrations.path(world, entry)

    def ooc(self, world, text, *, consent=False, reply_to=None, prose=False):
        if type(text) is not str or not text.strip() or len(text) > 500:
            raise ValueError("旁白问题需要 1–500 字")
        if not prose and reply_to is None and AMBIENT_ASK.search(stable_name(text)):
            return self.ambient(world, text, consent=consent)
        replay = self.store.load(OWNER, world)
        if prose:
            return self.prose_inspiration(world, replay, text, consent, reply_to=reply_to)
        if reply_to is not None:
            result = self.reply_inspiration(world, replay, reply_to, text, consent)
        else:
            result = self._ooc_answer(world, replay, text, consent)
        self.record_narrator(world, text, result["reply"])
        return result

    def record_narrator(self, world, question, reply):
        question, reply = question.strip(), reply.strip()
        if not question or not reply:
            return
        try:
            with self.locks[world]:
                replay = self.store.load(OWNER, world)
                self.store.apply(OWNER, world, "narrator-" + uuid4().hex, replay.state["version"],
                                 {"op": "narrator", "question": question[:500], "reply": reply[:600]})
        except ValueError:
            pass

    def ambient(self, world, text, *, consent=False):
        job = "ambient-" + uuid4().hex[:12]
        with self.locks[world]:
            replay = self.store.load(OWNER, world)
            if replay.state["lifecycle"] != "active":
                raise ValueError("请先唤醒存档")
            version = replay.state["version"]
            current = utc()
            key = "turn-" + job
            pending, entries = self.draft_round(replay, key, "ambient", None, None, current)
            site = pending.state["position"].get("player")
            cards = pending.locked["actors"]
            nearby = [a for a in cards if pending.state["position"].get(a) == site]
            candidates = nearby or list(cards)
            available = [a for a in candidates if not is_asleep(pending, a)]
            if not available:
                available = [a for a in cards if not is_asleep(pending, a)]
            previous = next((r["event"]["actor"] for r in reversed(pending.events)
                             if r["event"].get("actor") in available and not r["command"].startswith("routine-")), None)
            actor = available[0] if available else None
            if previous:
                actor = available[(available.index(previous) + 1) % len(available)]
            cycle = sum(1 for r in replay.events if r["command"].startswith("turn-ambient-"))
            turn = {"mode": "ambient", "cycle": cycle, "ambient_request": text.strip(), "scene_site": site,
                    "actor_positions": {id_: pending.state["position"].get(id_) for id_ in cards}}
            route_character = self.models.choose(pending, "character")
            route_world = self.models.choose(pending, "world")
            routes = (route_character, route_world) if actor else (route_world,)
            if any(route != "mock" for route in routes):
                self.require_modes(routes, "rp", consent)
            base = f"{world}:{job}"
            proposal = self.ask_character(pending, actor, None, route_character, base, "character",
                                          turn, consent) if actor else None
            world_turn = {**turn, "primary_actor": actor}
            response = self.models.call(route_world, build_context(
                pending, "open_world", character_proposal=public_proposal(proposal) if proposal else None,
                turn=world_turn, input_bytes=self.models.context_budget(route_world)), base + ":world",
                consent=consent, output=None, accept_complete_json_at_limit=True)
            raw, weather = pop_weather(model_json(response))
            verdict, dropped = clean_verdict(raw)
            if dropped:
                self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                       profile=route_world, validation="extra_fields",
                                       fields="、".join(dropped)[:120])
            if not verdict:
                self.diagnostics.write("turn", "world_validation", "error", world=world, job=job,
                                       profile=route_world, validation=model_format_error(raw))
                raise ValueError(f"世界档位 {route_world} 返回格式有误：{model_format_error(raw)}。本轮未入档。")
            if verdict["decision"] not in {"allow", "none"}:
                raise ValueError(f"世界档位 {route_world} 返回格式有误：氛围回合 decision 应为 allow 或 none。本轮未入档。")
            if not 1 <= len(verdict["reason"].strip()) <= 180:
                raise ValueError(f"世界档位 {route_world} 返回格式有误：reason 需要 1–180 字。本轮未入档。")
            hidden_entities = [name for e in replay.state["entities"].values() if e["visibility"] != "public"
                               for name in [e["name"], *e["aliases"]]]
            if (unseen_in_text(verdict["reason"], forbidden_words(replay.locked, replay.events, "player"))
                    or unseen_in_text(verdict["reason"], hidden_entities)):
                raise ValueError("世界模型的说明含未公开信息，本轮未入档")
            initiative = verdict["initiative"]
            if world_portrays_character(initiative, cards):
                self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                       validation="character_voice")
                initiative = None
            if initiative is not None and initiative.get("kind") not in {"observe", "local_event", "idle"}:
                self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                       validation="ambient_kind")
                initiative = None
            entries.insert(0, (key + "-request",
                               {"op": "narrator", "question": text.strip(), "reply": "（已转为场景描写）"}))
            if proposal:
                entries.append((key + "-character", {"op": "propose", "actor": actor, "proposal": proposal}))
            if initiative is not None:
                entries.append((key + "-world", {"op": "propose", "actor": "world", "proposal": initiative}))
            weather_event = self.weather_entry(pending, key, weather, world=world, job=job)
            if weather_event:
                entries.append(weather_event)
            try:
                records = self.commit_turn(world, job, version, entries, current=current)
            except ValueError:
                self.diagnostics.write("turn", "ambient", "error", world=world, job=job, validation="commit")
                raise
            self.diagnostics.write("turn", "ambient", "committed", world=world, job=job,
                                   version=version + len(records), event_count=len(records))
        return {"reply": "（已转为场景描写，见故事区）", "sources": []}

    def _ooc_answer(self, world, replay, text, consent):
        query = stable_name(text)
        if re.search(r"(?:怎么|如何).{0,8}(?:拿|使用|用|赠送|拾取|指代|引用).{0,8}(?:物品|背包|东西|物件)", query):
            return {"reply": ITEM_GUIDE, "sources": []}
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

        withheld = self.narrator_withheld(replay, entities)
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
        positions = replay.state["position"]
        site = positions.get("player")
        position = entities.get(site)
        opening = replay.locked["mod"]["opening"]["text"]
        current = {
            "question": text.strip(),
            "mode": "inspiration" if OOC_INSPIRATION.search(query) else "question",
            "focus": entity["name"][:80] if entity else None,
            "focus_kind": entity["kind"] if entity else None,
            "location": position["name"][:80] if position else None,
            "present": [item["name"][:80] for id_, item in entities.items()
                        if position and positions.get(id_) == site and item["kind"] in ("character", "npc")][:8],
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
                                        consent=consent, accept_complete_json_at_limit=True)
        except ValueError as error:
            return {**self.narrator_fallback(current, excerpts, evidence, f"已用离线旁白。{error}"),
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

    def narrator_withheld(self, replay, entities):
        known_names = {name for entity in entities.values() for name in self.entity_names(entity)}
        undisclosed = {name for id_, entity in replay.state["entities"].items() if id_ not in entities
                       for name in self.entity_names(entity)} - known_names
        return (*forbidden_words(replay.locked, replay.events, "player"), *undisclosed)

    def prose_inspiration(self, world, replay, text, consent, *, reply_to=None):
        entities = self.known_entities(replay)
        withheld = self.narrator_withheld(replay, entities)
        history = role_view(replay, "player", public_only=True, limit=max(1, len(replay.events)))
        target = None
        if reply_to is not None:
            target = next((row for row in history if row["id"] == reply_to
                           and row["actor"] in replay.locked["actors"]), None)
            if target is None or unseen_in_text(target["text"], withheld):
                raise ValueError("找不到可接话的公开角色回复")
        if unseen_in_text(text, withheld):
            raise ValueError("行动灵感只能使用已公开的场景信息")
        player = replay.locked["player"]["name"]
        site = replay.state["position"]["player"]
        present = [row["name"] for id_, row in entities.items() if site is not None
                   and replay.state["position"].get(id_) == site and row["kind"] in ("npc", "character")][:8]
        rows = self.display_records(replay, history[-6:])
        target_row = self.display_records(replay, [target])[0] if target else None
        speaker = target_row["speaker"] if target_row else next(iter(present), "")
        if speaker and speaker in present:
            quote = re.findall(r'[「“]([^」”]+)[」”]', target_row["text"]) if target_row else []
            cue = quote[-1].strip().rstrip("。！？")[:30] if quote else ""
            speech = f"「你刚才说『{cue}』……」" if cue else "「刚才那件事，你还想接着说吗？」"
            first = f"{player}朝{speaker}那边偏了偏头。{speech}"
        else:
            first = f"{player}停住脚步，抬眼打量四周，把刚要说的话又咽了回去。"
        second = f"{player}放慢呼吸，给那一刻留了片刻空白。"
        if "换一批" in text:
            first = f"{player}垂下目光，停了一会儿才轻声问：「就从刚才那儿说起，好吗？」"
            second = f"{player}把手垂到身侧，回头望了一眼来时的方向。"
        fallback = {"reply": first + "\n\n" + second, "sources": [], "note": "离线续写草稿"}
        profile = self.models.choose(replay, "world")
        if profile == "mock" or not consent:
            return fallback
        style = replay.locked["style"] or {}
        story_style = {"traits": style.get("style_traits"), "avoid": style.get("avoid"),
                       "preferences": replay.state["narration"], "tone": replay.locked["mod"].get("narrative", {}).get("tendencies")}
        recent = [{"speaker": row["speaker"], "text": row["text"][:450]} for row in rows
                  if not unseen_in_text(row["text"], withheld)]
        current = {"玩家角色": player, "所在地点": entities.get(site, {}).get("name"), "在场人物": present,
                   "接话目标": {"speaker": target_row["speaker"], "text": target_row["text"]} if target_row else None,
                   "近期正文": recent, "文风": story_style, "本次要求": text}
        messages = [
            {"role": "system", "content": "为玩家写两种可直接粘贴发送的下一段 RP 正文。各写一小段，空行分隔，共不超过 240 字。"
             "用玩家角色的第三人称视角，按近期正文的节奏和文风写动作、感官或对白。有接话目标时承接其具体措辞或动作。"
             "两段是互相独立的选项，各自从同一个现场开始。只写玩家角色能感知和能做的事，止于玩家动作或台词，"
             "给其他角色和世界留出回应空间。只输出小说正文，省去标题、编号、Markdown 和给玩家的操作建议。\n"
             + BOOK["style_default"] + "\n" + BOOK["style_atmosphere"]},
            {"role": "user", "content": encode(current)},
        ]
        job = "ooc-" + uuid4().hex
        try:
            reply = self.models.call(profile, messages, f"{world}:{job}:world", consent=True,
                                     output=420, structured=False).strip()
        except ValueError as error:
            return {**fallback, "note": f"已用离线续写草稿。{error}", "call_id": job}
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n", reply) if part.strip()]
        if (not 1 <= len(paragraphs) <= 2 or len(reply) > 300 or unseen_in_text(reply, withheld)
                or any(re.match(r"^(?:[-*#]|[一二12][、.．)）]|可以|建议|你可以)", part) for part in paragraphs)):
            return {**fallback, "note": "续写未通过格式或公开范围校验，已用离线续写草稿。", "call_id": job}
        return {"reply": "\n\n".join(paragraphs), "sources": [target_row] if target_row else [], "call_id": job}

    def reply_inspiration(self, world, replay, reply_to, text, consent):
        history = role_view(replay, "player", public_only=True, limit=max(1, len(replay.events)))
        index = next((i for i, row in enumerate(history)
                      if row["id"] == reply_to and row["actor"] in replay.locked["actors"]), None)
        if index is None:
            raise ValueError("找不到可接话的公开角色回复")
        withheld = self.narrator_withheld(replay, self.known_entities(replay))
        rows = self.display_records(replay, history[max(0, index - 2):index + 1])
        target = rows[-1]
        if unseen_in_text(target["text"], withheld) or unseen_in_text(text, withheld):
            raise ValueError("这条角色回复目前不能用于生成灵感")
        quote = next(iter(reversed(re.findall(r'[「“]([^」”]+)[」”]', target["text"]))), target["text"])
        hook = f"接住{target['speaker']}这句「{quote.strip().rstrip('。')[:85]}」。"
        cue = "挑一个没说透的细节追问。" if "换一批" not in text else "从这句里挑一个细节，说说它让你的角色想到了什么。"
        fallback = {"reply": hook + cue, "sources": [target]}
        profile = self.models.choose(replay, "world")
        if profile == "mock" or not consent:
            return fallback
        context = [{"speaker": row["speaker"], "text": row["text"][:500]} for row in rows[:-1]
                   if not unseen_in_text(row["text"], withheld)]
        messages = [
            {"role": "system", "content": "为玩家提供如何接住目标角色发言的两个具体方向。每个方向一行，共不超过 100 字。"
             "聚焦目标发言中的细节，两个方向应各问或回应不同的内容。保留玩家自行写 RP 的空间。"
             "只使用输入中的公开事实，别预测结果、代写台词或虚构新线索。直接输出纯文字建议。"},
            {"role": "user", "content": encode({"目标角色": target["speaker"], "目标发言": target["text"],
                                                     "紧接之前的公开对话": context, "本次要求": text})},
        ]
        job = "ooc-" + uuid4().hex
        try:
            reply = self.models.call(profile, messages, f"{world}:{job}:world", consent=True,
                                     output=320, structured=False).strip()
        except ValueError as error:
            return {**fallback, "note": f"已用离线提示。{error}", "call_id": job}
        if len(reply) > 240 or unseen_in_text(reply, withheld):
            return {**fallback, "note": "世界模型的答复未通过公开范围或篇幅校验，已用离线提示。", "call_id": job}
        return {"reply": reply, "sources": [target], "call_id": job}

    @staticmethod
    def narrator_fallback(current, excerpts, evidence, note):
        answer = mock_ooc(current, excerpts)
        return {"reply": answer["reply"], "sources": [evidence[ref] for ref in answer["refs"]], "note": note}

    def public_identity(self, replay, entities, entity):
        name = entity["name"]
        if entity["kind"] == "location":
            location = next((row for row in replay.locked["mod"].get("locations", []) if row["id"] == entity["id"]), {})
            if isinstance(location.get("description"), str) and location["description"].strip():
                return location["description"]
        if entity["kind"] == "npc":
            card = replay.state["resident_cards"].get(entity["id"])
            if card:
                return card["description"]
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

    def delete_world(self, world):
        """Delete a non-active save, its queue rows and generated illustrations."""
        with self.locks[world]:
            replay = self.store.load(OWNER, world)
            if replay.state["lifecycle"] == "active":
                raise ValueError("请先休眠再删除存档")
            if any(row["running"] for row in self.queue.visible(OWNER, world)):
                raise ValueError("存档还有进行中的回合，请稍后再试")
            name = replay.locked["mod"]["manifest"]["name"]
            self.store.delete(OWNER, world)
            shutil.rmtree(self.illustrations.root / checksum(world), ignore_errors=True)
            self.diagnostics.write("service", "delete_world", "ok", world=world, name=name)
        self.locks.pop(world, None)
        return self.worlds()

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
        if kind in {"rp", "advance", "auto", "scene", "routine", "ambient"}:
            for command, event in pending.routine_entries():
                pending.append(command, pending.state["version"], event)
                entries.append((command, event))
        if kind == "rp":
            # Validate the pending input without making it visible in history before the turn is accepted.
            probe = replay_records(replay.locked, replay.events, replay.lineage)
            probe.append(key + "-rp", probe.state["version"], {"op": "player_rp", "text": text})
        return pending, entries

    def turn(self, world, kind, job, version, *, text=None, minutes=None, consent=False, current=None, sent_at=None, queued=None):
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
            known = self.known_entities(pending) if kind == "rp" else {}
            scene_text, refs = resolve_references(text, known) if kind == "rp" else (text, [])
            origin = pending.state["position"].get("player")
            player_move = None
            if kind == "rp" and origin:
                player_move = player_move_target(pending, scene_text, known)
                if player_move:
                    pending.move_subject("player", player_move)
            actors = list(pending.locked["actors"])
            site = pending.state["position"].get("player")
            nearby = [a for a in actors if pending.state["position"].get(a) == site]
            candidates = nearby if kind == "rp" and site else (nearby or actors)
            mentioned = []
            if kind == "rp":
                requested = {ref["id"] for ref in refs}
                labels = defaultdict(set)
                for candidate in candidates:
                    for label in self.entity_names(known[candidate]):
                        labels[label].add(candidate)
                narrative = stable_name(scene_text)
                for label, matches in labels.items():
                    if len(matches) == 1 and label in narrative:
                        requested.update(matches)
                mentioned = [a for a in candidates if a in requested]
            wake = None
            if mentioned and any(match.group() in {"叫醒", "唤醒", "喊醒", "摇醒", "推醒"}
                                 for match in WAKE_CHARACTER.finditer(scene_text)):
                wake = pending.wake_entry(mentioned[0])
            waking = wake[1]["actor"] if wake else None
            available = [a for a in candidates if a == waking or not is_asleep(pending, a)]
            if not available and kind != "rp":
                available = [a for a in actors if not is_asleep(pending, a)]
            mentioned = [a for a in mentioned if a in available]
            previous = next((r["event"]["actor"] for r in reversed(pending.events)
                             if r["event"].get("actor") in available and not r["command"].startswith("routine-")), None)
            actor = available[0] if available else None
            if previous:
                actor = available[(available.index(previous) + 1) % len(available)]
            if mentioned:
                actor = mentioned[0]
            if kind == "rp" and actor is None:
                self.diagnostics.write("turn", "character", "skipped", world=world, job=job,
                                       validation="characters_asleep" if candidates else "no_character_on_scene")
            if kind == "auto":
                return self.autonomous_step(world, job, version, pending, entries, actor, replay)
            scene_input = ("rp", scene_text) if kind == "rp" else None
            turn = {"mode": kind, "commit_pending": True,
                    "player_action_is_proposal": kind == "rp", "npc_low_frequency": True,
                    "scene_site": site}
            if waking:
                turn["waking_actor"] = waking
            if refs:
                turn["entity_refs"] = refs
            if player_move:
                turn["player_move"] = {"from": origin, "to": player_move}
            route_character = self.models.choose(pending, "character")
            route_world = self.models.choose(pending, "world")
            base = f"{world}:{job}"
            routes = (route_character, route_world) if actor else (route_world,)
            if any(route != "mock" for route in routes):
                self.require_modes(routes, kind, consent)
            cards = pending.locked["actors"]
            others = [id_ for id_ in available if id_ != actor] if kind == "rp" and turn["scene_site"] else []
            support = next((id_ for id_ in mentioned if id_ in others), None)
            character_turn = {**turn, "brief_reply": support is not None,
                              "possible_responders": [{"id": id_, "name": cards[id_]["name"]} for id_ in others]}
            proposal = self.ask_character(pending, actor, scene_input, route_character, base, "character",
                                          character_turn, consent) if actor else None
            if queued:
                self.queue.require_claim(OWNER, world, *queued[:2])
            invited = proposal.pop("invite", None) if proposal else None
            if support is None and invited in others:
                support = invited
            support_proposal = None
            if support:
                follow_up = {**turn, "secondary_response": True, "brief_reply": True}
                preview = replay_records(pending.locked, pending.events, pending.lineage)
                try:
                    preview.append(key + "-preview", preview.state["version"], proposal_event(actor, proposal))
                except ValueError as error:
                    self.diagnostics.write("turn", "character_validation", "error", world=world, job=job,
                                           profile=route_character, validation="character_preview")
                    raise ValueError(f"角色档位 {route_character} 提议校验失败：{error}。本轮未入档，尚未调用世界模型。") from error
                if proposal["visibility"] == "public":
                    follow_up["scene_preview"] = {"speaker": cards[actor]["name"], "text": proposal["text"]}
                try:
                    support_proposal = self.ask_character(pending, support, scene_input, route_character, base, "support",
                                                          follow_up, consent)
                    if support_proposal:
                        preview.append(key + "-preview-support", preview.state["version"],
                                       proposal_event(support, support_proposal))
                except ValueError:
                    self.diagnostics.write("turn", "support", "skipped", world=world, job=job, validation="proposal")
                    support_proposal = None
            world_turn = {**turn, "primary_actor": actor, "actor_positions": {
                id_: pending.state["position"].get(id_) for id_ in cards}}
            if queued:
                self.queue.require_claim(OWNER, world, *queued[:2])
                if len(queued[2]) > 1:
                    world_turn["message_parts"] = [part[1] for part in queued[2]]
            if support_proposal:
                world_turn["supporting_proposal"] = {"actor": support, **public_proposal(support_proposal)}
            hidden_entities = [name for e in replay.state["entities"].values() if e["visibility"] != "public"
                               for name in [e["name"], *e["aliases"]]]

            def call_world(turn_data, suffix):
                response = self.models.call(route_world, build_context(
                    pending, "open_world", character_proposal=public_proposal(proposal) if proposal else None,
                    scene_input=scene_input, turn=turn_data,
                    input_bytes=self.models.context_budget(route_world)), base + suffix,
                    consent=consent, automated=kind == "auto", output=None, accept_complete_json_at_limit=True)
                raw, weather = pop_weather(model_json(response))
                verdict, dropped = clean_verdict(raw)
                if dropped:
                    self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                           profile=route_world, validation="extra_fields",
                                           fields="、".join(dropped)[:120])
                if not verdict:
                    self.diagnostics.write("turn", "world_validation", "error", world=world, job=job,
                                           profile=route_world, validation=model_format_error(raw))
                    raise ValueError(f"世界档位 {route_world} 返回格式有误：{model_format_error(raw)}。本轮未入档。")
                if verdict["decision"] not in {"allow", "reject"}:
                    raise ValueError(f"世界档位 {route_world} 返回格式有误：decision 应为 allow 或 reject。本轮未入档。")
                if not 1 <= len(verdict["reason"].strip()) <= 180:
                    raise ValueError(f"世界档位 {route_world} 返回格式有误：reason 需要 1–180 字。本轮未入档。")
                if (unseen_in_text(verdict["reason"], forbidden_words(replay.locked, replay.events, "player"))
                        or unseen_in_text(verdict["reason"], hidden_entities)):
                    raise ValueError("世界模型的说明含未公开信息，本轮未入档")
                return verdict, weather

            verdict, weather = call_world(world_turn, ":world")
            if queued:
                self.queue.require_claim(OWNER, world, *queued[:2])
                if verdict is not None and "split_after" in verdict:
                    cut = verdict.pop("split_after")
                    if (len(queued[2]) > 1 and type(cut) is int and verdict["decision"] == "allow"
                            and 0 < cut < len(queued[2])):
                        self.queue.split(OWNER, world, *queued, cut, max(current, utc()).timestamp())
                        raise SupersededRP()
            if verdict["decision"] == "reject" and kind == "rp":
                self.diagnostics.write("turn", kind, "rejected", world=world, job=job, version=version)
                return {"rejected": True, "reason": verdict["reason"], **self.status(world)}
            initiative = verdict["initiative"]
            if world_portrays_character(initiative, cards):
                self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                       validation="character_voice")
                initiative = None
                if kind == "rp" and proposal is None:
                    repair_turn = {**world_turn, "repair_note": (
                        "上一稿代写了角色的动作或台词，被程序退回，没有入档。"
                        "请只写环境、物品、氛围或世界自身的变化，不要替任何角色行动或说话。")}
                    verdict, weather = call_world(repair_turn, ":world-repair")
                    initiative = verdict["initiative"] if verdict["decision"] == "allow" else None
                    if world_portrays_character(initiative, cards):
                        self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                               validation="character_voice")
                        initiative = None
            verdict_move = verdict.pop("player_move_to", None)
            if verdict_move is not None:
                destination = pending.state["entities"].get(verdict_move) if type(verdict_move) is str else None
                origin_entity = replay.state["entities"].get(origin, {})
                if (kind == "rp" and verdict["decision"] == "allow" and player_move is None
                        and destination and destination.get("kind") == "location"
                        and destination.get("visibility") == "public"
                        and verdict_move in origin_entity.get("neighbors", [])):
                    player_move = verdict_move
                else:
                    self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                           validation="player_move")
            if (kind == "rp" and proposal and initiative is not None and initiative.keys() == PROPOSAL
                    and initiative.get("kind") in ("observe", "idle")
                    and initiative["visibility"] == proposal["visibility"] == "public"
                    and type(initiative["text"]) is str and type(proposal["text"]) is str
                    and stable_name(initiative["text"]) == stable_name(proposal["text"])):
                initiative = None
            new_place = None
            if initiative is not None and initiative.get("kind") == "new_location":
                place_key = stable_name(initiative.get("detail") or "")
                candidate = "entity_" + checksum(place_key)[:20] if place_key else None
                anchor = initiative.get("target")
                anchor_entity = pending.state["entities"].get(anchor) if type(anchor) is str else None
                collision = place_key and any(place_key in map(stable_name, [e["name"], *e["aliases"]])
                                              for e in pending.state["entities"].values())
                if (not place_key or collision or candidate in pending.state["entities"]
                        or initiative["visibility"] != "public" or not anchor_entity
                        or anchor_entity["kind"] != "location" or anchor_entity["visibility"] != "public"):
                    self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                           validation="new_location")
                    initiative = None
                elif (kind == "rp" and verdict["decision"] == "allow" and player_move is None
                      and anchor == origin and place_key in stable_name(scene_text)
                      and MOVE_CUE.search(scene_text)):
                    new_place = candidate
                    player_move = new_place
            item_action = initiative is not None and initiative.get("kind") in ("take", "use", "give")
            if item_action and (kind != "rp" or verdict["decision"] != "allow"):
                raise ValueError("物品变更必须来自已许可的玩家 RP")
            if item_action:
                items = {ref["id"] for ref in refs if ref["kind"] == "object"}
                people = {ref["id"] for ref in refs if ref["kind"] in ("character", "npc")}
                if items and initiative.get("target") not in items:
                    raise ValueError("世界选择的物品与 @ 指代不符，请确认后重试。")
                if initiative["kind"] == "give" and people and initiative.get("recipient") not in people:
                    raise ValueError("世界选择的收件人与 @ 指代不符，请确认后重试。")
            if new_place:
                # The destination is registered by this verdict; commit it before the player's move.
                entries.append((key + "-world", {"op": "propose", "actor": "world", "proposal": initiative}))
            if kind == "rp":
                anchor_event = next(event for command, event in entries if command == key + "-time")
                anchor_event["rp_timing"] = {
                    "sent_at": sent_at.isoformat() if sent_at else None,
                    "reply_at": max(utc(), aware_time(anchor_event["at"]), sent_at or current).isoformat(),
                }
                rp = {"op": "player_rp", "text": text}
                if player_move:
                    rp["move_to"] = player_move
                entries.append((key + "-rp", rp))
            if item_action:
                entries.append((key + "-world", {"op": "propose", "actor": "world", "proposal": initiative}))
            if wake and verdict["decision"] == "allow":
                entries.append(wake)
            if verdict["decision"] == "allow" and proposal:
                entries.append((key + "-character", {"op": "propose", "actor": actor, "proposal": proposal}))
                if support_proposal:
                    entries.append((key + "-support", {"op": "propose", "actor": support, "proposal": support_proposal}))
            if initiative is not None and not item_action and not new_place:
                entries.append((key + "-world", {"op": "propose", "actor": "world", "proposal": initiative}))
            if verdict["decision"] == "allow":
                weather_event = self.weather_entry(pending, key, weather, world=world, job=job)
                if weather_event:
                    entries.append(weather_event)
            try:
                records = self.commit_turn(world, job, version, entries, queued=queued, current=current)
            except ValueError:
                self.diagnostics.write("turn", kind, "error", world=world, job=job, validation="commit")
                raise
            self.diagnostics.write("turn", kind, "committed", world=world, job=job,
                                   version=version + len(records), event_count=len(records))
            if kind == "rp":
                self.auto_inspire(world, consent)
                self.maybe_digest(world, consent)
            return self.status(world)

    def maybe_digest(self, world, consent):
        try:
            replay = self.store.load(OWNER, world)
            boundary = next((i for i in range(len(replay.events) - 1, -1, -1)
                             if replay.events[i]["event"]["op"] == "digest"), -1)
            fresh = [record for record in replay.events[boundary + 1:]
                     if event_visible(record, "player", public_only=True) and not replay.is_note(record)]
            if len(fresh) < DIGEST_INTERVAL:
                return
            profile = self.models.choose(replay, "summary")
            if profile == "mock":
                return
            window = [event_view(record) for record in fresh[-24:]]
            response = self.models.call(profile, build_messages(
                "summary", memory={"events": window}), f"{world}:digest-{uuid4().hex[:12]}:summary",
                consent=consent, accept_complete_json_at_limit=True)
            answer = clean_object(response, {"summary": str, "refs": list})
            valid = {record["id"] for record in fresh}
            text = answer["summary"].strip() if answer else ""
            if (not answer or not 1 <= len(text) <= 130 or not 1 <= len(answer["refs"]) <= 12
                    or any(type(ref) is not str or ref not in valid for ref in answer["refs"])):
                raise ValueError("摘要返回格式无效")
            latest = self.store.load(OWNER, world)
            self.store.apply(OWNER, world, "digest-" + uuid4().hex, latest.state["version"],
                             {"op": "digest", "text": text, "refs": list(dict.fromkeys(answer["refs"]))})
            self.diagnostics.write("turn", "digest", "committed", world=world, profile=profile)
        except (ValueError, OSError) as error:
            self.diagnostics.write("turn", "digest", "skipped", world=world,
                                   exception=type(error).__name__)

    def auto_inspire(self, world, consent):
        try:
            replay = self.store.load(OWNER, world)
            if not replay.state["narration"].get("auto_inspire", False):
                return
            reply_to = next((row["id"] for row in reversed(replay.events)
                             if row["event"].get("actor") in replay.locked["actors"]
                             and event_visible(row, "player", public_only=True)), None)
            result = self.prose_inspiration(world, replay, AUTO_INSPIRE_QUESTION, consent, reply_to=reply_to)
            self.record_narrator(world, AUTO_INSPIRE_QUESTION, result["reply"])
        except (ValueError, OSError) as error:
            self.diagnostics.write("turn", "auto_inspire", "skipped", world=world,
                                   exception=type(error).__name__)

    def weather_entry(self, pending, key, weather, *, world="", job=""):
        if weather is None:
            return None
        skipped = not 1 <= len(weather) <= 30 or weather == pending.state.get("weather")
        if not skipped:
            hidden = [name for e in pending.state["entities"].values() if e["visibility"] != "public"
                      for name in [e["name"], *e["aliases"]]]
            skipped = (unseen_in_text(weather, forbidden_words(pending.locked, pending.events, "player"))
                       or unseen_in_text(weather, hidden))
        if skipped:
            self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job, validation="weather")
            return None
        return (key + "-weather", {"op": "weather", "text": weather})

    def commit_turn(self, world, job, version, entries, *, queued=None, current=None):
        expanded = []
        for command, event in entries:
            voice = None
            agenda = None
            if event["op"] == "propose" and event["actor"] != "world":
                voice = event["proposal"].get("inner_voice")
                agenda = event["proposal"].get("agenda")
                event = proposal_event(event["actor"], event["proposal"])
            expanded.append((command, event))
            if type(voice) is str and voice.strip():
                expanded.append((command + "-voice", {"op": "inner_voice", "actor": event["actor"],
                                                      "text": voice.strip()[:60]}))
            if type(agenda) is str:
                expanded.append((command + "-agenda", {"op": "agenda", "actor": event["actor"],
                                                       "text": agenda.strip()[:120]}))

        def apply(events):
            if not queued:
                return self.store.apply_batch(OWNER, world, version, events)
            batch, revision, _ = queued
            with self.store.connect(write=True) as db:
                self.queue.require_claim(OWNER, world, batch, revision, db)
                records = self.store.append_batch(db, OWNER, world, version, events)
                self.queue.finish(OWNER, world, batch, db=db, next_at=max(current, utc()).timestamp() + MIN_TURN_GAP_SECONDS)
                return records

        command, last = expanded[-1]
        kind = last["proposal"].get("kind") if last["op"] == "propose" and last["actor"] == "world" else None
        if kind == "introduce_npc":
            expanded = [*expanded[:-1], (command, {**last, "proposal": {**last["proposal"], "kind": "suggest_npc"}})]
        try:
            return apply(expanded)
        except ProposalError as error:
            if kind in ("suggest_npc", "introduce_npc") and error.command == command:
                try:
                    records = apply(expanded[:-1])
                except ProposalError as earlier:
                    error = earlier
                else:
                    self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                           validation="npc_suggestion")
                    return records
            role = error.command.rsplit("-", 1)[-1]
            label = {"character": "角色", "support": "同场角色", "world": "世界"}.get(role, "场景")
            raise ValueError(f"{label}提议校验失败：{error}。本轮未入档。") from error

    def decide_npc(self, world, candidate, approved):
        if type(candidate) is not str or not JOB_ID.fullmatch(candidate) or type(approved) is not bool:
            raise ValueError("请选择一条建卡建议和确认结果")
        with self.locks[world]:
            replay = self.store.load(OWNER, world)
            self.store.apply(OWNER, world, "npc-decision-" + candidate, replay.state["version"],
                             {"op": "npc_decision", "candidate": candidate, "approved": approved})
            return self.status(world)

    def move_player(self, world, version, target, *, current=None):
        with self.locks[world]:
            replay = self.store.load(OWNER, world)
            if type(version) is not int or replay.state["version"] != version:
                raise ValueError("存档已变化，请刷新地点图再试")
            if type(target) is not str or target not in self.known_entities(replay):
                raise ValueError("从当前位置无法直接前往该地点")
            if any(not item["error"] for item in self.queue.visible(OWNER, world)):
                raise ValueError("请先等当前 RP 完成，或撤回待处理文字")
            key = "travel-" + uuid4().hex
            _, entries = self.draft_round(replay, key, "travel", None, None, current or utc())
            name = replay.locked["player"]["name"]
            place = replay.state["entities"][target]["name"]
            entries.append((key, {"op": "player_rp", "text": f"{name}到了{place}。", "move_to": target}))
            self.store.apply_batch(OWNER, world, version, entries)
        return self.status(world)

    def ask_character(self, pending, actor, scene_input, profile, base, role, turn, consent):
        if turn["mode"] == "rp" and profile == "mock":
            previous = next((record["event"]["proposal"]["text"] for record in reversed(pending.events)
                             if record["event"]["op"] == "propose" and record["event"]["actor"] == actor
                             and record["event"]["proposal"]["visibility"] == "public"
                             and record["command"].rsplit("-", 1)[-1] in CHARACTER_ROLES
                             and record["command"].rsplit("-", 1)[0] + "-rp" in pending.commands), None)
            if previous:
                turn = {**turn, "last_reply": previous}
        location = pending.state["position"].get(actor)
        response = self.models.call(profile, build_context(
            pending, "open_character", actor=actor, scene_input=scene_input if location == turn["scene_site"] else None,
            turn=turn, input_bytes=self.models.context_budget(profile)), base + ":" + role, consent=consent,
            output=None, accept_complete_json_at_limit=True)
        try:
            proposal = self.parse_proposal(response, can_invite=bool(turn.get("possible_responders")),
                                           can_pass=turn.get("secondary_response", False))
        except ValueError as error:
            world, job = base.split(":", 1)
            self.diagnostics.write("turn", "character_validation", "error", world=world, job=job,
                                   profile=profile, validation=role)
            raise ValueError(f"角色档位 {profile} 已返回。{error} 本轮未入档，尚未调用世界模型。") from error
        if proposal and location is not None and proposal["kind"] == "observe" and proposal["target"] is None:
            proposal["target"] = location
        self.clean_extras(pending, proposal, actor, base)
        return proposal

    def clean_extras(self, pending, proposal, actor, base):
        if proposal and "inner_voice" in proposal:
            voice = proposal["inner_voice"]
            if len(voice) > 60 or unseen_in_text(voice, forbidden_words(pending.locked, pending.events, actor)):
                world_name, job = base.split(":", 1)
                self.diagnostics.write("turn", "character_validation", "skipped", world=world_name, job=job,
                                       validation="inner_voice")
                proposal.pop("inner_voice")
        if proposal and "agenda" in proposal:
            agenda = proposal["agenda"]
            if len(agenda) > 120 or unseen_in_text(agenda, forbidden_words(pending.locked, pending.events, actor)):
                world_name, job = base.split(":", 1)
                self.diagnostics.write("turn", "character_validation", "skipped", world=world_name, job=job,
                                       validation="agenda")
                proposal.pop("agenda")

    def parse_proposal(self, raw, *, can_invite=False, can_pass=False):
        raw = model_json(raw)
        if not raw.strip():
            raise ValueError("返回 JSON 正文为空。")
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"返回内容无法解析为 JSON（第 {exc.lineno} 行，第 {exc.colno} 列）。") from exc
        except (ValueError, RecursionError) as exc:
            raise ValueError("返回内容无法解析为 JSON。") from exc
        if type(item) is not dict:
            raise ValueError("返回内容需要是一个角色提议对象。")
        if can_pass and item == {"kind": "pass"}:
            return None
        item.setdefault("refs", [])
        if item.get("kind") in ("idle", "observe"):
            item.setdefault("target", None)
        missing = PROPOSAL - item.keys()
        if missing:
            raise ValueError("角色提议缺少字段 " + "、".join(sorted(missing)) + "。")
        proposal = {field: item[field] for field in PROPOSAL}
        if can_invite and type(item.get("invite")) is str:
            proposal["invite"] = item["invite"]
        if type(item.get("inner_voice")) is str and item["inner_voice"].strip():
            proposal["inner_voice"] = item["inner_voice"].strip()
        if type(item.get("agenda")) is str:
            proposal["agenda"] = item["agenda"].strip()
        return proposal

    def set_background(self, world, settings):
        with self.locks[world]:
            replay = self.store.load(OWNER, world)
            if replay.state["lifecycle"] == "archived":
                raise ValueError("已归档存档的后台设置不可修改")
            updated = self.models.set_background(world, replay.lineage, settings, default=self.initial_profile(replay))
            self.diagnostics.write("service", "background_settings", "ok", world=world, enabled=updated["enabled"],
                                   daily_limit=updated["daily_limit"])
            return self.status(world)

    def initial_profile(self, replay):
        initial = replay.commands.get("creation-routes")
        return initial["event"]["routes"]["character"] if initial else "mock"

    def require_modes(self, routes, kind, consent):
        if kind == "auto" or not consent:
            raise ValueError("真实模型的手动调用需要确认")
        for route in routes:
            if route != "mock" and route not in self.models.config["models"]:
                raise ValueError("存档包含尚未配置的模型路由")

    def enqueue_rp(self, world, job, text, consent=False, routes=None, current=None, *, separate=False):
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
            if "@" in fragment:
                resolve_references(fragment, self.known_entities(replay))

        validate(text)
        chosen = {role: self.models.choose(replay, role) for role in ("character", "world")}
        if type(routes) is not dict or any(routes.get(role) != current for role, current in chosen.items()):
            raise ValueError("模型路由已经改变，请刷新再发送")
        if any(route != "mock" for route in chosen.values()):
            self.require_modes(chosen.values(), "rp", consent)
        self.queue.add(OWNER, world, job, text, chosen, (current or utc()).timestamp(), validate=validate, separate=separate)
        return self.status(world)

    def discard_rp(self, world, job):
        if type(job) is not str or not JOB_ID.fullmatch(job):
            raise ValueError("请求 ID 无效")
        self.store.load(OWNER, world)
        recovered = self.queue.discard(OWNER, world, job)
        if recovered is None:
            raise ValueError("这条 RP 已开始处理或已完成")
        return {**self.status(world), "recovered_text": recovered}

    def record_failed_rp(self, world, job, *, current=None):
        if type(job) is not str or not JOB_ID.fullmatch(job):
            raise ValueError("请求 ID 无效")
        current = current or utc()
        key = "turn-" + job
        with self.locks[world], self.store.connect(write=True) as db:
            replay = self.store.get_in(db, OWNER, world)
            if key + "-time" not in replay.commands:
                text = self.queue.failed_text(db, OWNER, world, job)
                if replay.state["lifecycle"] != "active":
                    raise ValueError("请先唤醒存档")
                _, entries = self.draft_round(replay, key, "rp", text, None, current)
                entries.append((key + "-rp", {"op": "player_note", "text": text, "after": None}))
                self.store.append_batch(db, OWNER, world, replay.state["version"], entries)
                self.queue.clear(db, OWNER, world, job)
        return self.status(world)

    def write_note(self, world, job, text, after=None, *, current=None):
        if type(job) is not str or not JOB_ID.fullmatch(job):
            raise ValueError("请求 ID 无效")
        key = "note-" + job
        note = {"op": "player_note", "text": text, "after": after}
        with self.locks[world]:
            replay = self.store.load(OWNER, world)
            previous = replay.commands.get(key)
            if previous:
                if previous["event"] != note:
                    raise ValueError("请求 ID 已用于其他补写。")
                return self.status(world)
            entries = []
            if after is None and replay.state["lifecycle"] == "active":
                _, entries = self.draft_round(replay, key, "note", None, None, current or utc())
            self.store.apply_batch(OWNER, world, replay.state["version"], [*entries, (key, note)])
        return self.status(world)

    def remove_note(self, world, target):
        if type(target) is not str or not re.fullmatch(r"evt-[a-f0-9]{24}", target):
            raise ValueError("原话记录 ID 无效")
        with self.locks[world]:
            replay = self.store.load(OWNER, world)
            self.store.apply(OWNER, world, "remove-note-" + target, replay.state["version"],
                             {"op": "remove_note", "target": target})
        return self.status(world)

    def run_pending(self, current=None):
        current = current or utc()
        performed = []
        seen = set()
        for world, job in self.queue.ready(OWNER, current.timestamp()):
            if world in seen or not self.locks[world].acquire(blocking=False):
                continue
            seen.add(world)
            revision = None
            execution = job
            try:
                replay = self.store.load(OWNER, world)
                if replay.state["lifecycle"] == "sleeping":
                    continue
                work = self.queue.claim(OWNER, world, job, current.timestamp())
                if work is None:
                    continue
                text, routes, sent_at, revision, parts = work
                execution = attempt_id(job, revision)
                if "turn-" + execution + "-time" in replay.commands:
                    self.queue.finish(OWNER, world, job, next_at=current.timestamp() + MIN_TURN_GAP_SECONDS, revision=revision)
                    continue
                chosen = {role: self.models.choose(replay, role) for role in ("character", "world")}
                if chosen != routes:
                    raise ValueError("模型路由已变化，请取回后重新发送")
                result = self.turn(world, "rp", execution, replay.state["version"], text=text, consent=True,
                                   current=current, sent_at=sent_at, queued=(job, revision, parts))
                if result.get("rejected"):
                    self.queue.finish(OWNER, world, job, result["reason"], revision=revision,
                                      next_at=max(current, utc()).timestamp() + MIN_TURN_GAP_SECONDS)
                performed.append(world)
            except SupersededRP:
                continue
            except (ValueError, KeyError, OSError) as error:
                try:
                    self.queue.finish(OWNER, world, job, str(error) or "本轮暂未提交", revision=revision)
                except SupersededRP:
                    continue
                self.diagnostics.write("turn", "queued_rp", "error", world=world, job=execution, exception=type(error).__name__)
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
        manifest = replay.locked["mod"]["manifest"]
        if number == 0 and (manifest["mod_id"], manifest["version"]) == ("windbell", "0.3"):
            if not any(row["target"] == "bakery" for row in replay.state["threads"].values()):
                return aware_time(at) + SCENE_IDLE, number
        minutes = 65 + int(checksum([replay.lineage, at, number])[:6], 16) % 52
        return aware_time(at) + timedelta(minutes=minutes), number

    def scene_schedule(self, replay):
        for row in reversed(replay.events):
            cmd, event = row["command"], row["event"]
            if cmd.startswith(("wake-anchor-", "turn-scene-")):
                return None
            if event["op"] != "propose" or event["actor"] == "world" or cmd.startswith("routine-"):
                continue
            if cmd.endswith("-support") and event["proposal"]["visibility"] != "public":
                continue
            if not cmd.startswith("turn-") or cmd.rsplit("-", 1)[-1] not in CHARACTER_ROLES:
                return None
            key = cmd.rsplit("-", 1)[0]
            rp = replay.commands.get(key + "-rp")
            turn_time = replay.commands.get(key + "-time")
            actor = event["actor"]
            site = replay.state["position"][actor]
            if (not rp or not turn_time or event["proposal"]["visibility"] != "public" or event["proposal"]["kind"] == "move"
                    or site is None or site != replay.state["position"]["player"]):
                return None
            timing = turn_time["event"].get("rp_timing")
            at = aware_time(timing["reply_at"] if timing else turn_time["event"]["at"])
            return at + SCENE_IDLE, actor, "scene-" + row["id"].removeprefix("evt-")
        return None

    def autonomous_step(self, world, job, version, pending, entries, actor, replay, *, scene=False):
        _, cycle = self.autonomy_schedule(replay)
        role = "character" if scene or (cycle % 2 and replay.locked["actors"]) else "world"
        if role == "character" and (actor is None or is_asleep(pending, actor)):
            self.commit_turn(world, job, version, entries)
            return self.status(world)
        turn = {"mode": "scene" if scene else "auto", "cycle": cycle, "scene_site": pending.state["position"].get("player")}
        if role == "world":
            turn["actor_positions"] = {id_: pending.state["position"].get(id_) for id_ in pending.locked["actors"]}
        policy = self.models.background(world, replay.lineage)
        profile = policy[role] if policy["enabled"] else "mock"
        messages = build_context(pending, "open_" + role, actor=actor if role == "character" else None, turn=turn,
                                 input_bytes=self.models.context_budget(profile))
        try:
            answer = self.models.call(profile, messages, f"{world}:{job}:{role}", automated=True,
                                      background=(world, replay.lineage, role), output=None, accept_complete_json_at_limit=True)
        except ValueError:
            self.diagnostics.write("turn", "background_call", "error", world=world, job=job, profile=profile, role=role)
            raise
        if role == "character":
            proposal = self.parse_proposal(answer)
            self.clean_extras(pending, proposal, actor, f"{world}:{job}")
            author = actor
        else:
            raw, weather = pop_weather(model_json(answer))
            verdict, dropped = clean_verdict(raw)
            if dropped:
                self.diagnostics.write("turn", "world_validation", "skipped", world=world, job=job,
                                       profile=profile, validation="extra_fields",
                                       fields="、".join(dropped)[:120])
            if not verdict or verdict["decision"] != "none":
                self.diagnostics.write("turn", "world_validation", "rejected", world=world, job=job, profile=profile)
                raise ValueError("后台世界模型返回无效")
            proposal = verdict["initiative"]
            if world_portrays_character(proposal, pending.locked["actors"]):
                proposal = None
            author = "world"
            weather_event = self.weather_entry(pending, f"turn-{job}", weather, world=world, job=job)
            if weather_event:
                entries.append(weather_event)
        if proposal is not None:
            entries.append((f"turn-{job}-{role}", {"op": "propose", "actor": author, "proposal": proposal}))
        records = self.commit_turn(world, job, version, entries)
        self.diagnostics.write("turn", "scene" if scene else "auto", "committed", world=world, job=job,
                               version=version + len(records), event_count=len(records))
        return self.status(world)

    def run_due(self, current=None):
        current = current or utc()
        performed = []
        for world in self.store.list(OWNER):
            if not self.locks[world].acquire(blocking=False):
                continue
            try:
                replay = self.store.load(OWNER, world)
                if replay.state["lifecycle"] != "active":
                    continue
                if any(not item["error"] for item in self.queue.visible(OWNER, world)):
                    continue
                if replay.locked["mod"].get("calendar", {}).get("time_mode") == "realistic":
                    key = f"daily-tick-{int(current.timestamp())}"
                    pending, entries = self.draft_round(replay, key, "routine", None, None, current)
                    if entries[-1][1]["op"] == "propose":
                        self.store.apply_batch(OWNER, world, replay.state["version"], entries)
                        performed.append(world)
                        continue
                due, cycle = self.autonomy_schedule(replay)
                scene = self.scene_schedule(replay)
                if current < due and (scene is None or current < scene[0]):
                    continue
                policy = self.models.background(world, replay.lineage)
                exhausted = policy["enabled"] and policy["used"] >= policy["daily_limit"]
                if scene and current >= scene[0]:
                    _, actor, job = scene
                    if ((not exhausted or policy["character"] == "mock")
                            and not self.models.existing_attempt(f"{world}:{job}:character")):
                        version = replay.state["version"]
                        pending, entries = self.draft_round(replay, "turn-" + job, "scene", None, None, current)
                        self.autonomous_step(world, job, version, pending, entries, actor, replay, scene=True)
                        performed.append(world)
                        continue
                bucket = int(current.timestamp() // (30 * 60))
                job = f"auto-{cycle:08d}-{bucket:08d}"
                role = "character" if cycle % 2 and replay.locked["actors"] else "world"
                if (current < due or (exhausted and policy[role] != "mock")
                        or self.models.existing_attempt(f"{world}:{job}:{role}")):
                    continue
                self.turn(world, "auto", job, replay.state["version"], current=current)
                performed.append(world)
            except (ValueError, KeyError):
                continue
            finally:
                self.locks[world].release()
        return performed
