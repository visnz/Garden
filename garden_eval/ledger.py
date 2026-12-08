"""Durable requests, budget reservations and deterministic replay."""

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from .api import ZERO, encode


class StopRun(Exception):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


class Ledger:
    def __init__(self, out, metadata=None):
        self.out = Path(out)
        if metadata is not None:
            self.out.mkdir(parents=True, exist_ok=False)
        existing = self.out / "ledger.sqlite3"
        if metadata is None and not existing.is_file():
            raise ValueError("指定目录缺少评测账本")
        self.db = sqlite3.connect(existing)
        self.db.row_factory = sqlite3.Row
        try:
            self.prepare(metadata)
        except BaseException:
            self.db.close()
            raise

    def prepare(self, metadata):
        self.db.execute("PRAGMA synchronous=FULL")
        if metadata is not None:
            with self.db:
                self.db.executescript("""
                    CREATE TABLE run (metadata TEXT NOT NULL);
                    CREATE TABLE attempts (
                        job TEXT NOT NULL, attempt INTEGER NOT NULL, identity TEXT NOT NULL,
                        started TEXT NOT NULL, reserved TEXT NOT NULL, charged TEXT,
                        request TEXT NOT NULL, result TEXT, PRIMARY KEY (job, attempt)
                    );
                    CREATE TABLE checks (job TEXT PRIMARY KEY, data TEXT NOT NULL);
                """)
                self.db.execute("INSERT INTO run VALUES (?)", (encode(metadata),))
        self.metadata = json.loads(self.db.execute("SELECT metadata FROM run").fetchone()[0])
        self.budget = Decimal(self.metadata["budget"])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def used(self):
        rows = self.db.execute("SELECT COALESCE(charged, reserved) FROM attempts")
        return sum((Decimal(row[0]) for row in rows), ZERO)

    def attempts(self, job):
        return list(self.db.execute("SELECT * FROM attempts WHERE job=? ORDER BY attempt", (job,)))

    def reserve(self, job, number, identity, cost, payload):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM attempts WHERE job=? AND attempt=?",
                               (job, number)).fetchone():
                raise StopRun("另一进程已登记同一请求，使用 resume 查阅")
            if self.used() + cost > self.budget:
                raise StopRun(f"预算不足，已占用 ¥{self.used():.6f}，本次需要 ¥{cost:.6f}")
            started = now()
            self.db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,NULL,?,NULL)",
                            (job, number, encode(identity), started, str(cost), encode(payload)))
        return started

    def finish(self, job, number, charge, result):
        with self.db:
            self.db.execute("UPDATE attempts SET result=?, charged=? WHERE job=? AND attempt=?",
                            (encode(result), str(charge), job, number))

    def record(self, job, data):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO checks VALUES (?,?)", (job, encode(data)))

    def rows(self):
        return list(self.db.execute("SELECT * FROM attempts ORDER BY job, attempt"))

    def checks(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT data FROM checks ORDER BY job")]
