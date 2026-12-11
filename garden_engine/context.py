"""Rebuild task context from a locked definition and the authorized event view."""

import re
from copy import deepcopy

from garden_eval.api import encode

from .definitions import aware_time, life_form, stable_name
from .prompts import build_messages
from .world import CHARACTER_ACTIONS, WORLD_ACTIONS, event_visible, visible


def select(obj, keys):
    return {k: obj[k] for k in keys if k in obj}


def profile_view(card, fields):
    profile = {}
    for key in fields:
        value = card.get(key)
        if key == "appearance" and isinstance(value, dict):
            value = value.get("description")
        if isinstance(value, str) and value.strip():
            profile[key] = value[:500]
    return profile


def event_view(rec):
    payload = rec["event"]
    record = {"id": rec["id"], "clock": rec["clock"]}
    if payload["op"] == "player_rp":
        record.update(actor="player", kind="rp", text=payload["text"])
        if "move_to" in payload:
            record["target"] = payload["move_to"]
    else:
        record.update(actor=payload["actor"], **select(payload["proposal"], ("kind", "target", "detail", "text", "recipient", "quantity")))
    return record


def role_view(replay, viewer, *, public_only=False, limit=4):
    events = [r for r in replay.events if event_visible(r, viewer, public_only) and not replay.is_note(r)]
    return [event_view(rec) for rec in events[-limit:]]


def player_notes(replay):
    notes = []
    latest = "opening"
    for row in replay.events:
        if replay.is_note(row):
            if row["id"] not in replay.deleted_notes:
                after = row["event"].get("after")
                clock = replay.records[after]["clock"] if after in replay.records else (
                    replay.locked["start"] if after == "opening" else row["clock"])
                notes.append({"id": row["id"], "after": after or latest, "clock": clock, "text": row["event"]["text"]})
        elif event_visible(row, "player", public_only=True):
            latest = row["id"]
    return notes


def with_knowledge(record, knowledge, ref="id"):
    if knowledge is None:
        return record
    origin = knowledge.get(record[ref], {"kind": "public_record"})
    return {**record, "knowledge": origin}


def event_content(event):
    return tuple(event.get(field) for field in ("actor", "kind", "target", "detail", "text"))


def recall_events(replay, viewer, entities, query, recent, *, references=()):
    names = {}
    for entity in entities:
        for label in (entity["name"], *entity["aliases"]):
            name = stable_name(label)
            if len(name) >= 2:
                names.setdefault(name, set()).add(entity["id"])
    # Longer visible names take precedence over substrings. Shared labels remain ambiguous.
    pattern = re.compile("|".join(map(re.escape, sorted(names, key=lambda name: (-len(name), name))))) if names else None

    def mentioned(text):
        matches = set()
        for match in pattern.finditer(stable_name(text)) if pattern else ():
            ids = names[match[0]]
            if len(ids) == 1:
                matches.update(ids)
        return matches

    # Third-person RP normally names the player, regardless of the current topic.
    visible_ids = {entity["id"] for entity in entities}
    explicit = {ref["id"] for ref in references} & visible_ids
    focus = (explicit | mentioned(query)) - {"player"}
    if not focus:
        return []
    recent_ids = {record["id"] for record in recent}
    seen = {event_content(record) for record in recent}
    candidates = []
    for index, raw in enumerate(replay.events):
        if raw["id"] in recent_ids or not event_visible(raw, viewer) or replay.is_note(raw):
            continue
        record = event_view(raw)
        linked = record.get("target") in focus
        matching = focus & mentioned(record["text"])
        if (linked or matching) and event_content(record) not in seen:
            candidates.append(((linked, len(matching), index), record))

    recalled = []
    for _, record in sorted(candidates, key=lambda item: item[0], reverse=True):
        signature = event_content(record)
        if signature in seen:
            continue
        seen.add(signature)
        record["text"] = record["text"][:180]
        if "detail" in record:
            record["detail"] = record["detail"][:100]
        recalled.append(record)
        if len(recalled) == 3:
            break
    return recalled


