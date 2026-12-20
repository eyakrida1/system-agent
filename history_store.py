"""Conversation history, stored in ONE SQLite database file: ./history.db

Why SQLite now (v2 used one JSON file per conversation)?
  * One file instead of hundreds; built into Python (import sqlite3), nothing to install.
  * Each save only INSERTS the new messages. The JSON version rewrote the whole
    conversation file on every message, so long chats got slower and slower.
  * Transactions: a crash in the middle of a save leaves the database as it was.
  * Real queries: list newest chats, count messages, SEARCH old conversations,
    all without opening every file.

Tables
------
  conversations(id, title, created, updated, cwd)
  messages(id, conversation_id -> conversations.id, seq, kind, role, label, content, ts)
     kind "chat"  = what the model should remember (user/assistant turns)
     kind "event" = what the user saw while the agent worked (plan, commands, approvals)

The PUBLIC FUNCTIONS ARE THE SAME as the JSON version (new_conversation, add_message, save,
load, delete, list_conversations, chat_messages), so tui.py and agent.py do not change.
A conversation in memory is still a plain dict:
  {"id", "title", "created", "updated", "cwd", "messages": [{"kind","role","content","ts","label"?}]}

Old JSON conversations in ./history are imported automatically the first time, then moved
to ./history/imported/ (kept as a backup, never deleted).

Inspect the database yourself:  python history_store.py --stats
                                 python history_store.py --search "Hiiii"
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

from config import HISTORY_DB, HISTORY_DIR

_ID_RE = re.compile(r"^[0-9a-f]{12}$")   # ids are validated: no tricks with odd ids

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id       TEXT PRIMARY KEY,
    title    TEXT NOT NULL DEFAULT 'New chat',
    created  TEXT NOT NULL,
    updated  TEXT NOT NULL,
    cwd      TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT    NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,              -- position inside the conversation: 0,1,2...
    kind            TEXT    NOT NULL CHECK (kind IN ('chat', 'event')),
    role            TEXT    NOT NULL,
    label           TEXT    NOT NULL DEFAULT '',
    content         TEXT    NOT NULL,
    ts              TEXT    NOT NULL,
    UNIQUE (conversation_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_messages_conv    ON messages(conversation_id, seq);
CREATE INDEX IF NOT EXISTS idx_conversations_up ON conversations(updated);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
SCHEMA_VERSION = "1"

_initialized = False
# One lock for the whole module: the TUI and the Telegram bot (other threads, same program)
# never write at the same moment, and the first-start setup/import runs only once.
_lock = threading.RLock()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _check_id(cid: str) -> str:
    if not _ID_RE.match(cid or ""):
        raise ValueError(f"invalid conversation id: {cid!r}")
    return cid


@contextmanager
def _db():
    """One short-lived connection per operation: simple and safe with the TUI's threads.
    'with conn' = one transaction: everything inside is saved together, or not at all."""
    global _initialized
    with _lock:
        yield from _db_locked()


def _db_locked():
    global _initialized
    conn = sqlite3.connect(HISTORY_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")       # needed for ON DELETE CASCADE
    try:
        if not _initialized:
            conn.execute("PRAGMA journal_mode = WAL")  # readers never block the writer
            conn.executescript(SCHEMA)
            conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                         (SCHEMA_VERSION,))
            conn.commit()
            _initialized = True
            _import_json(conn)
        with conn:
            yield conn
    finally:
        conn.close()


# ----------------------------------------------------------------------------- public API
def new_conversation(cwd: str = "") -> dict:
    """Only in memory. It is written to the database by the first save()."""
    now = _now()
    return {"id": uuid.uuid4().hex[:12], "title": "New chat", "created": now,
            "updated": now, "cwd": cwd, "messages": []}


def add_message(conv: dict, kind: str, role: str, content: str, label: str = "") -> dict:
    msg = {"kind": kind, "role": role, "content": content, "ts": _now()}
    if label:
        msg["label"] = label
    conv["messages"].append(msg)
    if kind == "chat" and role == "user" and conv["title"] == "New chat":
        one_line = " ".join(content.split())
        conv["title"] = one_line[:40] + ("…" if len(one_line) > 40 else "")
    return msg


def save(conv: dict) -> None:
    """Upsert the conversation row, then INSERT only the messages not stored yet."""
    cid = _check_id(conv["id"])
    conv["updated"] = _now()
    with _db() as db:
        db.execute(
            """INSERT INTO conversations(id, title, created, updated, cwd) VALUES (?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET title=excluded.title, updated=excluded.updated,
                                             cwd=excluded.cwd""",
            (cid, conv["title"], conv["created"], conv["updated"], conv.get("cwd", "")))
        stored = db.execute("SELECT COUNT(*) FROM messages WHERE conversation_id = ?",
                            (cid,)).fetchone()[0]
        new = conv["messages"][stored:]
        db.executemany(
            "INSERT INTO messages(conversation_id, seq, kind, role, label, content, ts) "
            "VALUES (?,?,?,?,?,?,?)",
            [(cid, stored + i, m["kind"], m["role"], m.get("label", ""), m["content"], m["ts"])
             for i, m in enumerate(new)])


def load(cid: str) -> dict:
    with _db() as db:
        row = db.execute("SELECT * FROM conversations WHERE id = ?", (_check_id(cid),)).fetchone()
        if row is None:
            raise KeyError(f"conversation not found: {cid}")
        msgs = db.execute("SELECT kind, role, label, content, ts FROM messages "
                          "WHERE conversation_id = ? ORDER BY seq", (cid,)).fetchall()
    conv = dict(row)
    conv["messages"] = []
    for m in msgs:
        d = {"kind": m["kind"], "role": m["role"], "content": m["content"], "ts": m["ts"]}
        if m["label"]:
            d["label"] = m["label"]
        conv["messages"].append(d)
    return conv


def delete(cid: str) -> None:
    with _db() as db:                                  # messages go too (ON DELETE CASCADE)
        db.execute("DELETE FROM conversations WHERE id = ?", (_check_id(cid),))


def list_conversations(limit: int = 500) -> list[dict]:
    """Newest first, with the number of chat messages (what the sidebar shows)."""
    with _db() as db:
        rows = db.execute(
            """SELECT c.id, c.title, c.updated,
                      (SELECT COUNT(*) FROM messages m
                        WHERE m.conversation_id = c.id AND m.kind = 'chat') AS count
                 FROM conversations c ORDER BY c.updated DESC LIMIT ?""", (limit,)).fetchall()
    return [dict(r) for r in rows]


def chat_messages(conv: dict) -> list[dict]:
    """The part of a conversation the MODEL should see again when it is resumed."""
    return [{"role": m["role"], "content": m["content"]}
            for m in conv.get("messages", []) if m.get("kind") == "chat"]


def search(text: str, limit: int = 50) -> list[dict]:
    """Find past messages containing `text` (case-insensitive), newest first."""
    like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with _db() as db:
        rows = db.execute(
            """SELECT c.id, c.title, m.role, m.kind, m.ts, m.content
                 FROM messages m JOIN conversations c ON c.id = m.conversation_id
                WHERE m.content LIKE ? ESCAPE '\\'
                ORDER BY m.ts DESC LIMIT ?""", (like, limit)).fetchall()
    return [dict(r) for r in rows]


# ----------------------------------------------------------------------------- migration
def _import_json(conn: sqlite3.Connection) -> None:
    """Import the old ./history/*.json files once, then move them to ./history/imported/."""
    files = sorted(HISTORY_DIR.glob("*.json")) if HISTORY_DIR.is_dir() else []
    if not files:
        return
    done_dir = HISTORY_DIR / "imported"
    done_dir.mkdir(exist_ok=True)
    imported = 0
    for p in files:
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
            cid = _check_id(c["id"])
            with conn:                                  # one transaction per conversation
                if conn.execute("SELECT 1 FROM conversations WHERE id = ?", (cid,)).fetchone():
                    pass                                # already there: just move the file
                else:
                    now = _now()
                    conn.execute("INSERT INTO conversations(id, title, created, updated, cwd) "
                                 "VALUES (?,?,?,?,?)",
                                 (cid, c.get("title", "Imported chat"), c.get("created", now),
                                  c.get("updated", now), c.get("cwd", "")))
                    conn.executemany(
                        "INSERT INTO messages(conversation_id, seq, kind, role, label, content, ts) "
                        "VALUES (?,?,?,?,?,?,?)",
                        [(cid, i, m.get("kind", "chat"), m.get("role", "user"), m.get("label", ""),
                          m.get("content", ""), m.get("ts", now))
                         for i, m in enumerate(c.get("messages", []))])
                    imported += 1
            shutil.move(str(p), str(done_dir / p.name))
        except Exception as e:                          # a broken file never blocks start-up
            print(f"[history] could not import {p.name}: {e} (left in place)")
    if imported:
        print(f"[history] imported {imported} old conversation(s) into {HISTORY_DB.name}; "
              f"the JSON files were moved to {done_dir}")


# ----------------------------------------------------------------------------- CLI
if __name__ == "__main__":
    import sys
    args = sys.argv[1:]
    if args[:1] == ["--search"] and len(args) > 1:
        for r in search(" ".join(args[1:])):
            snippet = " ".join(r["content"].split())[:100]
            print(f"{r['ts']}  [{r['title']}]  {r['role']}: {snippet}")
    else:
        convs = list_conversations()
        with _db() as db:
            n = db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        print(f"{HISTORY_DB}: {len(convs)} conversation(s), {n} message(s)")
        for c in convs[:20]:
            print(f"  {c['updated']}  {c['id']}  {c['count']:>3} msg  {c['title']}")
