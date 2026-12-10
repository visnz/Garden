"""SQLite isolation and durable replay. There is one event stream per owner and save."""

import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from garden_eval.templates import ID

from .definitions import canonical, checksum, definition
from .world import replay_records


class NotFound(ValueError):
    pass


class ProposalError(ValueError):
    def __init__(self, command, problem):
        super().__init__(str(problem))
        self.command = command


def validate_scope(owner, world):
    if any(type(value) is not str or len(value) > 80 or not ID.fullmatch(value) for value in (owner, world)):
        raise ValueError("账户和存档需要稳定 ID")


class WorldStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS worlds (
                    owner TEXT NOT NULL, world TEXT NOT NULL, locked TEXT NOT NULL, digest TEXT NOT NULL,
                    lineage TEXT NOT NULL,
                    PRIMARY KEY (owner, world)
                );
                CREATE TABLE IF NOT EXISTS events (
                    owner TEXT NOT NULL, world TEXT NOT NULL, seq INTEGER NOT NULL,
                    command TEXT NOT NULL, record TEXT NOT NULL, PRIMARY KEY (owner, world, seq),
                    UNIQUE (owner, world, command),
                    FOREIGN KEY (owner, world) REFERENCES worlds(owner, world)
                );
            """)

    @contextmanager
    def connect(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def get_in(self, db, owner, world):
        validate_scope(owner, world)
        row = db.execute("SELECT locked,digest,lineage FROM worlds WHERE owner=? AND world=?", (owner, world)).fetchone()
        if row is None:
            raise NotFound("存档不存在")
        locked = json.loads(row[0])
        if checksum(locked) != row[1]:
            raise ValueError("锁定定义校验失败")
        records = [json.loads(value) for value, in db.execute(
            "SELECT record FROM events WHERE owner=? AND world=? ORDER BY seq", (owner, world))]
        return replay_records(locked, records, row[2])

    def load(self, owner, world):
        with self.connect() as db:
            return self.get_in(db, owner, world)

    def list(self, owner):
        validate_scope(owner, "placeholder")
        with self.connect() as db:
            return [world for world, in db.execute("SELECT world FROM worlds WHERE owner=? ORDER BY world", (owner,))]

    def create(self, owner, world, locked, records=(), *, lineage=None):
        validate_scope(owner, world)
        if type(locked) is not dict or set(locked) != {"mod", "actors", "player", "style", "start"}:
            raise ValueError("锁定定义格式无效")
        checked = definition(locked["mod"], list(locked["actors"].values()), locked["player"],
                             locked["style"], locked["start"], allow_empty_cast=True)
        if canonical(checked) != canonical(locked):
            raise ValueError("锁定定义不一致")
        lineage = uuid4().hex if lineage is None else lineage
        if type(lineage) is not str or not re.fullmatch("[a-f0-9]{32}", lineage):
            raise ValueError("存档来源 ID 无效")
        replay = replay_records(checked, records, lineage)
        with self.connect(write=True) as db:
            if db.execute("SELECT 1 FROM worlds WHERE owner=? AND world=?", (owner, world)).fetchone():
                raise ValueError("目标存档 ID 已存在")
            db.execute("INSERT INTO worlds VALUES (?,?,?,?,?)",
                       (owner, world, canonical(checked), checksum(checked), lineage))
            for rec in replay.events:
                self.insert(db, owner, world, rec)
        return replay

    def delete(self, owner, world):
        """Remove a save and its queue/receipt rows; callers enforce lifecycle and sharing rules."""
        validate_scope(owner, world)
        with self.connect(write=True) as db:
            if not db.execute("SELECT 1 FROM worlds WHERE owner=? AND world=?", (owner, world)).fetchone():
                raise NotFound("存档不存在")
            existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ("queued_rp", "rp_receipts", "rp_failures", "events", "worlds"):
                if table in existing:
                    db.execute(f"DELETE FROM {table} WHERE owner=? AND world=?", (owner, world))

    def insert(self, db, owner, world, record):
        db.execute("INSERT INTO events VALUES (?,?,?,?,?)",
                   (owner, world, record["version"], record["command"], canonical(record)))

    def apply(self, owner, world, command, expected, event):
        records = self.apply_batch(owner, world, expected, [(command, event)])
        return records[0] if records else None

    def apply_batch(self, owner, world, expected, entries):
        """Validate and append a whole turn in one SQLite transaction."""
        with self.connect(write=True) as db:
            return self.append_batch(db, owner, world, expected, entries)

    def append_batch(self, db, owner, world, expected, entries):
        """Append a whole turn inside the caller's write transaction."""
        if type(expected) is not int:
            raise ValueError("存档版本需要整数")
        replay = self.get_in(db, owner, world)
        commands = [command for command, _ in entries]
        if not commands or len(commands) != len(set(commands)):
            raise ValueError("同一批次的命令 ID 必须非空且唯一")
        if any(command in replay.commands for command in commands):
            if all(command in replay.commands and replay.commands[command]["event"] == event
                   for command, event in entries):
                return []
            raise ValueError("命令 ID 与既有批次冲突")
        records = []
        for offset, (command, event) in enumerate(entries):
            try:
                records.append(replay.append(command, expected + offset, event))
            except ValueError as error:
                if type(event) is dict and event.get("op") == "propose" and expected + offset == replay.state["version"]:
                    raise ProposalError(command, error) from error
                raise
        for record in records:
            self.insert(db, owner, world, record)
        return records
