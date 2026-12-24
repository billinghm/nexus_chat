"""SQLite storage, one database per folder (people.py): <folder>/chat.db.

    chats       a conversation: title, and the model, web and thinking settings it last used
    messages    what you wrote, and the answers. An answer's row is made before the
                model starts, and the job (worker.py) fills it in as it goes:
                  status   queued | working | done | stopped | error
                  note     what it's doing right now, or what went wrong
                  steps    JSON: the searches made and pages read
                  sources  JSON: [{n, title, url}], what [1] in the answer points at
                  rev      goes up with every change, so the page knows to redraw
                  stop     1 once you've pressed Stop
"""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    named INTEGER NOT NULL DEFAULT 0,       -- 1: titled by the model or by hand
    model TEXT,
    web TEXT NOT NULL DEFAULT 'auto',
    think INTEGER NOT NULL DEFAULT 0,       -- 0 Fast, 1 Think, 2 Deep
    created REAL NOT NULL,
    updated REAL NOT NULL,
    summary TEXT NOT NULL DEFAULT '',       -- of the messages up to summary_to, which the model no longer gets
    summary_to INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS chats_updated ON chats(updated);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL,                     -- user | assistant
    content TEXT NOT NULL DEFAULT '',
    model TEXT,
    web TEXT,
    think INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'done',
    note TEXT NOT NULL DEFAULT '',
    steps TEXT NOT NULL DEFAULT '[]',
    sources TEXT NOT NULL DEFAULT '[]',
    tokens INTEGER,
    seconds REAL,
    rev INTEGER NOT NULL DEFAULT 0,
    stop INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
"""
ADDED = {"summary": "TEXT NOT NULL DEFAULT ''", "summary_to": "INTEGER NOT NULL DEFAULT 0"}      # to chats, since the first version
RUNNING = ("queued", "working")
_made: set[str] = set()              # databases this process has already checked the tables of


def path(folder: str) -> str:
    return os.path.join(folder, "chat.db")


@contextlib.contextmanager
def connect(folder: str):
    """A connection that commits if the block succeeds. Makes the database the first time."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    new = not os.path.exists(path(folder))
    conn = sqlite3.connect(path(folder), timeout=15)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if new:
            conn.execute("PRAGMA journal_mode = WAL")
        if new or path(folder) not in _made:
            conn.executescript(SCHEMA)
            have = {r["name"] for r in conn.execute("PRAGMA table_info(chats)")}
            for name, kind in ADDED.items():
                if name not in have:
                    try:
                        conn.execute(f"ALTER TABLE chats ADD COLUMN {name} {kind}")
                    except sqlite3.OperationalError as exc:     # another process just did
                        if "duplicate column" not in str(exc):
                            raise
            _made.add(path(folder))
        with conn:
            yield conn
    finally:
        conn.close()


def add_message(conn, chat_id: int, role: str, content: str = "", **more) -> int:
    now = time.time()
    row = {"chat_id": chat_id, "role": role, "content": content, "created": now, "updated": now, **more}
    return conn.execute(f"INSERT INTO messages ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                        tuple(row.values())).lastrowid


def save(conn, message_id: int, **change) -> bool:
    """Change an answer; False if it's gone (its chat was deleted)."""
    for key in ("steps", "sources"):
        if key in change:
            change[key] = json.dumps(change[key], ensure_ascii=False)
    change["updated"] = time.time()
    return conn.execute(f"UPDATE messages SET {', '.join(f'{k} = ?' for k in change)}, rev = rev + 1 WHERE id = ?",
                        (*change.values(), message_id)).rowcount == 1