def build_context(replay, task, *, actor=None, scene_input=None, character_proposal=None, turn=None,
                  input_bytes=None):
    locked, state = replay.locked, replay.state
    if task == "summary":
        return build_messages(task, memory={"events": role_view(replay, "player", public_only=True, limit=8)})
    if task not in {"open_character", "open_world"}:
        raise ValueError("存档上下文只支持开放角色、世界和摘要任务")
    viewer = actor if task == "open_character" else "world"
    if task == "open_character" and viewer not in locked["actors"]:
        raise ValueError("未知角色身份")
    card = locked["actors"].get(viewer, {})
    mod = locked["mod"]
    actor_data = select(card, ("name", "identity", "species", "background", "core_personality", "values",
                               "temperament", "interests_and_abilities", "speech_style", "routine",
                               "initiative", "independence", "player_address", "public_profile", "intimacy_response"))
    if card:
        actor_data["id"] = viewer
        actor_data["life_form"] = life_form(mod, card)
        actor_data.update(profile_view(card, ("appearance", "nickname", "player_calls_character", "player_relationship")))
        if card.get("custom_fields"):
            actor_data["custom_fields"] = list(card["custom_fields"])
    world_data = select(mod.get("world", {}), ("premise", "era", "culture", "technology_and_magic", "atmosphere"))
    allowed_mod = {"world": world_data, "constraints": select(mod["constraints"], ("hard", "soft")),
                   "id": mod["manifest"]["mod_id"], "version": mod["manifest"]["version"],
                   "narrative_mode": mod["manifest"]["narrative_mode"], "narrative": mod.get("narrative", {})}
    time_mode = mod.get("calendar", {}).get("time_mode")
    if time_mode:
        allowed_mod["time_mode"] = time_mode
    knowledge = replay.event_knowledge.get(viewer)
    recent = role_view(replay, viewer)
    memory = {"events": [with_knowledge({**record, "text": record["text"][:240]}, knowledge) for record in recent],
              "private_notes": card.get("private_seeds", []), "developments": {}}
    notes = player_notes(replay)[-4:]
    if notes:
        memory["player_notes"] = [{"clock": note["clock"], "text": note["text"][:240]} for note in notes]
    digests = [record for record in replay.events if record["event"]["op"] == "digest"]
    if digests:
        memory["digests"] = [{"clock": record["clock"], "text": record["event"]["text"][:200],
                              "refs": record["event"]["refs"]} for record in digests[-3:]]
    if viewer == "world":
        memory["private_notes"] = mod.get("world_private", [])
        allowed_mod["story_goals"] = mod["story"]["goals"]
        seeds = mod["story"].get("seeds")
        if isinstance(seeds, list) and seeds:
            allowed_mod["story_seeds"] = [seed[:180] for seed in seeds[:4] if isinstance(seed, str)]
    development_sources = set()
    public_sources = {r["id"] for r in replay.events if event_visible(r, "player", public_only=True)}
    visible_entities = [select(e, ("id", "name", "kind", "aliases")) for e in state["entities"].values()
                        if visible(e["visibility"], "world", viewer)]
    targets = {e["id"] for e in visible_entities}
    for segment in ("interests", "relationships", "activities", "threads"):
        # Older developments remain useful after their raw event leaves the recent window.
        available = [v for v in state[segment].values() if visible(v["visibility"], v["actor"], viewer)
                     and (viewer == "world" or v["actor"] in (viewer, "world"))]
        selected = [v for v in available[-4:] if v["target"] in targets]
        memory["developments"][segment] = [with_knowledge(item, knowledge, ref="source") for item in selected]
        development_sources.update(v["source"] for v in selected)
    current = {
        "time": state["clock"], "opening": mod["opening"]["text"],
        "entities": visible_entities,
        "location": state["position"].get(viewer),
        "neighbors": state["entities"].get(state["position"].get(viewer), {}).get("neighbors", []),
        "actions": sorted(CHARACTER_ACTIONS if viewer != "world" else WORLD_ACTIONS),
    }
    player_site = state["position"]["player"]
    viewer_site = state["position"].get(viewer)
    scene_site = (turn or {}).get("scene_site", player_site) if viewer == "world" else viewer_site
    on_scene = {id_ for id_ in locked["actors"] if scene_site is not None
                and state["position"].get(id_) == scene_site}
    tracked = on_scene if viewer == "world" else {viewer}
    continuity = {}
    now = aware_time(state["clock"])
    for record in reversed(replay.events):
        if not tracked:
            break
        actor_id = record["event"].get("actor")
        if (actor_id in tracked and event_visible(record, viewer, public_only=viewer == "world")):
            if (now - aware_time(record["clock"])).total_seconds() > 86_400:
                break
            entry = event_view(record)
            continuity[entry["id"]] = with_knowledge({**entry, "text": entry["text"][:240]}, knowledge)
            tracked.remove(actor_id)
            if len(continuity) == 2:
                break
    scene = next((place for place in mod.get("locations", []) if place["id"] == scene_site), None)
    if scene and isinstance(scene.get("description"), str) and scene["description"].strip():
        current["scene_description"] = scene["description"][:500]
    if viewer == "world":
        current["player"] = profile_view(locked["player"], ("name", "nickname", "identity", "species", "gender", "appearance",
                                                            "background", "personality_optional"))
        if locked["player"].get("custom_fields"):
            current["player"]["custom_fields"] = list(locked["player"]["custom_fields"])
    elif viewer_site is not None and viewer_site == player_site:
        current["player"] = profile_view(locked["player"], ("name", "nickname", "species", "gender", "appearance"))
    if state.get("weather"):
        current["weather"] = state["weather"]
    agendas = state.get("agendas", {})
    if viewer == "world":
        known_agendas = {id_: agendas[id_] for id_ in locked["actors"] if id_ in agendas}
        if known_agendas:
            current["actor_agendas"] = known_agendas
    elif viewer in agendas:
        current["agenda"] = agendas[viewer]
    scene = player_site if viewer == "world" else viewer_site
    company = {id_: cast_card for id_, cast_card in locked["actors"].items()
               if id_ != viewer and scene is not None and state["position"].get(id_) == scene}
    if company:
        current["company"] = [{"id": id_, **profile_view(cast_card, ("name", "appearance"))}
                              for id_, cast_card in list(company.items())[:4]]
    if time_mode == "realistic":
        considered = locked["actors"] if viewer == "world" else [viewer, *company]
        routines = {id_: routine["phase"] for id_ in considered if (routine := replay.routine_of(id_))}
        if routines:
            current["routine_phases"] = routines
    if card:
        current["narration"] = state["narration"]
        if viewer in state["resident_items"]:
            current["held_items"] = state["resident_items"][viewer]
    if viewer == "world":
        current["character_proposal"] = character_proposal
        suggestions = list(state["npc_suggestions"].values())[-8:]
        if suggestions:
            current["npc_suggestions"] = [{"name": item["name"], "dismissed": item["dismissed"]} for item in suggestions]
        residents = state["resident_cards"]
        if residents:
            site = state["position"]["player"]
            query = stable_name(scene_input[1]) if scene_input and scene_input[0] == "rp" else ""
            named = {id_ for id_ in residents if stable_name(state["entities"][id_]["name"]) in query}
            relevant = [id_ for id_ in reversed(residents)
                        if id_ in named or (site is not None and state["position"][id_] == site)]
            current["resident_cards"] = [{"id": id_, "name": state["entities"][id_]["name"],
                                          "location": state["position"][id_], "description": residents[id_]["description"][:180]}
                                         for id_ in sorted(relevant, key=lambda id_: id_ not in named)[:4]]
        if scene_input and scene_input[0] == "rp":
            site = state["position"]["player"]
            current["player_items"] = {
                "player": locked["player"]["name"],
                "nearby": {id_: stock["quantity"] for id_, stock in state["item_stock"].items()
                           if stock["location_id"] == site and stock["quantity"] > 0},
                "held": state["inventory"],
                "tracked": sorted(state["item_stock"].keys() | mod["opening"].get("inventory", {}).keys()),
                "consumables": [id_ for id_ in state["consumables"]
                                if id_ in state["inventory"] or id_ in state["item_stock"]
                                and state["item_stock"][id_]["location_id"] == site],
            }
    if turn:
        current["turn"] = turn
    if scene_input is not None:
        # The caller routes RP and OOC separately. Only world tasks receive OOC.
        channel, text = scene_input
        if channel == "rp" or channel == "ooc" and viewer == "world":
            current["input"] = {"channel": channel, "text": text}
    style = None
    if locked["style"] and card:
        style_book = locked["style"]
        style = "\n".join(str(v) for v in style_book["style_traits"].values())
        if style_book["avoid"]:
            style += "\n避免：" + "、".join(style_book["avoid"])
    recalled = (recall_events(replay, viewer, visible_entities, scene_input[1], recent,
                              references=(turn or {}).get("entity_refs", ()))
                if scene_input and scene_input[0] == "rp" else [])
    recalled = [with_knowledge(record, knowledge) for record in recalled if record["id"] not in continuity]
    while True:
        if recalled:
            memory["recalled_events"] = recalled
        else:
            memory.pop("recalled_events", None)
        active_ids = {event["id"] for event in memory["events"]}
        carried = [record for id_, record in continuity.items() if id_ not in active_ids]
        if carried:
            memory["continuity"] = carried
        else:
            memory.pop("continuity", None)
        refs = development_sources | {event["id"] for event in memory["events"] + recalled + carried}
        current["valid_refs"] = sorted(refs)
        current["public_refs"] = sorted(refs & public_sources)
        messages = build_messages(task, mod=allowed_mod, actor=actor_data, memory=memory, current=current, style=style)
        if input_bytes is None or len(encode(messages).encode("utf-8")) <= input_bytes:
            return messages
        if recalled:
            recalled.pop()
        elif memory.get("player_notes"):
            memory["player_notes"].pop(0)
        elif actor_data.get("custom_fields"):
            actor_data["custom_fields"].pop()
        elif current.get("player", {}).get("custom_fields"):
            current["player"]["custom_fields"].pop()
        elif current.get("opening") and memory["events"]:
            current.pop("opening")
        elif len(memory["events"]) > 2:
            memory["events"].pop(0)
        elif current.get("player", {}).get("background"):
            current["player"].pop("background")
        else:
            return messages


def public_entities(replay):
    return {entity_id: select(entity, ("id", "kind", "name", "aliases"))
            for entity_id, entity in replay.state["entities"].items() if entity["visibility"] == "public"}


def public_view(replay):
    state = replay.state
    return deepcopy({
        "clock": state["clock"], "lifecycle": state["lifecycle"],
        "entities": list(public_entities(replay).values()),
        "recent_events": role_view(replay, "player", public_only=True),
    })
