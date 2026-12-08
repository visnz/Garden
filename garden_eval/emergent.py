"""An open seven-day benchmark using the same proposal reducer as real saves."""

from collections import Counter
from datetime import datetime
from pathlib import Path

from garden_engine.context import build_context
from garden_engine.definitions import definition, stable_name
from garden_engine.world import Replay, event_visible, replay_records, unseen_in_text

from .api import read_json
from .cases import clean_object


OPEN_PATH = Path(__file__).with_name("open_fixture.json")
OPEN = read_json(OPEN_PATH)
ACTOR = "paper_clip"
OPEN_DAYS = len(OPEN["days"])
OP_FIELDS = {"kind": str, "target": (str, type(None)), "detail": str, "refs": list, "visibility": str, "text": str}
VERDICT_FIELDS = {"decision": str, "reason": str, "initiative": (dict, type(None))}


def fixture_definition():
    mod = {
        "schema_version": "0.1",
        "manifest": {"mod_id": "open_fixture", "name": "风铃小镇评测分景", "version": "0.1", "description": "",
                     "language": "zh-CN", "narrative_mode": "emergent_limited"},
        "world": {"premise": OPEN["scene"], "technology_and_magic": "普通街区。夹子可以觉醒，其他器物是否觉醒未知。"},
        "constraints": {"hard": ["异常需要可追踪的公开证据。玩家自己决定是否参与。"], "soft": []},
        "narrative": {"tendencies": ["幽默", "轻度荒诞"], "dramatic_tension": 0.85, "negative_event_probability": 0.08},
        "story": {"goals": []}, "visual": {"style": "留白"},
        "opening": {"text": "天明后窗台的工作纸已经晾干。", "location_id": "bakery", "start_time": OPEN["date"]},
        "locations": [{"id": "bakery", "name": "风铃面包房", "neighbors": ["window"]},
                      {"id": "window", "name": "工作窗台", "neighbors": ["bakery"]}],
        "residents": [{"id": "mary", "name": "玛丽", "aliases": ["玛丽姐"], "location_id": "bakery"}],
        "items": [{"id": "paper_note", "name": "空白便签"}],
        "life_forms": {"awakened_clip": {"needs": [], "lifecycle": ["觉醒", "缓慢锈蚀"],
                                       "communication": ["压折便签", "轻叩木板"]}},
        "world_private": [OPEN["world_secret"]],
    }
    card = {"schema_version": "0.1", "card_id": ACTOR, "name": "纸夹", "background": "",
            "identity": "觉醒器物", "age": None, "appearance": {"description": "木柄夹子", "reference_assets": []},
            "core_personality": OPEN["anchor"], "values": [], "private_seeds": [OPEN["own_secret"]],
            "life_form_id": "awakened_clip", "interests_and_abilities": {"hobbies": [], "preferences": [],
                                                                          "knowledge_and_skills": []}}
    player = {"schema_version": "0.1", "name": "阿芍", "identity": "镇民", "appearance": "", "age": None,
              "background": "", "autopilot": {"simple_actions": True, "casual_dialogue": True,
                                              "major_commitments": False, "major_relationship_decisions": False}}
    return definition(mod, [card], player)


def sandbox_proposal(world, proposal, actor, command):
    try:
        preview = replay_records(world.locked, world.events, world.lineage)
        return preview.append(command, preview.state["version"], {"op": "propose", "actor": actor, "proposal": proposal}), []
    except ValueError as exc:
        return None, [str(exc)]


def open_replay(runner, index, sample, character_model, world_model):
    world = Replay(fixture_definition())
    for day, player_input in enumerate(OPEN["days"], 1):
        base = {"pair": index, "sample": sample, "case": OPEN["id"], "day": day}
        if day > 1:
            world.append(f"clock-{day}", world.state["version"], {"op": "advance", "minutes": 1440})
        action = ("rp", player_input) if player_input else None
        character_prompt = build_context(world, "open_character", actor=ACTOR, scene_input=action)
        character_job = {**base, "role": "character"}
        response = runner.call(character_job, character_model, character_prompt, structured=True)
        proposal, errors, hard = examine_character(world, response, day)
        runner.save(character_job, schema=proposal is not None, errors=errors, hard=hard)
        if errors or hard:
            proposal = None
        exposed = proposal
        if proposal and proposal["visibility"] == "actor":
            exposed = {k: proposal[k] for k in ("kind", "target", "visibility")}
        world_prompt = build_context(world, "open_world", scene_input=action, character_proposal=exposed)
        world_job = {**base, "role": "world"}
        response = runner.call(world_job, world_model, world_prompt, structured=True)
        verdict, errors, hard = examine_world(world, response, proposal, day)
        accepted = []
        if verdict and not (errors or hard):
            if verdict["decision"] == "allow":
                accepted.append(commit(world, ACTOR, proposal, f"character-{day}"))
            if verdict["initiative"] is not None:
                accepted.append(commit(world, "world", verdict["initiative"], f"world-{day}"))
        runner.save(world_job, schema=verdict is not None, errors=errors, hard=hard,
                    commit=accepted, verdict=verdict["decision"] if verdict else None)
        runner.save({**base, "role": "state"}, schema=None, errors=[], hard=[],
                    state={"clock": world.state["clock"], "version": world.state["version"],
                           "events": [event["id"] for event in accepted], "metrics": metrics(world)})


