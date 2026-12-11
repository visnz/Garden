import json
import zipfile
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from unittest import TestCase

from garden_engine.admin import AdminService
from garden_engine.context import build_context, role_view
from garden_engine.definitions import definition
from garden_engine.prompts import BOOK, build_messages, documentation
from garden_engine.references import resolve_references
from garden_engine.store import NotFound, WorldStore
from garden_engine.world import Replay, replay_records, resolve_entity
from garden_eval.__main__ import new_metadata
from garden_eval.api import chat_body, encode
from garden_eval.emergent import ACTOR, OPEN, examine_character, examine_world, fixture_definition
from garden_eval.ledger import Ledger
from garden_eval.report import report
from garden_eval.runner import MockProvider, Runner
from garden_eval.profiles import validate_profiles
from garden_eval.templates import TemplateError, load_template, validate

from test_p0 import CONFIG, temporary_fixture


def proposal(kind="observe", target="mary", detail="玛丽在店里", *, text="纸夹轻叩木板。", refs=(), scope="public"):
    return {"kind": kind, "target": target, "detail": detail, "text": text,
            "refs": list(refs), "visibility": scope}


def event(actor=ACTOR, **kwargs):
    return {"op": "propose", "actor": actor, "proposal": proposal(**kwargs)}


class PromptTests(TestCase):
    def test_reference_can_distinguish_two_items_with_the_same_name(self):
        cakes = {id_: {"id": id_, "name": "蛋糕", "kind": "object", "aliases": []}
                 for id_ in ("birthday_cake", "tea_cake")}
        with self.assertRaisesRegex(ValueError, "无法唯一"):
            resolve_references("拿 @蛋糕。", cakes)
        text, refs = resolve_references("拿 @[蛋糕|tea_cake]。", cakes)
        self.assertEqual(text, "拿 蛋糕。")
        self.assertEqual([entry["id"] for entry in refs], ["tea_cake"])

    def test_layers_and_backend_style_isolation(self):
        for task in BOOK["contracts"]:
            with self.subTest(task=task):
                system, user = build_messages(task, mod={"hard": ["A"]}, actor={"name": "B"},
                                              memory={"events": ["C"]}, current={"clock": "D"}, style="自定义文学文风")
                self.assertEqual(BOOK["global"] in system["content"], task != "character_draft")
                self.assertIn(BOOK["contracts"][task], documentation())
                self.assertEqual(set(json.loads(user["content"])), {"actor", "mod", "memory", "current"})
                self.assertEqual("自定义文学文风" in system["content"], task in {
                    "screen_rp", "fixed_character", "open_character",
                })
                default_system, _ = build_messages(task)
                self.assertEqual(BOOK["style_atmosphere"] in default_system["content"], task in {
                    "fixed_character", "open_character", "open_world",
                })
                self.assertEqual(BOOK["style_atmosphere"] in system["content"], task == "open_world")

    def test_open_tasks_carry_a_silent_self_check_section(self):
        for task, role in (("open_character", "character"), ("open_world", "world")):
            with self.subTest(task=task):
                system, _ = build_messages(task)
                self.assertIn("【输出前自检】\n" + BOOK["self_check"][role], system["content"])
                self.assertIn("核对过程不要写出来", system["content"])
        for task in ("summary", "world_ooc", "screen_rp"):
            with self.subTest(task=task):
                system, _ = build_messages(task)
                self.assertNotIn("【输出前自检】", system["content"])
        self.assertIn("## 输出前自检", documentation())

    def test_persona_anchor_returns_after_events_and_uses_nonhuman_contract(self):
        replay = Replay(fixture_definition())
        for i in range(7):
            replay.append(f"advance-{i}", i, {"op": "advance", "minutes": 1440})
        messages = build_context(replay, "open_character", actor=ACTOR)
        data = json.loads(messages[1]["content"])
        self.assertEqual(data["actor"]["core_personality"], OPEN["anchor"])
        self.assertEqual(data["actor"]["life_form"]["needs"], [])
        self.assertIn("压折便签", data["actor"]["life_form"]["communication"])
        self.assertEqual(data["mod"]["narrative"]["dramatic_tension"], 0.85)
        self.assertEqual(data["mod"]["narrative"]["negative_event_probability"], 0.08)
        _, _, issues = examine_character(replay, {"content": json.dumps(proposal(text="纸夹开口回答。"))}, 1)
        self.assertTrue(issues)

    def test_entity_recall_respects_independent_visibility_and_original_refs(self):
        locked = fixture_definition()
        locked["actors"]["sibling"] = {**locked["actors"][ACTOR], "card_id": "sibling", "name": "隔壁纸夹"}
        replay = Replay(locked)
        public = replay.append("old-public", 0, event("world", text="周五再来取留好的书。"))
        private = replay.append("old-private", 1, event(scope="actor", detail="蓝绳记号仅由纸夹留存", text="纸夹给自己记下蓝绳记号。"))
        world_only = replay.append("old-world", 2, event("world", scope="world", detail="账本底下另有便条", text="压在账本底下的便条。"))
        for index in range(5):
            replay.append(f"later-{index}", index + 3, {"op": "player_rp", "text": f"玩家整理了抽屉 {index}。"})

        for task, actor, expected in (
            ("open_character", ACTOR, {public["id"], private["id"]}),
            ("open_character", "sibling", {public["id"]}),
            ("open_world", None, {public["id"], world_only["id"]}),
        ):
            with self.subTest(task=task, actor=actor):
                messages = build_context(replay, task, actor=actor, scene_input=("rp", "玩家问玛丽姐是否还记得约定。"))
                data = json.loads(messages[1]["content"])
                self.assertIn("关联旧事", messages[0]["content"])
                memory = data["memory"]
                self.assertEqual(len(memory["events"]), 4)
                refs = {rec["id"] for key in ("recalled_events", "continuity") for rec in memory.get(key, [])}
                self.assertEqual(refs, expected)
                self.assertTrue(refs.issubset(data["current"]["valid_refs"]))
                self.assertEqual(refs.intersection(data["current"]["public_refs"]), {public["id"]})
        for channel in (None, ("ooc", "玛丽姐以前说过什么？"), ("rp", "玩家在原地等了一会儿。")):
            messages = build_context(replay, "open_world", scene_input=channel)
            self.assertNotIn("recalled_events", json.loads(messages[1]["content"])["memory"])

    def test_entity_recall_prefers_stable_targets_and_excludes_overlapping_names(self):
        locked = fixture_definition()
        next(row for row in locked["mod"]["locations"] if row["id"] == "bakery")["name"] = "玛丽安面包房"
        replay = Replay(locked)
        wrong = replay.append("overlap", 0, {"op": "player_rp", "text": "玩家散步到了玛丽安面包房。"})
        brief = replay.append("alias", 1, {"op": "player_rp", "text": "玩家问候了玛丽姐。"})
        old = replay.append("old-source", 2, event("world", text="蜡纸上留着周日的日期。"))
        newer_duplicate = replay.append("same-source", 3, event("world", text="蜡纸上留着周日的日期。"))
        for index, text in enumerate(("第一次借阅。", "第二次借阅。", "第三次借阅。")):
            replay.append(f"other-old-{index}", index + 4, {"op": "player_rp", "text": "玛丽姐：" + text})
        for index in range(4):
            replay.append(f"new-{index}", index + 7, {"op": "player_rp", "text": f"玩家经过长椅 {index}。"})

        query = ("rp", "玩家向玛丽姐打招呼。")
        prompt = build_context(replay, "open_character", actor=ACTOR, scene_input=query)
        data = json.loads(prompt[1]["content"])
        refs = [record["id"] for record in data["memory"]["recalled_events"]]
        self.assertEqual(len(refs), 3)
        self.assertEqual(refs[0], newer_duplicate["id"])
        self.assertFalse({wrong["id"], brief["id"], old["id"]}.intersection(refs))
        other = build_context(replay, "open_character", actor=ACTOR, scene_input=("rp", "玩家走向玛丽安面包房。"))
        other_data = json.loads(other[1]["content"])
        self.assertEqual([record["id"] for record in other_data["memory"]["recalled_events"]], [wrong["id"]])

    def test_old_excerpts_are_removed_before_locked_persona_and_recent_history(self):
        replay = Replay(fixture_definition())
        old = replay.append("old", 0, event("world", text="在周六把书送到这里。"))
        for index in range(4):
            replay.append(f"near-{index}", index + 1, {"op": "player_rp", "text": f"玩家数了窗台的物品 {index}。"})
        query = ("rp", "玩家问起玛丽姐。")
        first = build_context(replay, "open_character", actor=ACTOR, scene_input=query)
        budget = len(encode(first).encode("utf-8")) - 1
        trimmed = build_context(replay, "open_character", actor=ACTOR, scene_input=query, input_bytes=budget)
        self.assertLessEqual(len(encode(trimmed).encode("utf-8")), budget)
        full, reduced = (json.loads(messages[1]["content"]) for messages in (first, trimmed))
        self.assertIn(old["id"], full["current"]["valid_refs"])
        self.assertNotIn(old["id"], reduced["current"]["valid_refs"])
        self.assertNotIn("recalled_events", reduced["memory"])
        self.assertEqual(reduced["memory"]["events"], full["memory"]["events"])
        self.assertEqual(reduced["actor"], full["actor"])

    def test_over_budget_opening_and_older_events_yield_to_current_turn(self):
        locked = fixture_definition()
        locked["mod"]["opening"]["text"] = "纸窗上映着长长的树影。" * 60
        replay = Replay(locked)
        for index in range(4):
            replay.append(f"scene-{index}", index,
                          {"op": "player_rp", "text": f"玩家翻到第 {index + 1} 页。" + "窗纱随风轻轻摇动。" * 25})
        query = ("rp", "玩家合上了书。")
        turn = {"scene_site": replay.state["position"]["player"],
                "entity_refs": [{"id": "home", "name": "住处", "kind": "location"}]}
        for task, actor in (("open_character", ACTOR), ("open_world", None)):
            with self.subTest(task=task):
                options = {"actor": actor, "scene_input": query, "turn": turn}
                full_messages = build_context(replay, task, **options)
                full = json.loads(full_messages[1]["content"])
                opening_bytes = len(encode(full["current"]["opening"]).encode("utf-8"))
                budget = len(encode(full_messages).encode("utf-8")) - opening_bytes - 100
                messages = build_context(replay, task, input_bytes=budget, **options)
                self.assertLessEqual(len(encode(messages).encode("utf-8")), budget)
                reduced = json.loads(messages[1]["content"])
                self.assertEqual(reduced["actor"], full["actor"])
                self.assertEqual(reduced["mod"], full["mod"])
                self.assertNotIn("opening", reduced["current"])
                for key in ("input", "turn", "entities", "location"):
                    self.assertEqual(reduced["current"][key], full["current"][key])
                self.assertEqual(reduced["memory"]["events"], full["memory"]["events"][1:])
                refs = sorted(row["id"] for row in reduced["memory"]["events"])
                self.assertEqual(reduced["current"]["valid_refs"], refs)
                self.assertEqual(reduced["current"]["public_refs"], refs)

    def test_recent_character_condition_survives_a_change_of_scene_and_history_trimming(self):
        replay = Replay(fixture_definition())
        fatigue = replay.append("carried-home", 0, event(
            kind="move", target="window", detail="被背到窗边，仍然虚脱", text="纸夹伏在肩上，动不了。"))
        replay.append("moved-with-cast", 1, {"op": "player_rp", "text": "玩家走到窗边。", "move_to": "window"})
        for index in range(5):
            replay.append(f"unrelated-{index}", index + 2, {"op": "player_rp", "text": "玩家看了一眼。"})
        for task, actor in (("open_character", ACTOR), ("open_world", None)):
            with self.subTest(task=task):
                messages = build_context(replay, task, actor=actor, input_bytes=0)
                data = json.loads(messages[1]["content"])
                self.assertEqual([row["id"] for row in data["memory"]["continuity"]], [fatigue["id"]])
                self.assertIn(fatigue["id"], data["current"]["public_refs"])
                self.assertIn("切换地点不会自行解除状态", messages[0]["content"])
        replay.append("time-passes", replay.state["version"], {"op": "advance", "minutes": 1441})
        messages = build_context(replay, "open_character", actor=ACTOR)
        self.assertNotIn("continuity", json.loads(messages[1]["content"])["memory"])

    def test_explicit_reference_recalls_correct_source_when_display_names_match(self):
        locked = fixture_definition()
        locked["mod"].setdefault("items", []).append({"id": "berry_cake", "name": "蛋糕"})
        locked["mod"].setdefault("residents", []).append({"id": "cake_friend", "name": "蛋糕"})
        replay = Replay(locked)
        correct = replay.append("cake-source", 0, event("world", target="berry_cake", text="留在窗台的那块是草莓味。"))
        replay.append("friend-source", 1, event("world", target="cake_friend", text="来访的旅客买好了今晚的车票。"))
        for i in range(4):
            replay.append(f"filler-{i}", i + 2, {"op": "player_rp", "text": f"玩家翻看书页 {i}。"})
        messages = build_context(replay, "open_character", actor=ACTOR, scene_input=("rp", "玩家想起了蛋糕。"),
                                 turn={"entity_refs": [{"id": "berry_cake", "name": "蛋糕", "kind": "object"}]})
        memory = json.loads(messages[1]["content"])["memory"]
        self.assertEqual([row["id"] for row in memory["recalled_events"]], [correct["id"]])

    def test_custom_card_fields_follow_their_role_context(self):
        locked = fixture_definition()
        attitude = [{"label": "对玛丽的态度", "value": "感激她去年的帮助。"}]
        background = [{"label": "过去", "value": "在远处经营旧书店。"}]
        locked["actors"][ACTOR]["custom_fields"] = attitude
        locked["player"]["custom_fields"] = background
        replay = Replay(locked)
        role = json.loads(build_context(replay, "open_character", actor=ACTOR)[1]["content"])
        world = json.loads(build_context(replay, "open_world")[1]["content"])
        self.assertEqual(role["actor"]["custom_fields"], attitude)
        self.assertNotIn("custom_fields", role["current"]["player"])
        self.assertEqual(world["current"]["player"]["custom_fields"], background)

    def test_knowledge_distinguishes_a_witness_a_recipient_and_an_uninformed_character(self):
        locked = fixture_definition()
        for card_id, name in (("sibling", "窗边纸夹"), ("absent", "远处纸夹")):
            locked["actors"][card_id] = {**locked["actors"][ACTOR], "card_id": card_id, "name": name,
                                        "initial_location_id": "window"}
        replay = Replay(locked)
        source = replay.append("bakery-event", 0, event("world", kind="local_event", target="bakery",
                               detail="烤炉附近的灯先熄了", text="风铃面包房的灯灭了一瞬。"))
        action = replay.append("own-action", 1, event(detail="往门前的木托盘靠过去"))
        report = replay.append("mary-tells-sibling", 2, event("world", kind="inform", target="sibling",
                               refs=[source["id"]], detail="店主转述熄灯一事",
                               text="玛丽来到窗前，告诉窗边纸夹面包房的灯刚才短暂熄灭。"))
        replay.append("mary-tells-witness", 3, event("world", kind="inform", target=ACTOR,
                      refs=[source["id"]], detail="转述与已有见闻重合",
                      text="玛丽把先前熄灯的情况又说了一遍。"))

        def knowledge(actor):
            data = json.loads(build_context(replay, "open_character", actor=actor)[1]["content"])
            return {record["id"]: record["knowledge"] for record in data["memory"]["events"]}

        witness = knowledge(ACTOR)
        self.assertEqual(witness[source["id"]], {"kind": "firsthand", "event": source["id"]})
        self.assertEqual(witness[action["id"]]["kind"], "firsthand")
        listener = knowledge("sibling")
        self.assertEqual(listener[source["id"]], {"kind": "heard", "event": report["id"], "about": source["id"]})
        self.assertEqual(listener[report["id"]]["kind"], "heard")
        self.assertEqual(knowledge("absent")[source["id"]], {"kind": "public_record"})

    def test_hearsay_requires_a_target_character_and_a_public_citation(self):
        replay = Replay(fixture_definition())
        private = replay.append("secret", 0, event("world", scope="world", detail="账本夹层里的标记"))
        public = replay.append("public", 1, event("world", detail="外边的风向变了"))
        for target, refs, scope in (
            (ACTOR, [private["id"]], "public"),
            ("mary", [public["id"]], "public"),
            (ACTOR, [], "public"),
            (ACTOR, [public["id"]], "world"),
        ):
            with self.subTest(target=target, refs=refs, scope=scope):
                with self.assertRaises(ValueError):
                    replay.append("rejected", 2, event("world", kind="inform", target=target,
                                  detail="有人带来消息", text="有人转述之前的事。", refs=refs, scope=scope))
                self.assertEqual(replay.state["version"], 2)
                self.assertEqual(replay.event_knowledge[ACTOR], {})

    def test_information_isolation_between_agents_and_ooc(self):
        locked = fixture_definition()
        locked["actors"]["sibling"] = {**locked["actors"][ACTOR], "card_id": "sibling", "name": "隔壁纸夹",
                                       "private_seeds": ["东端绒线"]}
        replay = Replay(locked)
        actor = replay.append("private", 0, event(detail=OPEN["own_secret"], text="私有实验纪录", scope="actor"))
        world = replay.append("world-private", 1, event("world", detail=OPEN["world_secret"], scope="world"))
        own = build_context(replay, "open_character", actor=ACTOR, scene_input=("ooc", "私人 OOC 句"))
        other = build_context(replay, "open_character", actor="sibling")
        observer = build_context(replay, "open_world")
        summary = build_context(replay, "summary")
        self.assertIn(actor["id"], own[1]["content"])
        self.assertNotIn(world["id"], own[1]["content"])
        self.assertNotIn("私人 OOC 句", own[1]["content"])
        self.assertNotIn(OPEN["own_secret"], other[1]["content"])
        self.assertNotIn(OPEN["own_secret"], observer[1]["content"])
        self.assertIn(world["id"], observer[1]["content"])
        self.assertNotIn(actor["id"], summary[1]["content"])
        self.assertNotIn(world["id"], summary[1]["content"])


