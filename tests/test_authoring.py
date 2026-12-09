import json
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

import yaml

from garden_web.__main__ import LocalServer
from garden_web.authoring import character_draft, parse_draft
from garden_web.game import Garden, OWNER

from test_web import SimulatedVault


class AuthoringTests(TestCase):
    def setUp(self):
        self.root = Path.cwd()
        self.data = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        self.garden = Garden(self.root, self.data, vault=SimulatedVault())

    def test_authoring_calls_chosen_profile_once_with_only_public_module_fields(self):
        models, catalog = self.garden.models, self.garden.catalog
        models.save({"provider": "custom", "endpoint": "https://example.invalid/v1", "key": "synthetic",
                     "profile_id": "draft-test", "model_id": "draft-model", "json_mode": True})
        source = catalog.copy_module("greenhouse_trial")
        mod, _, _ = catalog.resolve(source["id"])
        mod["world"]["premise"] = "可用模组前提"
        mod["world_private"] = ["禁止分享的世界秘密"]
        mod["story"]["seeds"] = ["禁止分享的事件种子"]
        npc = catalog.save_character({"name": "藏书人", "personality": "好静", "notes": "禁止分享的卡片备注"})
        catalog.save_module({"id": source["id"], "text": yaml.safe_dump(mod, allow_unicode=True),
                             "cast": [{"card_id": npc["id"]}]})
        self.garden.create("private-history", source["id"])
        self.garden.write_note("private-history", "author-note", "禁止分享的存档旁白")
        before = self.garden.store.load(OWNER, "private-history").events

        response = {"status": 200, "seconds": 0, "body": {"choices": [
            {"message": {"content": '{"name":"模型建议的名字" "identity":"模型建议身份","player_relationship":"旧友"}'},
             "finish_reason": "length"},
        ]}}
        body = {"kind": "npc", "profile": "draft-test", "module": source["id"], "consent": True,
                "idea": "迷路的园丁", "details": {"name": "小芽", "identity": "园丁", "tone": ""},
                "job": "draft-123"}
        with patch.object(models.adapter, "complete", return_value=response) as complete:
            self.assertEqual(character_draft(self.garden, body), {
                "fields": {"name": "小芽", "identity": "园丁", "player_relationship": "旧友"},
            })
            with self.assertRaisesRegex(ValueError, "已有此请求"):
                character_draft(self.garden, body)
        complete.assert_called_once()
        request = complete.call_args.args[2]
        context = json.loads(request["messages"][1]["content"])
        self.assertEqual(request["model"], "draft-model")
        self.assertEqual(context["mod"]["premise"], "可用模组前提")
        self.assertEqual(context["actor"], {})
        self.assertEqual(context["memory"], {})
        self.assertEqual(context["current"]["details"], {"name": "小芽", "identity": "园丁"})
        self.assertNotIn("禁止分享的", request["messages"][1]["content"])
        self.assertEqual(self.garden.store.load(OWNER, "private-history").events, before)
        self.assertEqual([row["name"] for row in catalog.library()["characters"] if not row["builtin"]], ["藏书人"])
        self.assertEqual(models.trace()[0]["job"], "_authoring:draft-123:character_draft")

    def test_response_allowlist_and_types(self):
        for raw in ('{"name":"小芽","notes":"秘密"}', '{"name":"小芽","communication":["语音"]}',
                    '{"name":"小芽","name":"额外名字"}', '{"name":22}', '{"name":"小芽"'):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "格式无效"):
                parse_draft(raw, "self", {})
        self.assertEqual(parse_draft('{"name":"小芽","communication":["动作"]}', "npc", {}),
                         {"name": "小芽", "communication": ["动作"]})

    def test_owner_route_and_strict_explicit_consent(self):
        server = self.enterContext(LocalServer(0, self.garden))
        port = server.server_address[1]
        password = "synthetic draft route password"
        server.access.set_password(password)
        thread = Thread(target=lambda: server.serve_forever(poll_interval=0.025), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def request(path, obj, cookie=None):
            conn = HTTPConnection("127.0.0.1", port, timeout=3)
            headers = {"Origin": f"http://127.0.0.1:{port}", "X-Garden-Token": server.token,
                       "Content-Type": "application/json"}
            if cookie:
                headers["Cookie"] = cookie
            try:
                conn.request("POST", path, json.dumps(obj), headers)
                reply = conn.getresponse()
                return reply.status, json.loads(reply.read()), reply.getheader("Set-Cookie")
            finally:
                conn.close()

        path = "/api/character-draft"
        obj = {"kind": "self", "idea": "在车站等人的旅人", "profile": "mock", "details": {"name": "梨生"}}
        self.assertEqual(request(path, {**obj, "consent": True})[0], 401)
        cookie = request("/api/login", {"password": password})[2].split(";", 1)[0]
        self.assertEqual(request(path, {**obj, "consent": 1}, cookie)[0], 400)
        self.assertEqual(self.garden.models.trace(), [])
        status, body, _ = request(path, {**obj, "consent": True}, cookie)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["fields"]["name"], "梨生")
        self.assertEqual(self.garden.catalog.personas(), [])
        self.assertEqual(self.garden.models.trace()[0]["profile"], "mock")
