"""Bounded local diagnostics. Never record request bodies or raw model output."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone


JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n([\s\S]*?)\r?\n```", re.IGNORECASE)
THINKING_HEADER = re.compile(r"^<(think|thinking)>[\s\S]*?</\1>\s*", re.IGNORECASE)
JSON_STRING = re.compile(r'"(?:[^"\\]|\\[\s\S])*"')
KNOWN_FIELDS = {"kind", "target", "detail", "refs", "visibility", "text", "decision", "reason",
                "initiative", "reply", "ok", "invite"}
FINISH_REASONS = {"stop", "length", "content_filter", "tool_calls", "function_call"}


def escape_json_lines(raw):
    return JSON_STRING.sub(lambda match: match[0].replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t"), raw)


def model_json(raw):
    raw = THINKING_HEADER.sub("", raw.strip().lstrip("\ufeff"), count=1).strip()
    fences = [] if raw.startswith("{") else list(JSON_FENCE.finditer(raw))
    if len(fences) == 1:
        block = fences[0]
        surrounding = raw[:block.start()] + raw[block.end():]
        if "{" not in surrounding and "}" not in surrounding and "```" not in surrounding:
            raw = block[1].strip()
    if not fences:
        start, end = raw.find("{"), raw.rfind("}")
        if 0 <= start < end and (start != 0 or end != len(raw) - 1):
            envelope = escape_json_lines(raw[start:end + 1])
            # Reject multiple objects and malformed JSON during envelope recovery.
            try:
                if type(json.loads(envelope)) is dict:
                    return envelope
            except (ValueError, RecursionError):
                pass
    return escape_json_lines(raw)


def response_metadata(result, structured):
    content = result.get("content")
    finish = result.get("finish_reason")
    meta = {"finish": finish if isinstance(finish, str) and finish in FINISH_REASONS else ("other" if finish else None),
            "reply_chars": len(content) if content is not None else 0}
    if content is None or not structured:
        return meta
    candidate = model_json(content)
    meta["normalized"] = candidate != content.strip()
    try:
        value = json.loads(candidate)
    except json.JSONDecodeError as error:
        meta.update(json="invalid", line=error.lineno, column=error.colno, problem=error.msg)
    except (ValueError, RecursionError):
        meta["json"] = "invalid"
    else:
        meta["json"] = "object" if isinstance(value, dict) else "other"
        if isinstance(value, dict):
            meta["fields"] = sorted(value.keys() & KNOWN_FIELDS)
            meta["extra_fields"] = len(value.keys() - KNOWN_FIELDS)
    return meta


class ServerLog:
    def __init__(self, data):
        self.file = data / "server_log.sqlite3"
        with closing(sqlite3.connect(self.file)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS activity (
                id INTEGER PRIMARY KEY, stamp TEXT NOT NULL, category TEXT NOT NULL,
                action TEXT NOT NULL, result TEXT NOT NULL, fields TEXT NOT NULL
            )""")

    def write(self, category, action, result, **fields):
        try:
            with closing(sqlite3.connect(self.file, timeout=0.5)) as db, db:
                row = db.execute("INSERT INTO activity(stamp,category,action,result,fields) VALUES (?,?,?,?,?)",
                                 (datetime.now(timezone.utc).isoformat(), category, action, result, json.dumps(fields)))
                if row.lastrowid % 64 == 0:
                    db.execute("DELETE FROM activity WHERE id <= ?", (row.lastrowid - 768,))
        except sqlite3.Error:
            # Diagnostics must not prevent an already accepted request from completing.
            pass

    def recent(self):
        with closing(sqlite3.connect(self.file)) as db:
            rows = db.execute("SELECT stamp,category,action,result,fields FROM activity ORDER BY id DESC LIMIT 120")
            return [{"stamp": stamp, "category": category, "action": action, "result": result,
                     "fields": json.loads(fields)} for stamp, category, action, result, fields in rows]
