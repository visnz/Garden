"""The local Garden console and an isolated loopback invitation listener."""

import argparse
import base64
import binascii
import hmac
import json
import os
import sqlite3
from getpass import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty
from secrets import token_urlsafe
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from garden_engine.backup import LIMIT, pack_save
from garden_engine.store import NotFound, validate_scope

from .access import INVITE_SECONDS, REACTIONS, SESSION_SECONDS, Access, LoginRequired, TooFrequent, cookie_value, session_digest
from .authoring import MAX_DRAFT_BODY, character_draft
from .card_assets import MAX_UPLOAD_BODY
from .catalog import MAX_CATALOG_BODY
from .game import JOB_ID, OWNER, Garden
from .runtime import atomic_text, utc


PACKAGE = Path(__file__).resolve().parent
ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"), "/message.mjs": ("message.mjs", "text/javascript")}
MAX_BODY = LIMIT * 4 // 3 + 16384
LOG_READS = {"init", "history", "export", "screenplay", "draft", "models"}
LOG_POLLING = {"save", "trace", "directory", "reactions", "guest"}
CATALOG_WRITES = {"personas", "persona-delete", "character-cards", "character-copy", "character-delete",
                  "character-import", "character-export", "modules", "module-copy", "module-delete",
                  "module-import", "module-export", "card-asset-upload", "card-asset-delete", "character-draft"}
LOG_WRITES = {"login", "logout", "reaction", "join", "shutdown", "share", "invitation", "models", "model-catalog",
              "check", "default-model", "draft", "display", "create", "ooc", "queue-rp", "discard-rp", "record-failed-rp",
              "write-note", "remove-note", "move-player", "turn", "lifecycle", "narration", "routes", "background", "restore",
              "image-settings", "illustration", "npc-card", "delete-world", *CATALOG_WRITES}
LOG_WORLD_WRITES = {"create", "share", "ooc", "queue-rp", "discard-rp", "record-failed-rp", "write-note",
                    "remove-note", "move-player", "turn", "lifecycle", "narration", "routes", "background", "restore", "illustration",
                    "npc-card", "delete-world"}


class StalePageToken(PermissionError):
    pass


class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, handler, slots):
        self.request_slots = BoundedSemaphore(slots)
        super().__init__(("127.0.0.1", port), handler)

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(8)
        return request, address

    def process_request(self, request, client_address):
        if not self.request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.request_slots.release()