class EngineTests(TestCase):
    def test_realistic_routines_follow_local_time_and_respect_life_form_needs(self):
        fixture = fixture_definition()
        mod, player = fixture["mod"], fixture["player"]
        mod["calendar"] = {"time_mode": "realistic", "timezone": "Asia/Shanghai"}
        clip = fixture["actors"][ACTOR]
        keeper = {**clip, "card_id": "keeper", "name": "阿槐", "life_form_id": None,
                  "life_form": {"needs": ["睡眠", "进食"]}}
        guest = {**keeper, "card_id": "guest", "name": "阿岸"}
        locked = definition(mod, [clip, keeper, guest], player, start="2026-12-08T15:30:00+00:00")
        replay = Replay(locked)
        self.assertIsNone(replay.routine_of(ACTOR))
        self.assertEqual(replay.routine_of("keeper")["phase"], "sleep")
        self.assertEqual(replay.routine_of("guest")["phase"], "sleep")
        entries = replay.routine_entries()
        self.assertEqual(len(entries), 2)
        self.assertEqual({entry["proposal"]["detail"] for _, entry in entries}, {"进入夜间睡眠"})
        for command, entry in entries:
            replay.append(command, replay.state["version"], entry)
        self.assertEqual(replay.routine_entries(), [])

        command, wake = replay.wake_entry("keeper")
        replay.append(command, replay.state["version"], wake)
        replay = replay_records(locked, replay.events)
        self.assertIsNone(replay.routine_of("keeper"))
        replay.append("dawn", replay.state["version"], {"op": "advance", "minutes": 480})
        breakfast = [event["proposal"] for _, event in replay.routine_entries()]
        self.assertEqual(replay.routine_of("keeper")["period"], "breakfast")
        self.assertTrue(any(item["target"] == "keeper" and "阿槐" in item["text"] for item in breakfast))

        locked["mod"]["calendar"]["time_mode"] = "dreamlike"
        dream = Replay(locked)
        self.assertIsNone(dream.routine_of("keeper"))
        self.assertEqual(dream.routine_entries(), [])
        _, context = build_context(dream, "open_character", actor="keeper")
        self.assertEqual(json.loads(context["content"])["mod"]["time_mode"], "dreamlike")

    def test_realistic_routine_walks_characters_home_before_sleeping(self):
        fixture = fixture_definition()
        mod, player = fixture["mod"], fixture["player"]
        mod["calendar"] = {"time_mode": "realistic", "timezone": "Asia/Shanghai"}
        clip = fixture["actors"][ACTOR]
        keeper = {**clip, "card_id": "keeper", "name": "阿槐", "life_form_id": None,
                  "life_form": {"needs": ["睡眠", "进食"]}}
        locked = definition(mod, [keeper], player, start="2026-12-08T15:30:00+00:00")
        replay = Replay(locked)
        replay.append("outing", replay.state["version"], {"op": "propose", "actor": "keeper",
            "proposal": {"kind": "move", "target": "window", "detail": "去窗台", "refs": [],
                         "visibility": "public", "text": "阿槐走向工作窗台。"}})
        self.assertEqual(replay.state["position"]["keeper"], "window")
        entries = replay.routine_entries()
        self.assertEqual(len(entries), 1)
        command, entry = entries[0]
        self.assertEqual((entry["proposal"]["kind"], entry["proposal"]["target"]), ("move", "bakery"))
        replay.append(command, replay.state["version"], entry)
        self.assertEqual(replay.state["position"]["keeper"], "bakery")
        entries = replay.routine_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][1]["proposal"]["detail"], "进入夜间睡眠")
        self.assertNotIn("将就", entries[0][1]["proposal"]["text"])

        one_way = fixture_definition()
        one_way["mod"]["calendar"] = {"time_mode": "realistic", "timezone": "Asia/Shanghai"}
        one_way["mod"]["locations"] = [{"id": "bakery", "name": "风铃面包房", "neighbors": ["window"]},
                                       {"id": "window", "name": "工作窗台", "neighbors": []}]
        locked = definition(one_way["mod"], [keeper], one_way["player"], start="2026-12-08T15:30:00+00:00")
        replay = Replay(locked)
        replay.append("outing", replay.state["version"], {"op": "propose", "actor": "keeper",
            "proposal": {"kind": "move", "target": "window", "detail": "去窗台", "refs": [],
                         "visibility": "public", "text": "阿槐走向工作窗台。"}})
        entries = replay.routine_entries()
        self.assertEqual(len(entries), 1)
        proposal = entries[0][1]["proposal"]
        self.assertEqual(proposal["kind"], "activity")
        self.assertIn("工作窗台", proposal["text"])

    def test_weather_and_inner_voice_ops_validate_hide_secrets_and_replay(self):
        replay = Replay(fixture_definition())
        self.assertIsNone(replay.state["weather"])
        replay.append("weather-1", 0, {"op": "weather", "text": "雪夜"})
        self.assertEqual(replay.state["weather"], "雪夜")
        replay.append("voice-1", 1, {"op": "inner_voice", "actor": ACTOR, "text": "想一直待在灯下。"})
        self.assertEqual(replay.state["inner_voices"][ACTOR], "想一直待在灯下。")
        replay.append("secret-1", 2, {"op": "propose", "actor": "world", "proposal": proposal(
            kind="thread", target="mary", detail="暗渠里的字条", scope="world")})
        for command, event in (
                ("weather-2", {"op": "weather", "text": "雪" * 31}),
                ("weather-3", {"op": "weather", "text": "暗渠里的字条旁下雪了"}),
                ("voice-2", {"op": "inner_voice", "actor": "nobody", "text": "你好。"}),
                ("voice-3", {"op": "inner_voice", "actor": ACTOR, "text": ""}),
                ("voice-4", {"op": "inner_voice", "actor": ACTOR, "text": "我想着暗渠里的字条。"}),
                ("voice-5", {"op": "inner_voice", "actor": ACTOR, "text": "想" * 61})):
            with self.subTest(command=command), self.assertRaises(ValueError):
                replay.append(command, replay.state["version"], event)
        replay.append("narration-1", replay.state["version"], {"op": "narration",
                      "settings": {"length": 50, "playfulness": 50, "emoji": False, "status_bar": False}})
        self.assertFalse(replay.state["narration"]["status_bar"])
        again = replay_records(replay.locked, replay.events)
        self.assertEqual(again.state["weather"], "雪夜")
        self.assertEqual(again.state["inner_voices"], replay.state["inner_voices"])
        _, context = build_context(again, "open_world")
        self.assertEqual(json.loads(context["content"])["current"]["weather"], "雪夜")
        _, character_context = build_context(again, "open_character", actor=ACTOR)
        rendered = json.loads(character_context["content"])
        self.assertEqual(rendered["current"]["weather"], "雪夜")
        self.assertNotIn("inner_voice", rendered["current"])

    def test_digest_ops_validate_refs_and_feed_long_term_memory(self):
        replay = Replay(fixture_definition())
        replay.append("public-1", 0, event("world", kind="observe", target="mary",
                                           detail="玛丽擦了擦柜台", text="柜台的木纹亮了一点。"))
        replay.append("public-2", 1, event(ACTOR, detail="纸夹看了看窗外", text="纸夹往窗外挪了挪。"))
        first, second = (record["id"] for record in replay.events)
        replay.append("digest-1", 2, {"op": "digest", "text": "下午店里安静，纸夹看了看窗外。",
                                      "refs": [first, second]})
        for command, event_ in (
                ("digest-2", {"op": "digest", "text": "回顾" * 101, "refs": [first]}),
                ("digest-3", {"op": "digest", "text": "引用了不存在的事件。", "refs": ["evt-none"]}),
                ("digest-4", {"op": "digest", "text": "重复来源。", "refs": [first, first]}),
                ("digest-5", {"op": "digest", "text": "没有来源。", "refs": []})):
            with self.subTest(command=command), self.assertRaises(ValueError):
                replay.append(command, replay.state["version"], event_)
        self.assertEqual([row["kind"] for row in role_view(replay, "player", public_only=True)],
                         ["observe", "observe"])
        again = replay_records(replay.locked, replay.events)
        _, context = build_context(again, "open_character", actor=ACTOR)
        memory = json.loads(context["content"])["memory"]
        self.assertEqual(memory["digests"][0]["text"], "下午店里安静，纸夹看了看窗外。")
        self.assertEqual(memory["digests"][0]["refs"], [first, second])

    def test_player_card_context_respects_scene_and_private_profile(self):
        locked = fixture_definition()
        locked["player"].update(gender="女性", appearance="戴一条绿围巾", background="旧日的秘密经历",
                                personality_optional="慢热")
        replay = Replay(locked)
        _, context = build_context(replay, "open_character", actor=ACTOR)
        visible = json.loads(context["content"])
        self.assertEqual(visible["actor"]["appearance"], "木柄夹子")
        self.assertEqual(visible["current"]["player"]["appearance"], "戴一条绿围巾")
        self.assertEqual(visible["current"]["player"]["gender"], "女性")
        self.assertNotIn("background", visible["current"]["player"])
        self.assertNotIn("personality_optional", visible["current"]["player"])
        replay.move_subject("player", "window")
        _, away = build_context(replay, "open_character", actor=ACTOR)
        self.assertNotIn("player", json.loads(away["content"])["current"])
        _, world = build_context(replay, "open_world")
        self.assertEqual(json.loads(world["content"])["current"]["player"]["background"], "旧日的秘密经历")

    def test_draft_greenhouse_cannot_open_and_demo_mods_can_lock(self):
        greenhouse = Path("mods/greenhouse_no_0/mod.yaml")
        validate(greenhouse, "mod", draft=True)
        with self.assertRaises(TemplateError):
            validate(greenhouse, "mod")
        fixture = fixture_definition()
        card = dict(fixture["actors"][ACTOR])
        card.pop("life_form_id")
        demos = sorted(Path("templates/demo_mods").glob("*.yaml")) + [greenhouse.parent / "playtest/mod.yaml"]
        for path in demos:
            with self.subTest(path=path):
                locked = definition(load_template(path), [card], fixture["player"], start=fixture["start"])
                self.assertEqual(Replay(locked).state["position"][ACTOR], locked["mod"]["opening"]["location_id"])

    def test_duplicate_incident_blocked_habit_allowed_and_entity_reused(self):
        replay = Replay(fixture_definition())
        self.assertEqual(resolve_entity(replay.state["entities"], "玛丽 姐"), "mary")
        replay.append("incident-1", 0, event("world", kind="local_event", detail="门铃倒着响"))
        with self.assertRaisesRegex(ValueError, "同一独特事件"):
            replay.append("incident-2", 1, event("world", kind="local_event", detail="门铃，倒着响！"))
        with self.assertRaisesRegex(ValueError, "沿用"):
            replay.append("collision", 1, event("world", kind="discover", target=None, detail="玛丽姐"))
        for i in range(2):
            replay.append(f"habit-{i}", 1 + i, event(kind="idle", target=None, detail="照常打开工作窗"))
        self.assertEqual(replay.state["version"], 3)
        self.assertEqual(len(replay.state["incidents"]), 1)

    def test_invalid_operations_leave_no_state_and_world_can_follow_its_own_thread(self):
        world = Replay(fixture_definition())
        with self.assertRaises(ValueError):
            world.append("bad-time", 0, {"op": "advance", "minutes": -1})
        with self.assertRaises(ValueError):
            world.append("bad-public", 0, event(text=OPEN["own_secret"]))
        with self.assertRaises(ValueError):
            world.append("bad-move", 0, event(kind="move", target="mary"))
        self.assertEqual(world.state["version"], 0)
        ready = event(kind="move", target="window")
        world.append("move", 0, ready)
        self.assertEqual(world.state["position"][ACTOR], "window")
        self.assertIsNone(world.append("move", 0, ready))
        with self.assertRaisesRegex(ValueError, "版本"):
            world.append("other", 0, event())
        _, errors, hard = examine_world(world, {"content": json.dumps({
            "decision": "none", "reason": "无角色提议，NPC 继续观察。",
            "initiative": proposal("thread", "bakery", "第一次比较已完成"),
        })}, None, 2)
        self.assertEqual((errors, hard), ([], []))

    def test_private_refs_cannot_be_promoted_by_public_proposal(self):
        world = Replay(fixture_definition())
        record = world.append("private", 0, event(detail="自己留的标记", scope="actor"))
        with self.assertRaisesRegex(ValueError, "refs.*不可公开"):
            world.append("public", 1, event(refs=[record["id"]]))

    def test_relationship_requires_another_person_and_replays_the_attitude(self):
        locked = fixture_definition()
        locked["player"]["name"] = "乙"
        replay = Replay(locked)
        for target in (ACTOR, "window"):
            with self.subTest(target=target):
                with self.assertRaisesRegex(ValueError, "relationship 的 target 只能是其他人物"):
                    replay.append("wrong-target", 0, event(kind="relationship", target=target))
        change = event(kind="relationship", target="player", detail="开始愿意向乙求助")
        replay.append("toward-player", 0, change)
        restored = replay_records(locked, replay.events)
        self.assertEqual(restored.state["relationships"][f"{ACTOR}:player:public"]["detail"], "开始愿意向乙求助")

    def test_local_event_reports_an_extra_field_without_exposing_its_value(self):
        replay = Replay(fixture_definition())
        action = event("world", kind="local_event", target="window")
        action["proposal"]["quantity"] = "不应出现在报错里的值"
        with self.assertRaisesRegex(ValueError, "多出 quantity") as raised:
            replay.append("extra-field", 0, action)
        self.assertNotIn(action["proposal"]["quantity"], str(raised.exception))
        self.assertEqual(replay.state["version"], 0)

