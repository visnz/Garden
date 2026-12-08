"""Durable uncommitted RP requests, isolated from the story event stream."""

import json
from datetime import datetime, timezone

from garden_engine.definitions import checksum
from garden_engine.world import PLAYER_RP_LIMIT
from garden_eval.api import encode

QUIET_SECONDS = 20
MAX_BATCH_SECONDS = 60
MIN_TURN_GAP_SECONDS = 12


class SupersededRP(Exception):
    pass


def attempt_id(job, revision):
    return "batch-" + checksum([job, revision]) if revision else job


class TurnQueue:
    def __init__(self, store):
        self.store = store
        with store.connect(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS queued_rp (
                owner TEXT NOT NULL, world TEXT NOT NULL, job TEXT NOT NULL, text TEXT NOT NULL,
                routes TEXT NOT NULL, due REAL NOT NULL, lease REAL NOT NULL DEFAULT 0, error TEXT,
                opened REAL, revision INTEGER NOT NULL DEFAULT 0, fragments TEXT,
                PRIMARY KEY (owner, world, job),
                FOREIGN KEY (owner, world) REFERENCES worlds(owner, world)
            )""")
            columns = {column[1] for column in db.execute("PRAGMA table_info(queued_rp)")}
            for name, declaration in (("opened", "REAL"), ("revision", "INTEGER NOT NULL DEFAULT 0"), ("fragments", "TEXT")):
                if name not in columns:
                    db.execute(f"ALTER TABLE queued_rp ADD COLUMN {name} {declaration}")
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

    def add(self, owner, world, job, text, routes, now, *, validate, separate=False):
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
            tail = db.execute("""SELECT job,text,routes,due,lease,opened,fragments FROM queued_rp
                               WHERE owner=? AND world=? AND error IS NULL ORDER BY due DESC,rowid DESC LIMIT 1""", key).fetchone()
            batch = job
            fragment = [job, text, now]
            if tail and not separate:
                batch_job, earlier, earlier_routes, due, lease, opened, fragments = tail
                combined = earlier + "\n" + text
                if earlier_routes == routes_json and len(combined) <= PLAYER_RP_LIMIT:
                    validate(combined)
                    batch = batch_job
                    first = opened if opened is not None else now
                    parts = json.loads(fragments) if fragments else [[batch, earlier, first]]
                    due = now + QUIET_SECONDS if lease or now >= first + MAX_BATCH_SECONDS else max(
                        due, min(first + MAX_BATCH_SECONDS, now + QUIET_SECONDS))
                    db.execute("""UPDATE queued_rp SET text=?,due=?,lease=0,revision=revision+?,fragments=?
                                  WHERE owner=? AND world=? AND job=?""",
                               (combined, due, int(lease > 0), encode([*parts, fragment]), *key, batch))
            if batch == job:
                count, latest = db.execute(
                    "SELECT COUNT(*), MAX(due) FROM queued_rp WHERE owner=? AND world=? AND error IS NULL",
                    key).fetchone()
                if count >= 6:
                    raise ValueError("这个存档还有多条待处理 RP，请稍等")
                due = max(now + QUIET_SECONDS, latest + MIN_TURN_GAP_SECONDS) if latest is not None else now + QUIET_SECONDS
                db.execute("INSERT INTO queued_rp (owner,world,job,text,routes,due,opened,fragments) VALUES (?,?,?,?,?,?,?,?)",
                           (*key, job, text, routes_json, due, now, encode([fragment])))
            db.execute("INSERT INTO rp_receipts (owner,world,job,batch,digest) VALUES (?,?,?,?,?)",
                       (*key, job, batch, digest))

    def visible(self, owner, world):
        with self.store.connect() as db:
            rows = db.execute("""SELECT job,text,error,lease,opened,revision FROM queued_rp
                                 WHERE owner=? AND world=? ORDER BY due, rowid""", (owner, world))
            return [{"job": job, "call_job": attempt_id(job, revision), "text": text, "error": error, "running": lease > 0 and error is None,
                     "message_at": datetime.fromtimestamp(opened, timezone.utc).isoformat() if opened is not None else None}
                    for job, text, error, lease, opened, revision in rows]

    def ready(self, owner, now):
        with self.store.connect() as db:
            return db.execute("""SELECT world,job FROM queued_rp
                              WHERE owner=? AND error IS NULL AND due<=? AND lease<=?
                              ORDER BY due, rowid""", (owner, now, now)).fetchall()

    def claim(self, owner, world, job, now):
        with self.store.connect(write=True) as db:
            key = (owner, world, job)
            claimed = db.execute("""UPDATE queued_rp SET lease=?,revision=revision+(lease>0) WHERE owner=? AND world=? AND job=?
                                    AND error IS NULL AND due<=? AND lease<=?""",
                                 (now + 600, *key, now, now)).rowcount
            if not claimed:
                return None
            text, routes, opened, revision, fragments = db.execute(
                "SELECT text,routes,opened,revision,fragments FROM queued_rp WHERE owner=? AND world=? AND job=?", key).fetchone()
            parts = json.loads(fragments) if fragments else [[job, text, opened if opened is not None else now]]
            sent = datetime.fromtimestamp(opened, timezone.utc) if opened is not None else None
            return text, json.loads(routes), sent, revision, parts

    def require_claim(self, owner, world, job, revision, db=None):
        if db is None:
            with self.store.connect() as read:
                return self.require_claim(owner, world, job, revision, read)
        if not db.execute("""SELECT 1 FROM queued_rp WHERE owner=? AND world=? AND job=?
                             AND revision=? AND lease>0 AND error IS NULL""", (owner, world, job, revision)).fetchone():
            raise SupersededRP()

    def finish(self, owner, world, job, error=None, *, next_at=None, revision=None, db=None):
        if db is None:
            with self.store.connect(write=True) as write:
                return self.finish(owner, world, job, error, next_at=next_at, revision=revision, db=write)
        if revision is not None:
            self.require_claim(owner, world, job, revision, db)
        key = (owner, world, job)
        if error:
            db.execute("INSERT OR IGNORE INTO rp_failures(owner,world,job,error) VALUES (?,?,?,?)",
                       (owner, world, attempt_id(job, revision or 0), error[:300]))
            db.execute("UPDATE queued_rp SET error=?, lease=0 WHERE owner=? AND world=? AND job=?",
                       (error[:300], *key))
        else:
            self.clear(db, *key)
        if next_at is not None:
            db.execute("""UPDATE queued_rp SET due=MAX(due,?) WHERE owner=? AND world=?
                          AND error IS NULL AND lease=0""", (next_at, owner, world))

    def split(self, owner, world, job, revision, parts, cut, now):
        with self.store.connect(write=True) as db:
            key = (owner, world, job)
            self.require_claim(*key, revision, db)
            routes, = db.execute("SELECT routes FROM queued_rp WHERE owner=? AND world=? AND job=?", key).fetchone()
            head, tail = parts[:cut], parts[cut:]
            tail_job, _, opened = tail[0]
            db.execute("""UPDATE queued_rp SET due=MAX(due,?) WHERE owner=? AND world=?
                          AND job<>? AND error IS NULL""", (now + 2 * MIN_TURN_GAP_SECONDS, *key))
            db.execute("""UPDATE queued_rp SET text=?,due=?,lease=0,revision=revision+1,fragments=?
                          WHERE owner=? AND world=? AND job=?""", ("\n".join(part[1] for part in head), now, encode(head), *key))
            db.execute("""INSERT INTO queued_rp(owner,world,job,text,routes,due,opened,fragments)
                          VALUES (?,?,?,?,?,?,?,?)""",
                       (owner, world, tail_job, "\n".join(part[1] for part in tail), routes,
                        now + MIN_TURN_GAP_SECONDS, opened, encode(tail)))
            db.executemany("UPDATE rp_receipts SET batch=? WHERE owner=? AND world=? AND job=?",
                           [(tail_job, owner, world, part[0]) for part in tail])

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
