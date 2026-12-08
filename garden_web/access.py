"""Owner access and live, non-persistent visitor reactions for the local service."""

import json
from collections import deque
from hashlib import scrypt, sha256
from hmac import compare_digest
from http.cookies import CookieError, SimpleCookie
from math import ceil
from queue import Full, Queue
from secrets import token_bytes, token_urlsafe
from threading import RLock
from time import monotonic

from .runtime import atomic_text


REACTIONS = {"❤️": "喜欢", "😄": "好笑", "👏": "鼓掌", "✨": "惊喜", "😮": "意外"}
SESSION_SECONDS = 12 * 60 * 60
INVITE_SECONDS = 24 * 60 * 60


class LoginRequired(Exception):
    pass


class TooFrequent(Exception):
    pass


def password_hash(password, salt):
    return scrypt(password.encode("utf-8"), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2).hex()


class Access:
    def __init__(self, root):
        self.password = root / "owner_password.json"
        self.sharing = root / "guest_world.json"
        self.lock = RLock()
        self.sessions = {}
        self.listeners = set()
        self.reaction_times = deque(maxlen=6)
        self.failed_logins = []
        self.invitation = None
        self.shared = json.loads(self.sharing.read_text(encoding="utf-8")) if self.sharing.is_file() else None

    def credentials(self):
        if not self.password.is_file():
            return None
        return json.loads(self.password.read_text(encoding="utf-8"))

    def set_password(self, password):
        if not 12 <= len(password) <= 256:
            raise ValueError("密码需要 12–256 个字符")
        salt = token_bytes(16)
        atomic_text(self.password, json.dumps({"salt": salt.hex(), "hash": password_hash(password, salt)}))

    def login(self, password):
        with self.lock:
            credentials = self.credentials()
            if not credentials:
                raise ValueError("请先在本机设置主人密码")
            now = monotonic()
            self.failed_logins = [attempt for attempt in self.failed_logins if now - attempt < 60]
            if len(self.failed_logins) >= 5:
                raise TooFrequent("登录尝试过多，请稍后再试")
            if (type(password) is not str or not 12 <= len(password) <= 256
                    or not compare_digest(password_hash(password, bytes.fromhex(credentials["salt"])),
                                          credentials["hash"])):
                self.failed_logins.append(now)
                raise LoginRequired("密码不正确")
            self.failed_logins.clear()
            self.sessions = {token: session for token, session in self.sessions.items()
                             if session[0] > now and session[1] == credentials["salt"]}
            if len(self.sessions) >= 16:
                del self.sessions[next(iter(self.sessions))]
            token = token_urlsafe(32)
            self.sessions[token] = (now + SESSION_SECONDS, credentials["salt"])
            return token

    def authenticated(self, token):
        with self.lock:
            session = self.sessions.get(token)
            if session is None:
                return False
            credentials = self.credentials()
            if session[0] <= monotonic() or not credentials or session[1] != credentials["salt"]:
                self.sessions.pop(token, None)
                return False
            return True

    def logout(self, token):
        with self.lock:
            self.sessions.pop(token, None)

    def share(self, world):
        with self.lock:
            selection = {"world": world, "view": token_urlsafe(16)} if world else None
            atomic_text(self.sharing, json.dumps(selection))
            self.shared = selection
            self.invitation = None

    def invite_status(self):
        with self.lock:
            return max(0, ceil(self.invitation[1] - monotonic())) if self.invitation else 0

    def issue_invite(self):
        with self.lock:
            if not self.shared:
                raise ValueError("请先开启当前存档的访客观览")
            token = token_urlsafe(32)
            self.invitation = (sha256(token.encode("ascii")).digest(), monotonic() + INVITE_SECONDS)
            return token

    def invite_remaining(self, token):
        if type(token) is not str or len(token) != 43 or not token.isascii():
            return 0
        with self.lock:
            remaining = self.invite_status()
            if remaining and compare_digest(sha256(token.encode("ascii")).digest(), self.invitation[0]):
                return remaining
            return 0

    def revoke_invite(self):
        with self.lock:
            self.invitation = None

    def subscribe(self):
        with self.lock:
            if len(self.listeners) >= 6:
                raise TooFrequent("实时连接过多")
            listener = Queue(maxsize=4)
            self.listeners.add(listener)
            return listener

    def unsubscribe(self, listener):
        with self.lock:
            self.listeners.discard(listener)

    def react(self, view, emoji):
        if type(emoji) is not str or emoji not in REACTIONS:
            raise ValueError("请选择页面提供的表情")
        with self.lock:
            if not self.shared or view != self.shared["view"]:
                raise ValueError("观览内容已变更，请刷新页面")
            now = monotonic()
            while self.reaction_times and now - self.reaction_times[0] >= 15:
                self.reaction_times.popleft()
            if self.reaction_times and (now - self.reaction_times[-1] < 0.9 or len(self.reaction_times) >= 6):
                raise TooFrequent("表情发得太快了，请稍等")
            self.reaction_times.append(now)
            for listener in self.listeners:
                try:
                    listener.put_nowait(emoji)
                except Full:
                    continue


def cookie_value(headers, name):
    cookies = SimpleCookie()
    try:
        cookies.load(headers.get("Cookie", ""))
    except CookieError:
        return None
    return cookies[name].value if name in cookies else None