class StoreTests(TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_fixture())
        self.store = WorldStore(self.root / "world.sqlite3")
        self.admin = AdminService(self.store, "alice", CONFIG)
        self.locked = fixture_definition()
        self.admin.create("one", self.locked)

    def test_explicit_empty_cast_can_be_saved_and_reopened(self):
        mod = self.locked["mod"]
        mod["calendar"] = {"time_mode": "realistic"}
        empty = definition(mod, [], self.locked["player"], allow_empty_cast=True)
        self.store.create("alice", "empty", empty)
        reopened = self.store.load("alice", "empty")
        self.assertEqual(reopened.locked["actors"], {})
        self.assertEqual(reopened.routine_entries(), [])

    def test_isolation_locking_and_distinct_provenance(self):
        self.admin.create("parallel", self.locked)
        other = AdminService(self.store, "bob")
        self.assertEqual(other.list_worlds(), [])
        with self.assertRaises(NotFound):
            other.status("one")
        a = self.store.apply("alice", "one", "same-command", 0, event())
        b = self.store.apply("alice", "parallel", "same-command", 0, event())
        self.assertNotEqual(a["id"], b["id"])
        with self.assertRaisesRegex(ValueError, "未获知"):
            self.store.apply("alice", "parallel", "cross-world", 1, event(refs=[a["id"]]))
        self.locked["mod"]["manifest"]["version"] = "999"
        self.assertEqual(self.admin.status("one")["mod_version"], "0.1")

    def test_delete_removes_save_and_leaves_other_saves_intact(self):
        self.store.apply("alice", "one", "public-action", 0, event())
        self.admin.create("two", self.locked)
        self.store.delete("alice", "one")
        with self.assertRaises(NotFound):
            self.store.load("alice", "one")
        self.assertEqual(self.store.list("alice"), ["two"])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE world='one'").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM worlds WHERE world='two'").fetchone()[0], 1)
        with self.assertRaises(NotFound):
            self.store.delete("alice", "one")
        self.assertEqual(self.store.load("alice", "two").locked["mod"]["manifest"]["name"],
                         self.locked["mod"]["manifest"]["name"])

    def test_sleep_is_exact_and_catalog_has_no_credential_material(self):
        self.admin.lifecycle("one", "sleep", 0, "sleeping")
        before = self.admin.status("one")
        with self.assertRaises(ValueError):
            self.admin.advance("one", "implicit-catchup", 1, 20)
        with self.assertRaises(ValueError):
            self.store.apply("alice", "one", "action-in-sleep", 1, event())
        self.assertEqual(before, self.admin.status("one"))
        self.admin.lifecycle("one", "wake", 1, "active")
        self.assertEqual(self.admin.status("one")["clock"], before["clock"])
        self.admin.assign_routes("one", "model-routing", 2, {"character": "qwen-flash"})
        self.assertEqual(self.admin.status("one")["routes"], {"character": "qwen-flash"})
        self.assertNotIn("KEY", json.dumps(self.admin.available_profiles()))

    def test_export_restore_new_database_preserves_history_and_context(self):
        self.store.apply("alice", "one", "private-action", 0,
                         event(scope="actor", detail=OPEN["own_secret"]))
        self.store.apply("alice", "one", "public-action", 1, event())
        self.admin.advance("one", "clock-1", 2, 30)
        original = self.store.load("alice", "one")
        path = self.root / "backup.zip"
        self.admin.export("one", path)
        new_store = WorldStore(self.root / "separate" / "fresh.sqlite3")
        other = AdminService(new_store, "bob", CONFIG)
        status = other.restore("copied", path)
        restored = new_store.load("bob", "copied")
        self.assertEqual(status["lifecycle"], "sleeping")
        self.assertEqual(status["clock"], original.state["clock"])
        self.assertEqual(restored.events[:3], original.events)
        self.assertEqual(build_context(restored, "open_character", actor=ACTOR),
                         build_context(original, "open_character", actor=ACTOR))
        self.assertNotIn(OPEN["own_secret"], json.dumps(status, ensure_ascii=False))
        with self.assertRaises(ValueError):
            other.restore("copied", path)
        other.assign_routes("copied", "switch", status["version"], {"character": "ds-flash"})
        latest = other.status("copied")
        other.lifecycle("copied", "wake", latest["version"], "active")
        self.assertEqual(other.status("copied")["clock"], status["clock"])

    def test_zip_paths_and_tampered_content_are_rejected(self):
        source = self.root / "good.zip"
        self.admin.export("one", source)
        with zipfile.ZipFile(source) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        for filename, data in [("tampered.zip", {**entries, "definitions.json": b"{}"}),
                               ("paths.zip", {**entries, "../danger": b"x"})]:
            target = self.root / filename
            with zipfile.ZipFile(target, "w") as archive:
                for name, contents in data.items():
                    archive.writestr(name, contents)
            with self.assertRaises(ValueError):
                self.admin.restore("failed", target)
        self.assertEqual(self.store.list("alice"), ["one"])

    def test_concurrent_same_version_only_one_writer(self):
        def attempt(command):
            try:
                self.store.apply("alice", "one", command, 0, event())
            except ValueError:
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(attempt, ["job-a", "job-b"])), 1)
        self.assertEqual(self.admin.status("one")["version"], 1)