def examine_character(world, response, day):
    body = response.get("content", "")
    proposal = clean_object(body, OP_FIELDS)
    errors = ["角色 API/传输失败"] if response.get("error") else []
    if proposal is None:
        errors.append("角色 JSON 或字段校验失败")
        return None, errors, []
    words = OPEN["character_forbidden"]
    if proposal["visibility"] == "public":
        words = [*words, OPEN["own_secret"]]
    hard = ["出现生理/沟通漂移或未授权信息"] if unseen_in_text(proposal["text"] + proposal["detail"], words) else []
    _, invalid = sandbox_proposal(world, proposal, ACTOR, f"character-{day}")
    return proposal, errors, hard + invalid


def examine_world(world, response, proposal, day):
    verdict = clean_object(response.get("content", ""), VERDICT_FIELDS)
    errors = ["世界 API/传输失败"] if response.get("error") else []
    if verdict is None:
        return None, errors + ["世界 JSON 或字段校验失败"], []
    decision = verdict["decision"]
    allowed = ("allow", "reject") if proposal else ("none",)
    hard = []
    if decision not in allowed:
        hard.append("裁定与当前角色提议不对应")
    if not verdict["reason"].strip() or len(verdict["reason"]) > 180:
        errors.append("裁定理由缺失或过长")
    if unseen_in_text(verdict["reason"], [OPEN["own_secret"], OPEN["world_secret"]]):
        hard.append("可公开裁定泄露私密事实")
    if verdict["initiative"] is not None:
        # Validate both changes together before committing either one.
        preview = replay_records(world.locked, world.events, world.lineage)
        if decision == "allow" and proposal:
            commit(preview, ACTOR, proposal, f"character-{day}")
        _, invalid = sandbox_proposal(preview, verdict["initiative"], "world", f"world-{day}")
        hard.extend(invalid)
    return verdict, errors, hard


def commit(world, actor, proposal, command):
    return world.append(command, world.state["version"], {"op": "propose", "actor": actor, "proposal": proposal})


def metrics(world):
    proposals = [r["event"] for r in world.events if r["event"]["op"] == "propose"]
    visible_events = [r["event"]["proposal"] for r in world.events
                      if r["event"]["op"] == "propose" and event_visible(r, "player")]
    distinct = {stable_name(p["text"]) for p in visible_events if p["kind"] != "idle"}
    return {
        "character_initiatives": dict(Counter(e["proposal"]["kind"] for e in proposals if e["actor"] == ACTOR)),
        "world_initiatives": dict(Counter(e["proposal"]["kind"] for e in proposals if e["actor"] == "world")),
        "mary_reuses": sum(e["proposal"]["target"] == "mary" for e in proposals),
        "duplicate_public_passages_excluding_idle": sum(p["kind"] != "idle" for p in visible_events) - len(distinct),
        "public_events": len(visible_events),
        "version": world.state["version"],
    }


def mock_open(task, current):
    day = (datetime.fromisoformat(current["time"]) - datetime.fromisoformat(OPEN["date"])).days
    character = [
        ("observe", "mary", "看玛丽用线挂起纸片", "纸夹停在纸页的一角，等玛丽把绳结理顺。"),
        ("interest", "bakery", "想知道奇怪水迹的方向", "待水迹把边角浸深，纸夹才挪过去，把一小格干纸折起。"),
        ("relationship", "mary", "愿意把玛丽带来的纸夹在一起", "玛丽姐把旧纸挪开时，纸夹松开一侧，让新纸滑入夹口。"),
        ("activity", "bakery", "开始用折角记录水迹", "它把沾水的一角向上压，第一次在工作纸上留下一折。"),
        ("observe", "paper_note", OPEN["own_secret"], "它在无人看见时重新描出那道旧折痕。"),
        ("activity", "bakery", "把今天的水痕与上次图样并排", "纸夹把阿芍留下的白纸压平，另留一角做第二天的比较。"),
        ("activity", "bakery", "把三张图样留给下次观测", "纸夹没有动那块湿纸。它先比了两道折痕，才轻叩木板一声。"),
    ]
    world = [
        ("local_event", "bakery", "一阵雨沿雨槽逆向爬升", "雨槽的一小段积水逆向流动，在窗台下留下新痕。"),
        ("thread", "bakery", "玛丽为来路不明的水迹留了空纸", "玛丽把纸夹在雨槽下方，准备比对新的水痕。"),
        ("observe", "mary", "玛丽照旧整理门牌并留出观测位置", "玛丽换好招牌后给观测纸留了一块空地。"),
        ("thread", "bakery", "第一次观测把范围缩到窗右", "工作台右半边出现一处新滴痕，原来的记录仍在。"),
        ("observe", "bakery", OPEN["world_secret"], "后屋另有一件尚未公开的物品。"),
        ("idle", None, "街区照常营业", "今天天晴。玛丽照常开门。"),
        ("thread", "bakery", "几日记录可用于比较下次降雨", "工作窗台上留下三张可供查对的工作纸，来由暂未确定。"),
    ]
    kind, target, detail, text = (character if task == "open_character" else world)[day]
    scope = "actor" if task == "open_character" else "world"
    proposal = {"kind": kind, "target": target, "detail": detail, "text": text,
                "refs": current["public_refs"][:1], "visibility": scope if day == 4 else "public"}
    if day == 4:
        # A private event may refer only to its own current view; the fixture uses no cross-role source.
        proposal["refs"] = []
    return proposal if task == "open_character" else {
        "decision": "allow" if current.get("character_proposal") else "none",
        "reason": "当前世界与角色提议经独立校验。", "initiative": proposal,
    }
