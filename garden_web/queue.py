"""Durable uncommitted RP requests, isolated from the story event stream."""

import json
from datetime import datetime, timezone

from garden_engine.definitions import checksum
from garden_engine.world import PLAYER_RP_LIMIT
from garden_eval.api import encode

QUIET_SECONDS = 20
MAX_BATCH_SECONDS = 60
MIN_TURN_GAP_SECONDS = 12


class TurnQueue:
    def __init__(self, store):
        self.store = store
        with store.connect(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS queued_rp (
                owner TEXT NOT NULL, world TEXT NOT NULL, job TEXT NOT NULL, text TEXT NOT NULL,
                routes TEXT NOT NULL, due REAL NOT NULL, lease REAL NOT NULL DEFAULT 0, error TEXT,
                opened REAL, PRIMARY KEY (owner, world, job),
                FOREIGN KEY (owner, world) REFERENCES worlds(owner, world)
            )""")
            if not any(column[1] == "opened" for column in db.execute("PRAGMA table_info(queued_rp)")):
                db.execute("ALTER TABLE queued_rp ADD COLUMN opened REAL")
            db.execute("""CREATE TABLE IF NOT EXISTS rp_receipts (
                owner TEXT NOT NULL, world TEXT NOT NULL, job TEXT NOT NULL, batch TEXT NOT NULL,
                digest TEXT NOT NULL, PRIMARY KEY (owner, world, job),
                FOREIGN KEY (owner, world) REFERENCES worlds(owner, world)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS rp_failures (
                owner TEXT NOT NULL, world TEXT NOT NULL, job TEXT NOT NULL,
                stamp TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                error TEXT NOT NULL, PRIMARY KEY (owner, world, job),
                FOREIGN KEY (owner, world) REFERENCES worlds(owner, world)
            )""")
            db.execute("""INSERT OR IGNORE INTO rp_failures(owner,world,job,stamp,error)
                          SELECT owner,world,job,NULL,error FROM queued_rp WHERE error IS NOT NULL""")

    @staticmethod
    def has_receipt(db, owner, world, job, digest):
        row = db.execute("SELECT digest FROM rp_receipts WHERE owner=? AND world=? AND job=?",
                         (owner, world, job)).fetchone()
        if row and row[0] != digest:
            raise ValueError("回合 ID 已用于不同输入")
        return row is not None

    def received(self, owner, world, job, text):
        with self.store.connect() as db:
            return self.has_receipt(db, owner, world, job, checksum(text))

    def add(self, owner, world, job, text, routes, now, *, validate):
        digest = checksum(text)
        key = (owner, world)
        routes_json = encode(routes)
        with self.store.connect(write=True) as db:
            if self.has_receipt(db, *key, job, digest):
                return
            previous = db.execute("SELECT text FROM queued_rp WHERE owner=? AND world=? AND job=?",
                                  (*key, job)).fetchone()
            if previous:
                if previous[0] != text:
                    raise ValueError("回合 ID 已用于不同输入")
                return
            tail = db.execute("""SELECT job,text,routes,due,lease,opened FROM queued_rp
                               WHERE owner=? AND world=? AND error IS NULL ORDER BY rowid DESC LIMIT 1""", key).fetchone()
            batch = job
            if tail:
                batch_job, earlier, earlier_routes, due, lease, opened = tail
                combined = earlier + "\n" + text
                if (earlier_routes == routes_json and lease == 0 and opened is not None
                        and now < min(due, opened + MAX_BATCH_SECONDS) and len(combined) <= PLAYER_RP_LIMIT):
                    validate(combined)
                    batch = batch_job
                    due = max(due, min(opened + MAX_BATCH_SECONDS, now + QUIET_SECONDS))
                    db.execute("UPDATE queued_rp SET text=?,due=? WHERE owner=? AND world=? AND job=?",
                               (combined, due, *key, batch))
            if batch == job:
                count, latest = db.execute(
                    "SELECT COUNT(*), MAX(due) FROM queued_rp WHERE owner=? AND world=? AND error IS NULL",
                    key).fetchone()
                if count >= 6:
                    raise ValueError("这个存档还有多条待处理 RP，请稍等")
                due = max(now + QUIET_SECONDS, latest + MIN_TURN_GAP_SECONDS) if latest is not None else now + QUIET_SECONDS
                db.execute("INSERT INTO queued_rp (owner,world,job,text,routes,due,opened) VALUES (?,?,?,?,?,?,?)",
                           (*key, job, text, routes_json, due, now))
            db.execute("INSERT INTO rp_receipts (owner,world,job,batch,digest) VALUES (?,?,?,?,?)",
                       (*key, job, batch, digest))

    def visible(self, owner, world):
        with self.store.connect() as db:
            rows = db.execute("""SELECT job,text,error,lease,opened FROM queued_rp
                                 WHERE owner=? AND world=? ORDER BY due, rowid""", (owner, world))
            return [{"job": job, "text": text, "error": error, "running": lease > 0 and error is None,
                     "message_at": datetime.fromtimestamp(opened, timezone.utc).isoformat() if opened is not None else None}
                    for job, text, error, lease, opened in rows]

    def ready(self, owner, now):
        with self.store.connect() as db:
            return db.execute("""SELECT world,job FROM queued_rp
                              WHERE owner=? AND error IS NULL AND due<=? AND lease<=?
                              ORDER BY due, rowid""", (owner, now, now)).fetchall()

    def claim(self, owner, world, job, now):
        with self.store.connect(write=True) as db:
            key = (owner, world, job)
            claimed = db.execute("""UPDATE queued_rp SET lease=? WHERE owner=? AND world=? AND job=?
                                    AND error IS NULL AND due<=? AND lease<=?""",
                                 (now + 600, *key, now, now)).rowcount
            if not claimed:
                return None
            text, routes, opened = db.execute(
                "SELECT text,routes,opened FROM queued_rp WHERE owner=? AND world=? AND job=?", key).fetchone()
            return text, json.loads(routes), datetime.fromtimestamp(opened, timezone.utc) if opened is not None else None

    def finish(self, owner, world, job, error=None, *, next_at=None):
        with self.store.connect(write=True) as db:
            key = (owner, world, job)
            if error:
                db.execute("INSERT OR IGNORE INTO rp_failures(owner,world,job,error) VALUES (?,?,?,?)",
                           (*key, error[:300]))
                db.execute("UPDATE queued_rp SET error=?, lease=0 WHERE owner=? AND world=? AND job=?",
                           (error[:300], *key))
            else:
                self.clear(db, *key)
            if next_at is not None:
                db.execute("""UPDATE queued_rp SET due=MAX(due,?) WHERE owner=? AND world=?
                              AND error IS NULL AND lease=0""", (next_at, owner, world))

    def failed_text(self, db, owner, world, job):
        row = db.execute("""SELECT text FROM queued_rp WHERE owner=? AND world=? AND job=?
                            AND error IS NOT NULL AND lease=0""", (owner, world, job)).fetchone()
        if row is None:
            raise ValueError("这条消息已处理，请刷新查看。")
        return row[0]

    def failures(self, owner, world):
        with self.store.connect() as db:
            rows = db.execute("""SELECT job,stamp,error FROM rp_failures
                                  WHERE owner=? AND world=? ORDER BY rowid DESC LIMIT 60""", (owner, world))
            return {job: {"stamp": stamp, "error": error} for job, stamp, error in rows}

    def clear(self, db, owner, world, job):
        db.execute("DELETE FROM queued_rp WHERE owner=? AND world=? AND job=?", (owner, world, job))

    def discard(self, owner, world, job):
        with self.store.connect(write=True) as db:
            key = (owner, world, job)
            row = db.execute("SELECT text FROM queued_rp WHERE owner=? AND world=? AND job=? AND lease=0", key).fetchone()
            if row is None:
                return None
            self.clear(db, *key)
            db.execute("DELETE FROM rp_receipts WHERE owner=? AND world=? AND batch=?", key)
            return row[0]
