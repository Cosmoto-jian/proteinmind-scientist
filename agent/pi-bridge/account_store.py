"""Account-owned chat history for the single-worker Huawei bridge."""
import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from math import ceil

from fastapi import HTTPException

from branding import public_text
from privacy import private_text

MAX_TURNS = 30
MAX_INPUT_CHARS = 20_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, pi_id TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL, created_at TEXT NOT NULL, last_active_at TEXT NOT NULL,
  turns INTEGER NOT NULL DEFAULT 0, input_chars INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS sessions_owner ON sessions(owner,last_active_at DESC);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  role TEXT NOT NULL, content TEXT NOT NULL, tools TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL, created_at TEXT NOT NULL,
  input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_session ON messages(session_id,id);
CREATE TABLE IF NOT EXISTS structure_previews (
  session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
  accession TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS research_results (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  content TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS research_session ON research_results(session_id,kind);
CREATE TABLE IF NOT EXISTS requests (owner TEXT NOT NULL, stamp REAL NOT NULL);
CREATE INDEX IF NOT EXISTS quota ON requests(owner,stamp);
"""


def fail(status, code):
    raise HTTPException(status, detail={"code": code})


def session_uuid(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        fail(422, "BAD_SESSION_ID")


@contextmanager
def database(path):
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        yield db


def initialize(path):
    path.with_name("runs.lock").touch(exist_ok=True)
    with database(path) as db:
        db.executescript(SCHEMA)
        db.execute("UPDATE messages SET status='interrupted' WHERE status='streaming'")


def cleanup(path):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    with database(path) as db:
        db.execute("DELETE FROM sessions WHERE last_active_at < ?", (cutoff,))
        db.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
        db.execute("DELETE FROM research_results WHERE created_at < ?", (cutoff,))
        db.execute("DELETE FROM requests WHERE stamp < ?", (time.time() - 86400,))


def owned(db, owner, sid):
    row = db.execute("SELECT * FROM sessions WHERE id=? AND owner=?", (sid, owner)).fetchone()
    if row is None:
        fail(404, "NOT_FOUND")
    return row


def reserve(path, owner, sid, message):
    with database(path) as db:
        db.execute("BEGIN IMMEDIATE")
        now = datetime.now(timezone.utc).isoformat()
        stamp = time.time()
        row = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if row and row["owner"] != owner:
            fail(404, "NOT_FOUND")
        if row and db.execute("SELECT 1 FROM messages WHERE session_id=? AND status='streaming'",
                              (sid,)).fetchone():
            fail(409, "SESSION_BUSY")
        if row and row["turns"] >= MAX_TURNS:
            fail(429, "TURN_LIMIT")
        if row and row["input_chars"] + len(message) > MAX_INPUT_CHARS:
            fail(429, "INPUT_LIMIT")
        retry_after = 0
        for limit, window in ((12, 600), (20, 86400)):
            limiting_event = db.execute(
                "SELECT stamp FROM requests WHERE owner=? AND stamp>? ORDER BY stamp DESC LIMIT 1 OFFSET ?",
                (owner, stamp - window, limit - 1),
            ).fetchone()
            if limiting_event:
                retry_after = max(retry_after, ceil(limiting_event[0] + window - stamp))
        if retry_after:
            raise HTTPException(429, detail={"code": "RATE_LIMIT"}, headers={"Retry-After": str(retry_after)})
        if row is None:
            # The browser UUID and the model's private resume key are separate.
            pi_id = str(uuid.uuid4())
            db.execute("INSERT INTO sessions(id,owner,pi_id,title,created_at,last_active_at) "
                       "VALUES(?,?,?,?,?,?)", (sid, owner, pi_id, " ".join(message.split())[:80], now, now))
            turns = 1
        else:
            pi_id, turns = row["pi_id"], row["turns"] + 1
        db.execute("INSERT INTO requests VALUES(?,?)", (owner, stamp))
        db.execute("UPDATE sessions SET turns=?, input_chars=input_chars+?, last_active_at=? WHERE id=?",
                   (turns, len(message), now, sid))
        insert = "INSERT INTO messages(session_id,role,content,status,created_at) VALUES(?,?,?,?,?)"
        db.execute(insert, (sid, "user", message, "complete", now))
        mid = db.execute(insert, (sid, "assistant", "", "streaming", now)).lastrowid
        return pi_id, mid, turns


def history(path, owner, sid):
    with database(path) as db:
        db.execute("BEGIN")
        session = owned(db, owner, sid)
        rows = db.execute("SELECT role,content,tools,status,created_at FROM messages WHERE session_id=? ORDER BY id",
                          (sid,))
        messages = []
        for row in rows:
            content = row["content"]
            if row["role"] == "assistant":
                content = public_text(private_text(content))
            tools = json.loads(row["tools"])
            for tool in tools:
                for field in ("name", "summary"):
                    if isinstance(tool.get(field), str):
                        tool[field] = private_text(tool[field])
            messages.append(dict(role=row["role"], content=content, status=row["status"],
                                 created_at=row["created_at"], tool_log=tools))
        return {"session_id": sid, "turns": session["turns"],
                "remaining_turns": MAX_TURNS-session["turns"], "messages": messages}


def sessions(path, owner):
    with database(path) as db:
        return {"sessions": [dict(r) for r in db.execute("SELECT id,title FROM sessions WHERE owner=? "
                                                         "ORDER BY last_active_at DESC,id", (owner,))]}


def save_structure_preview(path, sid, accession):
    with database(path) as db:
        db.execute("INSERT INTO structure_previews VALUES(?,?) "
                   "ON CONFLICT(session_id) DO UPDATE SET accession=excluded.accession",
                   (sid, accession))


def save_research_result(path, sid, result):
    result["id"] = str(uuid.uuid4())
    with database(path) as db:
        db.execute("INSERT INTO research_results VALUES(?,?,?,?,?)",
                   (result["id"], sid, result["kind"], json.dumps(result, ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat()))


def research_results(db, sid):
    def recent(kind, limit):
        return [json.loads(row["content"]) for row in db.execute(
            "SELECT content FROM research_results WHERE session_id=? AND kind=? ORDER BY rowid DESC LIMIT ?",
            (sid, kind, limit))]

    pair = recent("research_pair", 1)
    return {"alignments": recent("research_msa", MAX_TURNS), "pair": pair[0] if pair else None}


def research_alignment(path, owner, sid, result_id):
    with database(path) as db:
        owned(db, owner, sid)
        row = db.execute(
            "SELECT content FROM research_results WHERE session_id=? AND id=? AND kind='research_msa'",
            (sid, result_id)).fetchone()
    if row is None:
        fail(404, "ALIGNMENT_NOT_FOUND")
    return json.loads(row["content"])


def metadata(path, limit):
    with database(path) as db:
        return {"items": [dict(r) for r in db.execute(
            "SELECT s.id,s.created_at,s.last_active_at,s.turns,s.input_chars,'active' AS status, "
            "(SELECT count(*) FROM messages WHERE session_id=s.id) AS messages FROM sessions s "
            "ORDER BY last_active_at DESC,id LIMIT ?", (limit,))]}


class Reply:
    def __init__(self, path, message_id):
        self.path = path
        self.message_id = message_id
        self.content = ""
        self.tools = []
        self.usage = {"input_tokens": 0, "output_tokens": 0, "cost": 0.0}
        self.next_checkpoint = 0.0
        self.status = "streaming"

    def checkpoint(self):
        with database(self.path) as db:
            db.execute("UPDATE messages SET content=?,tools=?,input_tokens=?,output_tokens=?,cost=?,status=? WHERE id=?",
                       (self.content, json.dumps(self.tools, ensure_ascii=False), self.usage["input_tokens"],
                        self.usage["output_tokens"], self.usage["cost"], self.status, self.message_id))
        self.next_checkpoint = time.monotonic() + 1

    def apply(self, event, data):
        if event == "text":
            self.content += data["delta"]
            if time.monotonic() >= self.next_checkpoint or len(self.content) == len(data["delta"]):
                self.checkpoint()
        elif event == "tool" and len(self.tools) < 100:
            self.tools.append(data)
            self.checkpoint()
        elif event == "usage":
            for key in self.usage:
                self.usage[key] += data.get(key, 0)
            self.checkpoint()
            return self.usage
        elif event == "done":
            self.status = "interrupted" if data.get("aborted") else ("complete" if data.get("ok") else "error")
            self.checkpoint()
        elif event == "error":
            self.status = "error"
            self.checkpoint()
        return data

    def close(self):
        if self.status == "streaming":
            self.status = "interrupted"
            self.checkpoint()
