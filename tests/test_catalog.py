import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from garden_web.game import Garden, OWNER
from garden_engine.context import build_context


class CatalogTests(TestCase):
    def setUp(self):
        self.root = Path.cwd()
        self.data = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        self.garden = Garden(self.root, self.data)
        self.catalog = self.garden.catalog

    def test_clearing_time_mode_preserves_other_calendar_settings(self):
        module = self.catalog.copy_module("greenhouse_trial")
        reset = self.catalog.save_module({"id": module["id"], "time_mode": None})
        self.assertIsNone(reset["time_mode"])
        customized = reset["text"].replace("calendar: {}", "calendar:\n  timezone: Asia/Shanghai\n  time_mode: realistic")
        reset = self.catalog.save_module({"id": module["id"], "text": customized, "time_mode": None})
        calendar = self.catalog.resolve(reset["id"])[0]["calendar"]
        self.assertEqual(calendar, {"timezone": "Asia/Shanghai"})

    def test_module_world_and_style_edits_round_trip_and_keep_other_settings(self):
        module = self.catalog.copy_module("greenhouse_trial")
        id_ = module["id"]
        original = self.catalog.export_module(id_)
        self.assertEqual(module["world"]["premise"], original["module"]["world"]["premise"])
        self.assertEqual(module["visual_style"], original["module"]["visual"]["style"])
        self.garden.create("before-edit", id_)

        edited = self.catalog.save_module({"id": id_, "premise": "  城市从未天亮。 ", "era": "近未来",
                                           "technology_and_magic": "", "tendencies": ["静谧", "都市怪谈"],
                                           "visual_style": "霓虹色与墨色"})
        self.assertEqual(edited["world"]["premise"], "城市从未天亮。")
        packaged = self.catalog.export_module(id_)
        saved = packaged["module"]
        self.assertEqual(saved["world"]["technology_and_magic"], "")
        self.assertEqual(saved["world"]["era"], "近未来")
        self.assertEqual(saved["visual"]["style"], "霓虹色与墨色")
        self.assertEqual(saved["narrative"], {**original["module"]["narrative"], "tendencies": ["静谧", "都市怪谈"]})
        self.assertEqual(saved["constraints"], original["module"]["constraints"])
        self.assertEqual(self.catalog.import_module(packaged)["tendencies"], edited["tendencies"])

        self.garden.create("after-edit", id_)
        before = self.garden.store.load(OWNER, "before-edit")
        after = self.garden.store.load(OWNER, "after-edit")
        self.assertEqual(before.locked["mod"]["world"], original["module"]["world"])
        context = json.loads(build_context(after, "open_world")[1]["content"])
        self.assertEqual(context["mod"]["world"], saved["world"])
        self.assertEqual(context["mod"]["narrative"], saved["narrative"])

        package_without_narrative = self.catalog.export_module(id_)
        del package_without_narrative["module"]["narrative"]
        no_narrative = self.catalog.import_module(package_without_narrative)
        self.assertEqual(no_narrative["tendencies"], [])
        self.catalog.save_module({"id": no_narrative["id"], "tendencies": ["幽静"]})
        narrative = self.catalog.export_module(no_narrative["id"])["module"]["narrative"]
        self.assertEqual(narrative, {"tendencies": ["幽静"], "dramatic_tension": None, "negative_event_probability": None})

    def test_module_can_author_opening_place_and_initial_items(self):
        self.garden.create("before", "greenhouse_trial")
        module = self.catalog.copy_module("greenhouse_trial")
        id_ = module["id"]
        self.assertEqual(module["opening_location_id"], "glasshouse")
        self.assertEqual(module["initial_items"][0]["name"], "黄铜铃")
        self.assertEqual(self.catalog.save_module({"id": id_, "opening_location_id": "platform"})["opening_location_id"], "platform")
        module = self.catalog.save_module({"id": id_, "new_opening_location": "候车室"})
        stop = module["opening_location_id"]
        self.assertIn({"id": stop, "name": "候车室"}, module["locations"])
        self.assertEqual(self.catalog.save_module({"id": id_, "new_opening_location": "候车室"})["opening_location_id"], stop)
        items = [{"id": "brass_bell", "name": "黄铜铃", "held": 2, "location_id": None, "quantity": 0},
                 {"id": "opening_ticket", "name": "旧车票", "held": 0, "location_id": stop, "quantity": 3}]
        module = self.catalog.save_module({"id": id_, "initial_items": items})
        self.assertEqual(module["initial_items"], items)
        with self.assertRaisesRegex(ValueError, "数量"):
            self.catalog.save_module({"id": id_, "initial_items": [{**items[0], "held": -1}]})
        self.garden.create("after", id_)
        before = self.garden.store.load(OWNER, "before")
        after = self.garden.store.load(OWNER, "after")
        self.assertEqual(before.state["position"]["player"], "glasshouse")
        self.assertEqual(before.state["inventory"], {})
        self.assertEqual(after.state["position"]["player"], stop)
        self.assertEqual(after.state["item_stock"]["opening_ticket"]["quantity"], 3)
        self.assertEqual(after.state["item_stock"]["opening_ticket"]["location_id"], stop)
        self.assertEqual(self.garden.directory("after")["inventory"], [{"id": "brass_bell", "name": "黄铜铃", "quantity": 2}])
        self.assertEqual(self.garden.directory("after", "opening_ticket")["item_access"]["nearby"], 3)
        self.garden.turn("after", "rp", "take-opening-ticket", after.state["version"],
                         text="行旅人拿起 @[旧车票|opening_ticket]。")
        played = self.garden.store.load(OWNER, "after")
        self.assertEqual(played.state["inventory"], {"brass_bell": 2, "opening_ticket": 1})
        self.assertEqual(played.state["item_stock"]["opening_ticket"]["quantity"], 2)
        restored = self.catalog.import_module(self.catalog.export_module(id_))
        self.assertEqual(restored["opening_location_id"], stop)
        self.assertEqual(restored["initial_items"], items)
        removed = self.catalog.save_module({"id": id_, "initial_items": []})
        self.assertEqual(removed["initial_items"], [])
        self.assertIn("brass_bell", [item["id"] for item in self.catalog.resolve(id_)[0]["items"]])

    def test_location_descriptions_routes_and_deletion_use_locked_module_data(self):
        module = self.catalog.copy_module("greenhouse_trial")
        id_ = module["id"]
        module = self.catalog.save_module({"id": id_, "new_location": "天文台"})
        observatory = next(place["id"] for place in module["locations"] if place["name"] == "天文台")
        description = "三台铜制望远镜朝向能听见潮声的屋顶。"
        cast = module["cast"]
        cast[0]["location_id"] = observatory
        module = self.catalog.save_module({"id": id_, "cast": cast, "location_updates": [
            {"id": "glasshouse", "links": [{"to": "platform", "kind": "pocket"}, {"to": observatory, "kind": "portal"}]},
            {"id": observatory, "description": description, "links": [{"to": "glasshouse", "kind": "portal"}]},
        ], "new_resident": {"name": "守夜人", "location_id": observatory}, "initial_items": [
            {"id": "brass_bell", "name": "黄铜铃", "held": 2, "location_id": observatory, "quantity": 1},
        ]})
        world = self.garden.create("with-route", id_)
        links = next(place["links"] for place in self.garden.directory("with-route")["places"] if place["current"])
        self.assertIn({"to": observatory, "kind": "portal"}, links)
        self.garden.move_player("with-route", world["version"], observatory)
        status = self.garden.store.load(OWNER, "with-route")
        self.assertEqual(status.state["position"]["player"], observatory)
        self.assertEqual(self.garden.directory("with-route", observatory)["identity"], description)
        for task, actor in (("open_world", None), ("open_character", cast[0]["actor_id"])):
            messages = build_context(status, task, actor=actor)
            self.assertEqual(json.loads(messages[1]["content"])["current"]["scene_description"], description)

        bundle = self.catalog.import_module(self.catalog.export_module(id_))
        copy = next(place for place in bundle["location_entries"] if place["id"] == observatory)
        self.assertEqual(copy["description"], description)
        self.assertEqual(copy["links"], [{"to": "glasshouse", "kind": "portal"}])
        self.catalog.save_module({"id": id_, "opening_location_id": observatory})
        module = self.catalog.save_module({"id": id_, "deleted_location_id": observatory})
        self.assertIsNone(module["opening_location_id"])
        self.assertIsNone(module["cast"][0]["location_id"])
        self.assertIsNone(module["residents"][0]["location_id"])
        self.assertEqual(module["items"][0]["held"], 2)
        self.assertIsNone(module["items"][0]["location_id"])
        self.assertFalse(any(link["to"] == observatory for place in module["location_entries"] for link in place["links"]))
        module = self.catalog.save_module({"id": id_, "deleted_item_ids": ["brass_bell"],
                                           "deleted_resident_id": module["residents"][0]["id"]})
        self.assertEqual(module["items"], [])
        self.assertEqual(module["residents"], [])
        self.assertEqual(self.garden.directory("with-route", observatory)["identity"], description)

    def test_copy_replace_and_transfer_module_without_changing_existing_save(self):
        self.garden.create("original", "greenhouse_trial")
        module = self.catalog.copy_module("greenhouse_trial")
        cat_slot = next(slot for slot in module["cast"] if slot["actor_id"] == "ragdoll")
        dog = self.catalog.copy_character(cat_slot["card_id"])
        dog = self.catalog.save_character({"id": dog["id"], "name": "小狗", "species": "犬",
                                          "communication": ["动作", "吠叫"]})
        cat_slot["card_id"] = dog["id"]
        module = self.catalog.save_module({"id": module["id"], "cast": module["cast"], "time_mode": "realistic",
                                           "opening": "小狗趴在温室窗边。"})
        with self.assertRaisesRegex(ValueError, "引用"):
            self.catalog.delete_character(dog["id"])
        bundle = self.catalog.export_module(module["id"])
        imported = self.catalog.import_module(bundle)
        self.assertNotEqual(module["id"], imported["id"])
        self.assertEqual([slot["actor_id"] for slot in module["cast"]], [slot["actor_id"] for slot in imported["cast"]])
        self.assertTrue({slot["card_id"] for slot in module["cast"]}.isdisjoint(
            slot["card_id"] for slot in imported["cast"]))
        resumed = Garden(self.root, self.data)
        new = resumed.create("imported", imported["id"])
        locked = resumed.store.load(OWNER, "imported").locked
        self.assertEqual(new["opening"], "小狗趴在温室窗边。")
        self.assertIn("布偶猫", resumed.status("original")["characters"])
        self.assertEqual(locked["actors"]["ragdoll"]["name"], "小狗")
        self.assertEqual(locked["actors"]["ragdoll"]["life_form"]["communication"], ["动作", "吠叫"])
        self.assertEqual(locked["mod"]["calendar"]["time_mode"], "realistic")
        self.catalog.save_module({"id": module["id"], "cast": []})
        self.assertEqual(resumed.create("no-cast", module["id"])["characters"], [])
        self.catalog.delete_character(dog["id"])
        self.assertIn("小狗", resumed.status("imported")["characters"])

    def test_updates_and_deletes_legacy_persona_after_locking_profile(self):
        old = {"id": "1234abcd" * 4, "name": "青芽", "identity": "园丁", "species": "树灵"}
        personas = self.data / "personas"
        personas.mkdir()
        (personas / f"{old['id']}.json").write_text(json.dumps(old), encoding="utf-8")
        saved = self.catalog.save_persona({"id": old["id"], "gender": "女", "appearance": "蓝色围巾",
                                            "personality": "乐于交谈", "background": "在温室长大",
                                            "nickname": "芽芽", "notes": "仅在自设卡库可见"})
        self.assertEqual(saved["identity"], "园丁")
        self.assertEqual(self.catalog.library()["personas"][0]["notes"], "仅在自设卡库可见")
        self.assertNotIn("notes", self.catalog.personas()[0])
        self.garden.create("garden", "greenhouse_trial", saved["id"])
        self.catalog.delete_persona(saved["id"])
        self.assertEqual(self.catalog.personas(), [])
        locked = self.garden.store.load(OWNER, "garden").locked["player"]
        self.assertEqual((locked["gender"], locked["appearance"], locked["personality_optional"], locked["background"]),
                         ("女", "蓝色围巾", "乐于交谈", "在温室长大"))
        self.assertNotIn("notes", locked)

    def test_shared_cards_can_fill_either_module_role_and_round_trip_without_private_notes(self):
        module = self.catalog.copy_module("greenhouse_trial")
        player = self.catalog.save_character({"name": "石竹", "personality": "好奇", "gender": "女",
                                              "appearance": "蓝色围巾", "background": "修过站台时钟",
                                              "custom_fields": [{"label": " 擅长 ", "value": " 修表 "}],
                                              "notes": "私密幕后备注"})
        actor = self.catalog.save_persona({"name": "冬青", "nickname": "阿青", "species": "树灵",
                                          "custom_fields": [{"label": "常带", "value": "藤蔓钥匙"}],
                                          "notes": "另一份私密幕后备注"})
        actor_ref = "persona-" + actor["id"]
        options = {card["id"]: card for card in self.catalog.library()["card_options"]}
        self.assertEqual((options[player["id"]]["kind"], options[actor_ref]["kind"]), ("npc", "self"))
        with self.assertRaisesRegex(ValueError, "同一张"):
            self.catalog.save_module({"id": module["id"], "cast": [{"card_id": actor_ref}],
                                      "player_card_id": actor_ref})
        saved = self.catalog.save_module({"id": module["id"], "cast": [{"card_id": actor_ref}],
                                          "player_card_id": player["id"]})
        self.assertEqual(saved["player_card_id"], player["id"])
        self.assertEqual(self.catalog.save_module({"id": module["id"], "description": "再访温室"})["player_card_id"],
                         player["id"])
        self.assertEqual(self.catalog.copy_module(module["id"])["player_card_id"], player["id"])
        with self.assertRaisesRegex(ValueError, "引用"):
            self.catalog.delete_character(player["id"])
        with self.assertRaisesRegex(ValueError, "引用"):
            self.catalog.delete_persona(actor["id"])
        with self.assertRaisesRegex(ValueError, "同一张"):
            self.garden.create("duplicate", module["id"], actor["id"])

        self.garden.create("shared", module["id"])
        locked = self.garden.store.load(OWNER, "shared").locked
        actor_id = saved["cast"][0]["actor_id"]
        self.assertEqual(locked["player"]["name"], "石竹")
        self.assertEqual(locked["player"]["custom_fields"], [{"label": "擅长", "value": "修表"}])
        self.assertEqual(locked["actors"][actor_id]["custom_fields"], actor["custom_fields"])
        self.assertEqual(locked["actors"][actor_id]["nickname"], "阿青")
        alternate = self.catalog.save_persona({"name": "燕麦"})
        self.garden.create("override", module["id"], alternate["id"])
        selected = self.garden.store.load(OWNER, "override").locked["player"]
        self.assertEqual((selected["name"], selected["background"], selected["custom_fields"]), ("燕麦", "", []))

        bundle = self.catalog.export_module(module["id"])
        self.assertNotIn("player_card_id", bundle)
        self.assertNotIn("私密幕后备注", json.dumps(bundle, ensure_ascii=False))
        self.assertEqual(bundle["default_player"], locked["player"])
        imported = self.catalog.import_module(bundle)
        self.assertIsNone(imported["player_card_id"])
        self.garden.create("shared-copy", imported["id"])
        copied = self.garden.store.load(OWNER, "shared-copy").locked
        self.assertEqual((copied["player"], copied["actors"]), (locked["player"], locked["actors"]))
        alternate_ref = "persona-" + alternate["id"]
        self.catalog.save_module({"id": module["id"], "player_card_id": alternate_ref})
        self.assertEqual(self.catalog.resolve(module["id"])[2], selected)
        with self.assertRaisesRegex(ValueError, "引用"):
            self.catalog.delete_persona(alternate["id"])
        self.catalog.save_module({"id": module["id"], "player_card_id": None})
        self.catalog.delete_persona(alternate["id"])

    def test_night_routine_runs_without_models_and_explicit_wake_persists(self):
        now = datetime.fromisoformat("2026-12-09T23:10:00+08:00")
        module = self.catalog.copy_module("greenhouse_trial")
        self.catalog.save_module({"id": module["id"], "time_mode": "realistic"})
        with patch("garden_web.game.utc", return_value=now):
            self.garden.create("night", module["id"])
        models = self.garden.models
        with patch.object(models, "call", wraps=models.call) as call:
            self.assertEqual(self.garden.run_due(now + timedelta(seconds=1)), ["night"])
            self.assertEqual(self.garden.run_due(now + timedelta(seconds=2)), [])
            call.assert_not_called()
        night = self.garden.store.load(OWNER, "night")
        self.assertEqual(night.routine_of("daughter")["phase"], "sleep")
        self.assertEqual(sum(row["command"].startswith("routine-") for row in night.events), 2)
        ignored = self.garden.turn("night", "rp", "let-sleep", night.state["version"],
                                   text="行旅人没有叫醒女儿。", current=now + timedelta(seconds=3))
        self.assertEqual(ignored["history"][-1]["speaker_id"], "player")
        woke = self.garden.turn("night", "rp", "wake-daughter", ignored["version"],
                                text="行旅人轻轻叫醒女儿。", current=now + timedelta(seconds=4))
        self.assertEqual(woke["history"][-1]["speaker_id"], "daughter")
        resumed = self.garden.store.load(OWNER, "night")
        self.assertIsNone(resumed.routine_of("daughter"))
        self.assertEqual(resumed.routine_of("ragdoll")["phase"], "sleep")

    def test_v3_reexport_preserves_metadata_and_round_trips_authored_fields(self):
        source = {"spec": "chara_card_v3", "spec_version": "3.0", "data": {
            "name": "阿苔", "nickname": "苔苔", "description": "在温室长大", "personality": "乐于交谈",
            "alternate_greetings": ["你好呀"], "system_prompt": "第三方提示", "creator_notes": "第三方作者说明",
            "extensions": {"example": True, "garden": {"version": "1.0", "player_address": "小苗"}},
        }}
        card = self.catalog.import_character(source)
        self.assertNotIn("system_prompt", card["template"])
        self.assertEqual((card["nickname"], card["player_address"]), ("苔苔", "小苗"))
        self.catalog.save_character({"id": card["id"], "name": "青苔", "appearance": "蓝色围巾",
                                     "species": "树灵", "gender": "女", "communication": ["动作"],
                                     "nickname": "阿青", "player_address": "小芽", "player_calls_character": "苔姐姐",
                                     "player_relationship": "以前一起读书", "custom_fields": [{"label": "习惯", "value": "晒月亮"}],
                                     "notes": "仅在角色卡库可见"})
        exported = self.catalog.export_character(card["id"])
        data = exported["data"]
        self.assertEqual(data["name"], "青苔")
        self.assertEqual(data["nickname"], "阿青")
        for key in ("alternate_greetings", "system_prompt", "creator_notes"):
            self.assertEqual(data[key], source["data"][key])
        self.assertIs(data["extensions"]["example"], True)
        self.assertNotIn("notes", data["extensions"]["garden"])
        reimported = self.catalog.import_character(exported)
        self.assertEqual((reimported["appearance"], reimported["background"], reimported["species"], reimported["gender"]),
                         ("蓝色围巾", "在温室长大", "树灵", "女"))
        self.assertEqual((reimported["nickname"], reimported["player_address"], reimported["player_calls_character"],
                          reimported["notes"]), ("阿青", "小芽", "苔姐姐", ""))
        self.assertEqual(reimported["player_relationship"], "以前一起读书")
        self.assertEqual(reimported["custom_fields"], [{"label": "习惯", "value": "晒月亮"}])
        self.assertEqual(reimported["template"]["life_form"]["communication"], ["动作"])

    def test_private_character_notes_stay_out_of_saves_and_module_bundles(self):
        note = "仅本人查看的角色备注"
        module = self.catalog.copy_module("greenhouse_trial")
        role = self.catalog.save_character({"name": "青苔", "personality": "温吞", "notes": note})
        self.catalog.save_module({"id": module["id"], "cast": [{"card_id": role["id"]}]})
        self.garden.create("with-role", module["id"])
        actor = next(iter(self.garden.store.load(OWNER, "with-role").locked["actors"].values()))
        self.assertNotIn("notes", actor)
        stored = next(card for card in self.catalog.library()["characters"] if card["id"] == role["id"])
        self.assertEqual(stored["notes"], note)
        bundle = self.catalog.export_module(module["id"])
        self.assertNotIn(note, json.dumps(bundle, ensure_ascii=False))

        card = bundle["cards"][role["id"]]
        card["notes"] = card["template"]["notes"] = bundle["default_player"]["notes"] = note
        card["ccv3"] = {"name": "青苔", "extensions": {"garden": {"notes": note}}}
        reimported = self.catalog.import_module(bundle)
        self.assertNotIn(note, json.dumps(self.catalog.export_module(reimported["id"]), ensure_ascii=False))

    def test_soundsea_v3_round_trip_keeps_private_data_out_of_play_and_module_exports(self):
        document = json.loads((self.root / "templates" / "character_card_v3.json").read_text(encoding="utf-8"))
        self.assertEqual(document["data"]["name"], "鎧塚霙")
        extensions = document["data"]["extensions"]
        private = {"nsfw": {"entries": ["  source-only-example  ", "", None]}, "custom": []}
        extensions["soundsea"]["private"] = private
        card = self.catalog.import_character(document)
        self.assertTrue(card["private_exchange"])
        self.assertEqual(card["intimacy_response"], extensions["garden"]["intimacy_response"])
        self.assertNotIn("source-only-example", json.dumps(self.catalog.library()))
        reaction = "雨天會先問對方要不要共撐一把傘。"
        self.catalog.save_character({"id": card["id"], "intimacy_response": reaction})
        exported = self.catalog.export_character(card["id"])
        self.assertEqual(exported["data"]["extensions"]["soundsea"], extensions["soundsea"])
        self.assertEqual(exported["data"]["extensions"]["garden"]["intimacy_response"], reaction)
        imported_again = self.catalog.import_character(exported)
        self.assertEqual(imported_again["intimacy_response"], reaction)

        module = self.catalog.copy_module("greenhouse_trial")
        self.catalog.save_module({"id": module["id"],
                                  "cast": [{"card_id": card["id"], "actor_id": "mizore", "location_id": "glasshouse"}]})
        self.garden.create("soundsea", module["id"])
        replay = self.garden.store.load(OWNER, "soundsea")
        self.assertNotIn("source-only-example", json.dumps(replay.locked))
        messages = build_context(replay, "open_character", actor="mizore")
        self.assertEqual(json.loads(messages[1]["content"])["actor"]["intimacy_response"], reaction)
        bundle = self.catalog.export_module(module["id"])
        bundled_card = bundle["cards"][card["id"]]
        self.assertNotIn("soundsea", bundled_card["ccv3"]["extensions"])
        self.assertEqual(bundled_card["ccv3"]["first_mes"], document["data"]["first_mes"])
        self.assertEqual(bundle["cards"][card["id"]]["template"]["intimacy_response"], reaction)
        self.assertNotIn("source-only-example", json.dumps(bundle))

        for value in (None, "", [], {}):
            extensions["soundsea"]["private"] = value
            new_card = self.catalog.import_character(document)
            data = self.catalog.export_character(new_card["id"])["data"]
            self.assertEqual(data["extensions"]["soundsea"]["private"], value)
        del extensions["soundsea"]["private"]
        new_card = self.catalog.import_character(document)
        data = self.catalog.export_character(new_card["id"])["data"]
        self.assertNotIn("private", data["extensions"]["soundsea"])