class LocalServer(BoundedServer):
    daemon_threads = False

    def __init__(self, port, garden, public_url=None):
        self.garden = garden
        self.assets = {route: ((PACKAGE / "static" / file).read_bytes(), mime)
                       for route, (file, mime) in ASSETS.items()}
        self.token = token_urlsafe(24)
        self.control_token = token_urlsafe(32)
        self.access = Access(garden.data)
        self.stopping = Event()
        self.guest_lock = Lock()
        self.guest_snapshot = (None, 0, None)
        self.invite_lock = Lock()
        self.invite_server = None
        if public_url is None:
            self.public_url = None
            self.public_host = None
            self.public_tls = False
        else:
            parsed = urlsplit(public_url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError("--public-url 需要形如 https://域名 的完整地址")
            self.public_url = f"{parsed.scheme}://{parsed.netloc}"
            self.public_host = parsed.netloc
            self.public_tls = parsed.scheme == "https"
        super().__init__(port, Handler, 24)
        self.cookie = f"garden_owner_{self.server_address[1]}"

    def ensure_invite_server(self, port=0):
        if self.invite_server is not None:
            return self.invite_server
        listener = InviteServer(self, port)
        try:
            Thread(target=listener.serve_forever, name="garden-invites", daemon=True).start()
        except RuntimeError:
            listener.server_close()
            raise
        self.invite_server = listener
        return listener

    def control_file(self):
        return self.garden.data / f"control-{self.server_address[1]}.token"

    def guest_directory(self):
        entries = []
        with self.access.lock:
            for world, publication in sorted(self.access.publications.items()):
                name = publication.get("name")
                if name is None:
                    try:
                        name = self.garden.guest_view(world)["name"]
                    except NotFound:
                        continue
                entries.append({"world": world, "name": name})
        return {"worlds": entries}

    def guest(self, world=None):
        with self.guest_lock:
            shared = self.access.publication(world)
            if shared is None:
                if world is not None:
                    raise NotFound()
                self.guest_snapshot = (None, 0, None)
                return {"world": None, "view": None, "reactions": REACTIONS, "timezone": self.garden.display_timezone}
            view, deadline, snapshot = self.guest_snapshot
            if view != shared["view"] or monotonic() >= deadline:
                snapshot = self.garden.guest_view(shared["world"])
                if self.access.publication(world) != shared:
                    if world is not None:
                        raise NotFound()
                    self.guest_snapshot = (None, 0, None)
                    return {"world": None, "view": None, "reactions": REACTIONS, "timezone": self.garden.display_timezone}
                self.guest_snapshot = (shared["view"], monotonic() + 2, snapshot)
            return {"world": snapshot, "view": shared["view"], "reactions": REACTIONS,
                    "timezone": self.garden.display_timezone}

    def issue_invitation(self):
        with self.invite_lock:
            if self.stopping.is_set():
                raise ValueError("Garden 正在停止")
            token = self.access.issue_invite()
            try:
                self.ensure_invite_server()
            except (OSError, RuntimeError) as exc:
                self.access.revoke_invite()
                raise ValueError("无法启动本机邀请入口") from exc
            base = self.public_url or f"http://127.0.0.1:{self.invite_server.server_address[1]}"
            return {"url": f"{base}/#invite={token}", "expires_in": INVITE_SECONDS}

    def server_close(self):
        with self.invite_lock:
            if self.invite_server is not None:
                self.invite_server.shutdown()
                self.invite_server.server_close()
                self.invite_server = None
        super().server_close()

    def scheduler(self):
        while not self.stopping.wait(2):
            try:
                self.garden.run_pending()
            except (ValueError, OSError, sqlite3.Error) as error:
                self.garden.diagnostics.write("service", "scheduler", "error", exception=type(error).__name__)
                continue

    def autonomy(self):
        while not self.stopping.wait(20):
            try:
                self.garden.run_due()
            except (ValueError, OSError, sqlite3.Error) as error:
                self.garden.diagnostics.write("service", "autonomy", "error", exception=type(error).__name__)
                continue

    def close_service(self):
        self.stopping.set()
        Thread(target=self.shutdown, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    server_version = "GardenLocal"

    def log_message(self, *_):
        pass

    def send(self, status, body, content_type, *, download=None, cookie=None):
        self.record_request(status)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionError, OSError):
            pass

    def reply(self, status, body, *, cookie=None):
        self.send(status, json.dumps(body, ensure_ascii=False).encode(), "application/json; charset=utf-8",
                  cookie=cookie)

    def owner_token(self):
        return cookie_value(self.headers, self.server.cookie)

    def is_owner(self):
        return self.server.access.authenticated(self.owner_token())

    def require_owner(self):
        if not self.is_owner():
            raise LoginRequired("请先登录玩家模式")

    def session_cookie(self, token="", max_age=0):
        cookie = f"{self.server.cookie}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"
        if getattr(self.server, "public_tls", False) and self.headers.get("X-Forwarded-Proto") == "https":
            cookie += "; Secure"
        return cookie

    def host(self):
        value = self.headers.get("Host", "")
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        public = getattr(self.server, "public_host", None)
        if public:
            allowed.add(public)
        if value not in allowed:
            raise PermissionError("服务仅接受已配置的地址")
        return value

    def origin_allowed(self, host):
        return self.headers.get("Origin") in (f"http://{host}", f"https://{host}")

    def verify_request(self):
        host = self.host()
        control = urlsplit(self.path).path == "/api/shutdown"
        header = "X-Garden-Control" if control else "X-Garden-Token"
        expected = self.server.control_token if control else self.server.token
        given = self.headers.get(header, "").encode()
        if not self.origin_allowed(host):
            raise PermissionError("请求需要来自当前 Garden 页面")
        if not hmac.compare_digest(given, expected.encode()):
            if not control:
                raise StalePageToken()
            raise PermissionError("服务控制令牌无效")

    def read_body(self, limit=MAX_BODY):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("请求需要 JSON")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("请求长度无效") from exc
        if not 0 < size <= limit:
            raise ValueError("请求为空或超过大小限制")
        value = json.loads(self.rfile.read(size))
        if type(value) is not dict:
            raise ValueError("请求需要对象")
        return value

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)

    def post(self, path):
        self.verify_request()
        anonymous = {"/api/login", "/api/reaction", "/api/shutdown"}
        if path not in anonymous and not self.is_owner():
            self.drain_small_body()
            raise LoginRequired("请先登录玩家模式")
        scope = path.removeprefix("/api/")
        limit = MAX_CATALOG_BODY if scope in CATALOG_WRITES else MAX_BODY
        if scope == "card-asset-upload":
            limit = MAX_UPLOAD_BODY
        elif scope == "character-draft":
            limit = MAX_DRAFT_BODY
        obj = self.read_body(4096 if path in anonymous else limit)
        if scope in LOG_WORLD_WRITES:
            self.request_scope(obj)
        return self.actions(path, obj)

    def request_scope(self, values):
        world = values.get("world")
        if world is not None:
            try:
                validate_scope(OWNER, world)
            except ValueError:
                pass
            else:
                self.request_fields["world"] = world
        job = values.get("job")
        if isinstance(job, str) and JOB_ID.fullmatch(job):
            self.request_fields["job"] = job

    def drain_small_body(self):
        # Drain small rejected POSTs so Windows can deliver the HTTP response before closing.
        try:
            self.read_body(4096)
        except (ValueError, OSError):
            pass

    def dispatch(self, mutation):
        self.request_started = monotonic()
        self.request_path = ""
        self.request_fields = {}
        try:
            self.host()
            url = urlsplit(self.path)
            path = url.path
            self.request_path = path
            if mutation:
                result = self.post(path)
            else:
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                if path in {"/api/save", "/api/history", "/api/directory", "/api/trace", "/api/export"}:
                    self.request_scope(query)
                result = self.query(path, query)
            if result is not None:
                self.reply(200, result)
        except LoginRequired as exc:
            self.reply(401, {"error": str(exc)})
        except TooFrequent as exc:
            self.reply(429, {"error": str(exc)})
        except StalePageToken:
            self.drain_small_body()
            self.reply(403, {"error": "页面的会话校验已更新，请重试。", "code": "stale_token"})
        except PermissionError:
            self.reply(403, {"error": "此请求未通过本机访问校验"})
        except NotFound:
            self.reply(404, {"error": "指定存档或页面不存在"})
        except (ValueError, binascii.Error, RecursionError) as exc:
            if isinstance(exc, (json.JSONDecodeError, UnicodeError, RecursionError)):
                self.reply(400, {"error": "请求内容无法解析"})
            else:
                self.reply(400, {"error": str(exc)})
        except (OSError, TypeError, KeyError, sqlite3.Error):
            self.reply(400, {"error": "请求字段或本地存储无效"})

    def record_request(self, status):
        path = self.request_path
        action = path.removeprefix("/api/")
        if ((self.command == "POST" and action in LOG_WRITES) or
                (self.command == "GET" and (action in LOG_READS or action in LOG_POLLING and status >= 400))):
            console = getattr(self.server, "console", self.server)
            console.garden.diagnostics.write("http", f"{self.command} {path}", "ok" if status < 400 else "error",
                                             http_status=status, seconds=round(monotonic() - self.request_started, 3),
                                             **self.request_fields)

    def asset(self, path):
        data, mime = self.server.assets[path]
        self.send(200, data, mime + "; charset=utf-8")

    def query(self, path, query):
        garden = self.server.garden
        if path in ASSETS:
            return self.asset(path)
        if path == "/health":
            return {"status": "ready", "service": "garden-local", "pid": os.getpid(), "owner_access": True}
        if path == "/api/init":
            owner = self.is_owner()
            access = self.server.access
            result = {"token": self.server.token, "owner": owner, "configured": access.password.is_file(),
                      "timezone": garden.display_timezone}
            if owner:
                with access.lock:
                    shared = access.shared
                    result.update(shared=shared["world"] if shared else None, public_worlds=sorted(access.publications),
                                  invite_seconds=access.invite_status())
                result.update(worlds=garden.worlds(), demos=garden.demos(), personas=garden.personas())
            return result
        if path == "/api/guest":
            return self.server.guest(query.get("world"))
        if path == "/api/guest-worlds":
            return self.server.guest_directory()
        self.require_owner()
        if path == "/api/server-log":
            log = garden.server_log()
            if query.get("download") == "1":
                name = "garden-diagnostics-" + utc().strftime("%Y%m%d-%H%M%SZ") + ".json"
                self.send(200, json.dumps(log, ensure_ascii=False, indent=2).encode("utf-8"),
                          "application/json; charset=utf-8", download=name)
                return None
            return log
        if path == "/api/reactions":
            return self.reaction_stream()
        if path == "/api/models":
            return garden.models.public()
        if path == "/api/image-settings":
            return garden.illustrations.settings()
        if path == "/api/draft":
            return garden.draft_view(query.get("kind"))
        if path == "/api/library":
            return garden.catalog.library()
        if path == "/api/card-asset":
            content, mime = garden.catalog.read_asset(query.get("kind"), query.get("card"), query.get("asset"))
            self.send(200, content, mime)
            return None
        world = query.get("world")
        if path == "/api/save":
            return garden.status(world)
        if path == "/api/history":
            return garden.history(world, query.get("before"))
        if path == "/api/directory":
            return garden.directory(world, query.get("entry"))
        if path == "/api/illustration":
            target = garden.illustration_entry(world, query.get("entry"))
            if not target.is_file():
                raise NotFound("尚未生成插画")
            self.send(200, target.read_bytes(), "image/webp")
            return None
        if path == "/api/trace":
            return garden.trace(world)
        if path == "/api/export":
            validate_scope(OWNER, world)
            data, _ = pack_save(garden.store, OWNER, world)
            self.send(200, data, "application/zip", download=world + ".garden.zip")
            return None
        if path == "/api/screenplay":
            validate_scope(OWNER, world)
            text = garden.screenplay(world, omniscient=query.get("full") == "1")
            self.send(200, text.encode("utf-8"), "text/markdown; charset=utf-8",
                      download=world + ".screenplay.md")
            return None
        raise NotFound()

    def reaction_stream(self):
        access = self.server.access
        if self.headers.get("Origin") is not None and not self.origin_allowed(self.host()):
            raise PermissionError()
        token = self.owner_token()
        listener = access.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b": ready\n\n")
            self.wfile.flush()
            while not self.server.stopping.is_set() and access.authenticated(token):
                try:
                    emoji = listener.get(timeout=5)
                except Empty:
                    self.wfile.write(b": ready\n\n")
                else:
                    if not access.authenticated(token):
                        break
                    data = json.dumps({"emoji": emoji}, ensure_ascii=False)
                    self.wfile.write(f"event: reaction\ndata: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (ConnectionError, OSError):
            pass
        finally:
            access.unsubscribe(listener)

    def actions(self, path, obj):
        garden = self.server.garden
        if path == "/api/shutdown":
            self.server.close_service()
            return {"stopping": True}
        access = self.server.access
        if path == "/api/login":
            token = access.login(obj.get("password"))
            access.logout(self.owner_token())
            self.reply(200, {"ok": True}, cookie=self.session_cookie(token, SESSION_SECONDS))
            return None
        if path == "/api/logout":
            access.logout(self.owner_token())
            self.reply(200, {"ok": True}, cookie=self.session_cookie())
            return None
        if path == "/api/reaction":
            access.react(obj.get("view"), obj.get("emoji"))
            return {"ok": True}
        if path == "/api/share":
            world = obj.get("world")
            public = obj.get("public")
            if "public" in obj and (type(public) is not bool or world is None):
                raise ValueError("请选择存档及公开状态")
            name = None
            if world is not None:
                validate_scope(OWNER, world)
                replay = garden.store.load(OWNER, world)
                name = replay.locked["mod"]["manifest"]["name"]
            return access.share(world, public=public, name=name)
        if path == "/api/invitation":
            if obj.get("enabled") is True:
                return self.server.issue_invitation()
            if obj.get("enabled") is False:
                access.revoke_invite()
                return {"expires_in": 0}
            raise ValueError("请选择生成或撤销邀请")
        if path == "/api/models":
            return garden.models.save(obj, owner_session=session_digest(self.owner_token()))
        if path == "/api/proxy":
            return garden.models.set_proxy(obj.get("proxy_url"))
        if path == "/api/default-model":
            return garden.models.set_default_profile(obj.get("profile"))
        if path == "/api/image-settings":
            return garden.illustrations.configure(obj)
        if path == "/api/model-catalog":
            return {"models": garden.models.catalog(obj)}
        if path == "/api/check":
            return garden.models.check(obj.get("profile", "mock"), draft=obj.get("draft"),
                                       consent=obj.get("consent") is True, owner_session=session_digest(self.owner_token()))
        if path == "/api/draft":
            return garden.save_draft(obj.get("kind"), obj.get("text"), obj.get("public_profile"))
        if path.removeprefix("/api/") in CATALOG_WRITES:
            return self.catalog_action(path, obj)
        if path == "/api/display":
            return garden.set_display_timezone(obj.get("timezone"))
        world = obj.get("world")
        validate_scope(OWNER, world)
        if path == "/api/illustration":
            entry = obj.get("entry")
            garden.illustration_entry(world, entry)
            return garden.illustrations.generate(world, entry, obj.get("prompt"), consent=obj.get("consent") is True)
        if path == "/api/create":
            return garden.create(world, obj.get("source"), obj.get("persona"), obj.get("adaptation"))
        if path == "/api/ooc":
            return garden.ooc(world, obj.get("text"), consent=obj.get("consent") is True,
                              reply_to=obj.get("reply_to"), prose=obj.get("prose") is True)
        if path == "/api/npc-card":
            return garden.decide_npc(world, obj.get("candidate"), obj.get("approved"))
        if path == "/api/queue-rp":
            return garden.enqueue_rp(world, obj.get("job"), obj.get("text"),
                                     consent=obj.get("consent") is True, routes=obj.get("routes"), separate=obj.get("separate") is True)
        if path == "/api/discard-rp":
            return garden.discard_rp(world, obj.get("job"))
        if path == "/api/record-failed-rp":
            return garden.record_failed_rp(world, obj.get("job"))
        if path == "/api/write-note":
            return garden.write_note(world, obj.get("job"), obj.get("text"), obj.get("after"))
        if path == "/api/remove-note":
            return garden.remove_note(world, obj.get("target"))
        if path == "/api/move-player":
            return garden.move_player(world, obj.get("version"), obj.get("target"))
        if path == "/api/turn":
            if obj.get("kind") not in ("rp", "advance"):
                raise ValueError("此接口仅接受 RP 和手动推进")
            return garden.turn(world, obj["kind"], obj.get("job"), obj.get("version"),
                               text=obj.get("text"), minutes=obj.get("minutes"), consent=obj.get("consent") is True,
                               sent_at=utc() if obj["kind"] == "rp" else None)
        if path == "/api/lifecycle":
            return garden.lifecycle(world, obj.get("status"), obj.get("version"))
        if path == "/api/delete-world":
            with access.lock:
                if world in access.publications:
                    raise ValueError("请先停止公开这个存档")
            return {"worlds": garden.delete_world(world)}
        if path == "/api/narration":
            return garden.set_narration(world, obj.get("version"), obj.get("settings"))
        if path == "/api/background":
            return garden.set_background(world, obj.get("settings"))
        if path == "/api/routes":
            garden.admin().assign_routes(world, "settings-" + uuid4().hex, obj.get("version"), obj.get("routes"))
            return garden.status(world)
        if path == "/api/restore":
            data = base64.b64decode(obj.get("archive", ""), validate=True)
            garden.admin().restore(world, data)
            return garden.status(world)
        raise NotFound()

    def catalog_action(self, path, obj):
        catalog = self.server.garden.catalog
        if path == "/api/character-draft":
            return character_draft(self.server.garden, obj)
        if path == "/api/personas":
            return catalog.save_persona(obj)
        if path == "/api/character-cards":
            return catalog.save_character(obj)
        if path == "/api/modules":
            return catalog.save_module(obj)
        if path == "/api/character-import":
            return catalog.import_character(obj.get("data"))
        if path == "/api/module-import":
            return catalog.import_module(obj.get("data"))
        if path == "/api/card-asset-upload":
            return catalog.upload_asset(obj)
        if path == "/api/card-asset-delete":
            return catalog.delete_asset(obj)
        action = {"/api/persona-delete": catalog.delete_persona,
                  "/api/character-copy": catalog.copy_character, "/api/character-delete": catalog.delete_character,
                  "/api/character-export": catalog.export_character, "/api/module-copy": catalog.copy_module,
                  "/api/module-delete": catalog.delete_module, "/api/module-export": catalog.export_module}.get(path)
        if action is None:
            raise NotFound()
        return action(obj.get("id"))


class InviteServer(BoundedServer):
    def __init__(self, console, port=0):
        self.console = console
        self.assets = console.assets
        self.token = token_urlsafe(24)
        self.public_host = console.public_host
        self.public_tls = console.public_tls
        super().__init__(port, InviteHandler, 12)
        self.cookie = f"garden_invite_{self.server_address[1]}"


class InviteHandler(Handler):
    def query(self, path, query):
        if path in ASSETS:
            return self.asset(path)
        if path == "/api/init":
            return {"token": self.server.token, "owner": False, "invitation_entry": True,
                    "timezone": self.server.console.garden.display_timezone}
        if path == "/api/guest":
            console = self.server.console
            token = cookie_value(self.headers, self.server.cookie)
            if console.access.invite_remaining(token):
                snapshot = console.guest()
                if console.access.invite_remaining(token):
                    return snapshot
            return {"world": None, "view": None, "reactions": {}, "invite_required": True,
                    "timezone": console.garden.display_timezone}
        raise NotFound()

    def post(self, path):
        if path not in {"/api/join", "/api/reaction"}:
            self.drain_small_body()
            raise NotFound()
        self.verify_request()
        data = self.read_body(2048)
        access = self.server.console.access
        if path == "/api/join":
            token = data.get("invite")
            remaining = access.invite_remaining(token)
            if not remaining:
                raise LoginRequired("邀请链接已失效，请向主人索取新链接")
            self.reply(200, {"ok": True}, cookie=self.session_cookie(token, remaining))
            return None
        with access.lock:
            if not access.invite_remaining(cookie_value(self.headers, self.server.cookie)):
                raise LoginRequired("邀请链接已失效，请向主人索取新链接")
            access.react(data.get("view"), data.get("emoji"), invited=True)
            return {"ok": True}


def main():
    parser = argparse.ArgumentParser(description="Garden 本地试玩")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, default=Path("data/local_mvp"))
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--no-scheduler", action="store_true", help="验证或按需启动时停用时间触发")
    parser.add_argument("--set-owner-password", action="store_true", help="在本地终端设置网页主人密码")
    parser.add_argument("--public-url", help="云端反代后的公开地址，如 https://garden.example.com（仅邀请入口用）")
    parser.add_argument("--invite-port", type=int, help="启动即开启邀请入口并绑定该本机端口（供反代固定上游）")
    args = parser.parse_args()
    if args.set_owner_password:
        if not os.isatty(0):
            parser.error("请在本机终端交互设置密码")
        args.data.mkdir(parents=True, exist_ok=True)
        password = getpass("主人密码（至少 12 个字符）：")
        if password != getpass("重复输入密码："):
            parser.error("两次密码不一致")
        try:
            Access(args.data).set_password(password)
        except ValueError as exc:
            parser.error(str(exc))
        print("密码已设置。刷新 Garden 网页后可登录。")
        return
    garden = Garden(args.root, args.data)
    try:
        server = LocalServer(args.port, garden, public_url=args.public_url)
    except ValueError as exc:
        parser.error(str(exc))
    with server:
        if args.invite_port is not None:
            try:
                server.ensure_invite_server(args.invite_port)
            except OSError as exc:
                parser.error(f"邀请入口无法绑定 127.0.0.1:{args.invite_port}（{exc}）")
            print(f"Garden invites http://127.0.0.1:{args.invite_port}/", flush=True)
        atomic_text(server.control_file(), server.control_token)
        workers = []
        if not args.no_scheduler:
            workers = [Thread(target=server.scheduler, name="garden-scheduler"),
                       Thread(target=server.autonomy, name="garden-autonomy")]
            for worker in workers:
                worker.start()
        print(f"Garden ready http://127.0.0.1:{server.server_address[1]}/", flush=True)
        garden.diagnostics.write("service", "start", "ok", pid=os.getpid(), port=server.server_address[1])
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.stopping.set()
            for worker in workers:
                worker.join()
            garden.diagnostics.write("service", "stop", "ok", pid=os.getpid(), port=server.server_address[1])
            server.control_file().unlink(missing_ok=True)


if __name__ == "__main__":
    main()
