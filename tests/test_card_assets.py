import base64
import json
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from urllib.parse import urlencode

from PIL import Image

from garden_web.__main__ import LocalServer
from garden_web.game import Garden, OWNER


def image_bytes(format_, size=(2, 3)):
    stream = BytesIO()
    Image.new("RGB", size, "red").save(stream, format=format_)
    return stream.getvalue()


def image_fields(kind, card, raw, **options):
    return {"kind": kind, "card": card, "role": "reference", "filename": "参考图.png",
            "data": base64.b64encode(raw).decode("ascii"), **options}


class CardAssetsTests(TestCase):
    def setUp(self):
        self.root = Path.cwd()
        self.data = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        self.garden = Garden(self.root, self.data)
        self.catalog = self.garden.catalog

    def test_validate_content_and_detect_mime_from_bytes(self):
        card = self.catalog.save_persona({"name": "小芽"})
        for format_, mime in (("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp"), ("GIF", "image/gif")):
            with self.subTest(format=format_):
                raw = image_bytes(format_)
                asset = self.catalog.upload_asset(image_fields("self", card["id"], raw))["assets"][-1]
                self.assertEqual(asset["mime"], mime)
                self.assertEqual(asset["filename"], "参考图.png")
                self.assertEqual((asset["width"], asset["height"], asset["size"]), (2, 3, len(raw)))
                self.assertEqual(self.catalog.read_asset("self", card["id"], asset["id"]), (raw, mime))
        for raw in (b'<svg xmlns="http://www.w3.org/2000/svg"/>', image_bytes("PNG")[:25], image_bytes("PNG", (8193, 1))):
            with self.subTest(raw=raw[:20]), self.assertRaises(ValueError):
                self.catalog.upload_asset(image_fields("self", card["id"], raw))
        self.assertEqual(len(self.catalog.library()["personas"][0]["assets"]), 4)

    def test_persists_across_restart_and_copy_starts_with_independent_assets(self):
        world_id = "unaffected-save"
        self.garden.create(world_id, "greenhouse_trial")
        locked = self.garden.store.load(OWNER, world_id).locked
        card = next(row for row in self.catalog.library()["characters"] if row["builtin"])
        raw = image_bytes("PNG")
        added = self.catalog.upload_asset(image_fields("npc", card["id"], raw, role="portrait"))["assets"][0]
        copied = self.catalog.copy_character(card["id"])
        self.assertEqual(copied["assets"], [])
        self.assertNotIn("assets", self.catalog.resolve("greenhouse_trial")[1][0])
        self.assertNotIn(added["id"], json.dumps(self.catalog.export_module("greenhouse_trial")))
        self.assertNotIn(added["id"], json.dumps(self.catalog.export_character(card["id"])))
        restarted = Garden(self.root, self.data)
        self.assertEqual(restarted.catalog.read_asset("npc", card["id"], added["id"]), (raw, "image/png"))
        self.assertEqual(restarted.store.load(OWNER, world_id).locked, locked)
        detached = restarted.catalog.delete_asset({"kind": "npc", "card": card["id"], "asset": added["id"]})
        self.assertEqual(detached["assets"], [])
        local = restarted.catalog.upload_asset(image_fields("npc", copied["id"], raw))["assets"][0]
        restarted.catalog.delete_character(copied["id"])
        self.assertNotIn(("npc", copied["id"]), restarted.catalog.assets.groups())
        self.assertNotIn(local["id"], json.dumps(restarted.catalog.library()))

    def test_owner_http_routes_and_card_scope(self):
        server = self.enterContext(LocalServer(0, self.garden))
        port = server.server_address[1]
        server.access.set_password("synthetic card asset test password")
        thread = Thread(target=lambda: server.serve_forever(poll_interval=0.025), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        def request(path, payload=None, cookie=None):
            conn = HTTPConnection("127.0.0.1", port, timeout=3)
            headers = {"Origin": f"http://127.0.0.1:{port}", "X-Garden-Token": server.token}
            if cookie:
                headers["Cookie"] = cookie
            if payload is not None:
                headers["Content-Type"] = "application/json"
            try:
                conn.request("GET" if payload is None else "POST", path,
                             None if payload is None else json.dumps(payload), headers)
                response = conn.getresponse()
                return response.status, response.read(), dict(response.getheaders())
            finally:
                conn.close()

        first = self.catalog.save_persona({"name": "第一张"})
        second = self.catalog.save_persona({"name": "第二张"})
        raw = image_bytes("WEBP")
        payload = image_fields("self", first["id"], raw)
        self.assertEqual(request("/api/card-asset-upload", payload)[0], 401)
        login = request("/api/login", {"password": "synthetic card asset test password"})
        self.assertEqual(login[0], 200)
        cookie = login[2]["Set-Cookie"].split(";", 1)[0]
        status, body, _ = request("/api/card-asset-upload", payload, cookie)
        self.assertEqual(status, 200, body)
        asset = json.loads(body)["assets"][0]["id"]
        path = "/api/card-asset?"
        params = {"kind": "self", "card": first["id"], "asset": asset}
        self.assertEqual(request(path + urlencode(params))[0], 401)
        self.assertEqual(request(path + urlencode({**params, "card": second["id"]}), cookie=cookie)[0], 404)
        self.assertEqual(request("/api/card-asset-delete", {**params, "card": second["id"]}, cookie)[0], 404)
        status, content, headers = request(path + urlencode(params), cookie=cookie)
        self.assertEqual((status, content), (200, raw))
        self.assertIn("image/webp", headers["Content-Type"])
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(request("/api/card-asset-delete", params, cookie)[0], 200)
        self.assertEqual(request(path + urlencode(params), cookie=cookie)[0], 404)
