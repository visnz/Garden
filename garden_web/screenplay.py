"""Render a save's committed event history as a readable screenplay (Markdown).

Two views: the public script (what a viewer of the story could see) and the
omniscient script (adds private proposals and backstage scheduling markers).
The export is owner-only; it reads committed events only and never calls a
model. Raw fidelity stays with the ZIP backup — this file is for reading,
replaying and video scripting.
"""

from garden_engine.definitions import aware_time

TIME_GAP_MINUTES = 30
ADVANCE_MARK_SECONDS = 600

SOURCE_TAGS = (("auto-", "【自主推进】"), ("advance-", "【手动推进】"), ("turn-ambient-", "【催促】"),
               ("scene-", "【场景收尾】"), ("routine-", "【作息】"), ("travel-", "【移动】"))

ITEM_KINDS = {"take": "拾取", "use": "使用", "give": "赠送"}
WORLD_KINDS = {"local_event": "场景", "thread": "线索推进", "discover": "新物品", "new_location": "新场景",
               "inform": "转述", "suggest_npc": "新人物建议", "introduce_npc": "新人物登记"}
LIFECYCLE_NAMES = {"sleeping": "存档休眠", "active": "存档唤醒", "archived": "存档归档"}


def _clock(record):
    return aware_time(record["clock"])


def _stamp(moment):
    return moment.strftime("%Y-%m-%d %H:%M")


def _source(command):
    for prefix, tag in SOURCE_TAGS:
        if command.startswith(prefix):
            return tag
    return ""


def render_screenplay(replay, world="", *, omniscient=False, exported_at=None):
    locked = replay.locked
    mod = locked["mod"]
    player_name = locked["player"]["name"]
    actors = locked["actors"]
    entities = replay.state["entities"]

    def person(actor_id):
        if actor_id == "player":
            return player_name
        if actor_id in actors:
            return actors[actor_id]["name"]
        return entities.get(actor_id, {}).get("name", actor_id)

    def place(location_id):
        return entities.get(location_id, {}).get("name", location_id)

    lines = [f"# {mod['manifest']['name']} · 剧本导出", ""]
    header = [f"- 存档：{world}（谱系 {replay.lineage}）",
              "- 视角：" + ("全知（含私下与后台标记）" if omniscient else "公开剧本"),
              "- 导出时间：" + _stamp(aware_time(exported_at)) if exported_at else None,
              "- 标记说明：【场景】场景转换与现场事件；【线索推进】可复用的剧情后果；【物品】持有变动；"
              "【作息】生命形态作息；【天气】环境短语更新；【回顾】阶段公开事实摘要；"
              "【自主推进】【手动推进】后台来源；【催促】旁白催促触发的氛围回合；【旁白】场外问答记录。"
              + ("全知版追加：（私下）角色内心与私有事实、【心声】角色内心独白、【世界暗线】、【后台】设置变更。" if omniscient else "")]
    lines += [row for row in header if row]
    lines.append("")

    player_at = locked["player"].get("initial_location_id") or mod["opening"].get("location_id")
    scene_open = False
    last_clock = None
    pending_advance = 0

    def flush_advance():
        nonlocal pending_advance
        if pending_advance >= ADVANCE_MARK_SECONDS:
            minutes = pending_advance // 60
            span = f"{minutes // 60} 小时 {minutes % 60} 分" if minutes >= 60 else f"{minutes} 分钟"
            lines.append(f"【时间推进 {span}】")
            lines.append("")
        pending_advance = 0

    def tick(record):
        nonlocal last_clock
        moment = _clock(record)
        if last_clock is None or (moment - last_clock).total_seconds() >= TIME_GAP_MINUTES * 60:
            lines.append(f"⏱ {_stamp(moment)}")
            lines.append("")
        last_clock = moment

    def scene(title, record):
        nonlocal scene_open
        flush_advance()
        lines.append(f"## 场景：{title} · {_stamp(_clock(record))}")
        lines.append("")
        scene_open = True

    def emit(text, record, source=True):
        flush_advance()
        tag = _source(record["command"]) if source else ""
        tick(record)
        lines.append(f"{tag}{text}" if tag else text)
        lines.append("")

    for record in replay.events:
        event = record["event"]
        op = event.get("op")
        if op == "advance":
            pending_advance += event.get("seconds", event.get("minutes", 0) * 60)
            continue
        if op == "wall_anchor" or op == "remove_note":
            continue
        if op == "lifecycle":
            if omniscient:
                emit(f"【{LIFECYCLE_NAMES.get(event['status'], event['status'])}】", record)
            continue
        if op in {"routes", "narration"}:
            if omniscient:
                detail = (", ".join(f"{key}={value}" for key, value in
                                    (event.get("routes") or event.get("settings") or {}).items()))
                emit(f"【后台】{'模型路由' if op == 'routes' else '叙事设置'}变更：{detail}", record, source=False)
            continue
        if op == "wake_character":
            emit(f"【作息】{person(event['actor'])}醒来了。", record)
            continue
        if op == "npc_decision":
            name = entities.get(event["candidate"], {}).get("name")
            if name and event["approved"]:
                emit(f"【新人物确认】{name}正式登场。", record, source=False)
            continue
        if op == "player_rp":
            emit(f"**{player_name}**：{event['text']}", record, source=False)
            if "move_to" in event:
                player_at = event["move_to"]
                scene(place(player_at), record)
            continue
        if op == "player_note":
            if record["id"] not in replay.deleted_notes:
                emit(f"**{player_name}（补写）**：{event['text']}", record, source=False)
            continue
        if op == "weather":
            emit(f"【天气】{event['text']}", record, source=False)
            continue
        if op == "inner_voice":
            if omniscient:
                emit(f"【心声】{person(event['actor'])}：{event['text']}", record, source=False)
            continue
        if op == "digest":
            emit(f"【回顾】{event['text']}", record, source=False)
            continue
        if op == "narrator":
            emit(f"【旁白】问：{event['question'].strip()}\n　答：{event['reply'].strip()}", record, source=False)
            continue
        if op != "propose":
            continue
        actor, proposal = event["actor"], event["proposal"]
        kind, scope = proposal["kind"], proposal["visibility"]
        if scope != "public" and not omniscient:
            continue
        if record["command"] == "prologue":
            scene(place(proposal["target"] or player_at), record)
            lines.append(proposal["text"])
            lines.append("")
            last_clock = _clock(record)
            continue
        if actor != "world":
            name = person(actor) + ("（私下）" if scope != "public" else "")
            if kind == "move":
                emit(f"→ {person(actor)}前往{place(proposal['target'])}。", record)
            emit(f"**{name}**：{proposal['text']}", record, source=False)
            continue
        label = WORLD_KINDS.get(kind)
        private = scope != "public"
        if kind in ITEM_KINDS:
            extra = f"{ITEM_KINDS[kind]} ×{proposal.get('quantity', 1)}"
            if kind == "give":
                extra += f" → {person(proposal.get('recipient'))}"
            emit(f"【物品·{extra}】{proposal['text']}", record)
        elif label:
            prefix = "【世界暗线·" if private else f"【{label}·"
            emit(f"{prefix}{proposal['detail']}】{proposal['text']}", record)
        elif private:
            emit(f"【世界暗线·{proposal['detail']}】{proposal['text']}", record)
        else:
            emit(f"> {proposal['text']}", record)
    flush_advance()
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines) + "\n"