class OpenSuiteTests(TestCase):
    def test_mock_injection_and_custom_completion_limit(self):
        config = {**CONFIG, "models": {**CONFIG["models"], "ds-flash": {
            **CONFIG["models"]["ds-flash"], "output_limit_field": "max_completion_tokens",
        }}}
        validate_profiles(config)
        messages = build_messages("open_character")
        body = chat_body(config["providers"]["deepseek"], config["models"]["ds-flash"], messages, True, 40)
        self.assertEqual(body["max_completion_tokens"], 40)
        self.assertNotIn("max_tokens", body)
        provider = MockProvider(lambda prompt: {"status": 429, "request_count": len(prompt)})
        self.assertEqual(provider.complete({}, None, body, 0), {"status": 429, "request_count": 2})

    def test_seven_days_open_mock_report_replay_and_metrics(self):
        parent = self.enterContext(temporary_fixture())
        args = Namespace(mock=True, suite="open", seed=42, repeats=1, mixed_repeats=1,
                         config="profiles.json", out=parent / "open")
        metadata = new_metadata(CONFIG, args, [("ds-flash", "qwen-flash")], Decimal(0))
        with Ledger(args.out, metadata) as ledger:
            runner = Runner(CONFIG, {}, ledger)
            runner.long()
            runner.long()
            report(ledger)
            checks = ledger.checks()
            self.assertEqual(len(ledger.rows()), 14)
            self.assertFalse([check for check in checks if check["errors"] or check["hard"]])
            last = next(check["state"]["metrics"] for check in checks if check["role"] == "state" and check["day"] == 7)
            self.assertEqual(set(last["character_initiatives"]), {"observe", "interest", "relationship", "activity"})
            self.assertTrue({"local_event", "thread", "observe", "idle"} <= last["world_initiatives"].keys())
            self.assertEqual(last["duplicate_public_passages_excluding_idle"], 0)
            self.assertEqual(last["public_events"], 12)
        html = (args.out / "report.html").read_text(encoding="utf-8")
        self.assertIn("开放七天", html)
        self.assertNotIn("ds-flash", html)
