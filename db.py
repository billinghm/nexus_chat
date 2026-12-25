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
                Changing a message you sent keeps the old one: both have the same parent,
                the message before them. chats.leaf is the last message of the version
                on show, and thread() walks up from it.
    files       photos (as JPEG) and the text of documents you attached. One without a
                chat hasn't been sent yet. messages.files lists which came with it.
    memory      what the model is told in every chat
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
    summary_to INTEGER NOT NULL DEFAULT 0,
    leaf INTEGER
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
    updated REAL NOT NULL,
    parent INTEGER,
    files TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER REFERENCES chats(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,                     -- photo | file
    data BLOB,                              -- a photo
    text TEXT NOT NULL DEFAULT '',          -- a document's, its pages separated by form feeds; or the words in a photo
    pages INTEGER NOT NULL DEFAULT 0,       -- 0: it has none
    seen TEXT NOT NULL DEFAULT '',          -- what a model that can see said is in the photo, for one that can't
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS files_chat ON files(chat_id);
CREATE TABLE IF NOT EXISTS memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    created REAL NOT NULL
);
"""
# Columns since the first version.
ADDED = {"chats": {"summary": "TEXT NOT NULL DEFAULT ''", "summary_to": "INTEGER NOT NULL DEFAULT 0", "leaf": "INTEGER"},
         "messages": {"parent": "INTEGER", "files": "TEXT NOT NULL DEFAULT '[]'"}}
RUNNING = ("queued", "working")
_made: set[str] = set()              # databases this process has already checked the tables of


def path(folder: str) -> str:
    return os.path.join(folder, "chat.db")


def upgrade(conn) -> None:
    """Add what a database from an earlier version lacks. Nobody else sees it half done."""
    def missing():
        return [(table, name, kind) for table, columns in ADDED.items() for name, kind in columns.items()
                if name not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}]
    if not missing():
        return
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        todo = missing()
        for table, name, kind in todo:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        if ("messages", "parent", "INTEGER") in todo:       # before, a chat was one line of messages
            conn.execute("UPDATE messages SET parent = (SELECT MAX(id) FROM messages m WHERE m.chat_id = messages.chat_id AND m.id < messages.id)")
            conn.execute("UPDATE chats SET leaf = (SELECT MAX(id) FROM messages WHERE chat_id = chats.id)")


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
            upgrade(conn)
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


def thread(conn, leaf: int | None) -> list:
    """The messages from the first one down to this one."""
    return conn.execute("WITH RECURSIVE up(id, parent) AS (SELECT id, parent FROM messages WHERE id = ? "
                        "UNION SELECT m.id, m.parent FROM messages m JOIN up ON m.id = up.parent) "
                        "SELECT m.* FROM messages m JOIN up USING (id) ORDER BY m.id", (leaf,)).fetchall()


def attached(conn, rows, columns: str = "id, name, kind, pages") -> dict[int, list[dict]]:
    """{message id: its files}, each with its number: photo 1, photo 2, file 1..."""
    out, count = {}, {}
    for row in rows:
        for i in json.loads(row["files"]):
            f = conn.execute(f"SELECT {columns} FROM files WHERE id = ?", (i,)).fetchone()
            if f:
                count[f["kind"]] = count.get(f["kind"], 0) + 1
                out.setdefault(row["id"], []).append({**dict(f), "n": count[f["kind"]]})
    return out


def save(conn, message_id: int, **change) -> bool:
    """Change an answer; False if it's gone (its chat was deleted)."""
    for key in ("steps", "sources"):
        if key in change:
            change[key] = json.dumps(change[key], ensure_ascii=False)
    change["updated"] = time.time()
    return conn.execute(f"UPDATE messages SET {', '.join(f'{k} = ?' for k in change)}, rev = rev + 1 WHERE id = ?",
                        (*change.values(), message_id)).rowcount == 1
