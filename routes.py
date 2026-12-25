"""Pages.

    GET  /chat/                              a new chat
    GET  /chat/c/<id>                        a saved one
    GET  /chat/api/chats                     the list; ?q= searches titles and messages
    GET  /chat/api/chats/<id>                its messages
    POST /chat/api/chats/<id>/rename         {title}
    POST /chat/api/chats/<id>/delete
    GET  /chat/api/models                    what can be picked, and what searches the web
    POST /chat/api/send                      {chat_id?, text, files: [id], model, web: auto|always|reddit|off, think: 0|1|2}
    GET  /chat/api/messages/<id>/stream      an answer as it's written (server-sent events)
    POST /chat/api/messages/<id>/stop
    POST /chat/api/messages/<id>/retry       {model, web, think}: the last answer again
    POST /chat/api/messages/<id>/edit        {text, model, web, think}: a message of yours, changed, and a new answer.
                                             What came after the old one stays with the old one
    POST /chat/api/messages/<id>/pick        show the chat with this version of a message
    POST /chat/api/files/piece?id=&at=       a piece of a file: small, so no proxy's size limit matters
    POST /chat/api/files/done                {id, name}: that was all of it
    GET  /chat/api/files/<id>                the photo, or the text that was read
    POST /chat/api/files/<id>/delete         one that hasn't been sent
    GET  /chat/api/memory
    POST /chat/api/memory                    {text}
    POST /chat/api/memory/<id>               {text}; none takes it out
"""
from __future__ import annotations

import functools
import json
import os
import re
import time

from flask import Response, abort, current_app, jsonify, redirect, render_template, request

from . import llm, people, reading, render, web, worker
from . import nexus_chat_bp as bp
from .db import RUNNING, add_message, attached, connect, save, thread

APP_DIR = os.path.dirname(os.path.abspath(__file__))
WEB = ("auto", "always", "reddit", "off")
THINK = (0, 1, 2)               # Fast, Think, Deep
TEXT_MAX = 24000
PIECE = 700_000                 # bytes of a file at a time
FILES_MAX = 6                   # with one message
UNSENT = 20                     # files kept that never went with a message; the oldest go when a new one comes
STREAM_S = 50                   # then the page connects again, so no request is ever a long one


# --- whose, and who may ------------------------------------------------------------------------

def base_dir() -> str:
    return (current_app.config.get("CHAT_INSTANCE") or os.environ.get("CHAT_INSTANCE")
            or os.path.join(APP_DIR, "instance"))


def folder() -> str:
    """The folder of whoever is asking (people.py). Every route reads and writes only this."""
    who = current_app.config.get("PORTAL_ACCOUNT")
    if who is None:
        return people.folder(base_dir(), people.OWNER)      # standalone: one person
    account = who()
    if account is None:
        abort(401)                                          # logged out a moment ago
    return people.folder(base_dir(), account.id)


def guarded(f):
    @functools.wraps(f)
    def inner(*a, **k):
        check = current_app.config.get("CHAT_BROWSER_AUTH")
        try:
            ok = bool(check and check())
        except Exception:  # noqa: BLE001 (fail closed)
            ok = False
        if not ok:
            login = current_app.config.get("CHAT_LOGIN_URL")
            if callable(login) and request.method == "GET" and "/api/" not in request.path:
                return redirect(login(request.full_path))
            abort(403)
        return f(*a, **k)
    return inner


@bp.after_request
def _private(resp):
    if resp.mimetype in ("text/html", "application/json", "text/event-stream"):
        resp.headers["Cache-Control"] = "no-store"
    if resp.mimetype == "text/html":
        # Whatever an answer contains, the page loads nothing from, and sends nothing to, anywhere else.
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                                                   "img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
    return resp


def problem(text: str, code: int = 400):
    return jsonify(error=text), code


# --- what the page gets ------------------------------------------------------------------------

def shown(row) -> dict:
    out = {"id": row["id"], "role": row["role"], "text": row["content"], "status": row["status"]}
    if row["role"] == "assistant":
        sources = json.loads(row["sources"])
        out |= {"html": render.html(row["content"], sources), "note": row["note"], "steps": json.loads(row["steps"]),
                "sources": sources, "model": row["model"], "rev": row["rev"], "created": row["created"],
                "speed": round(row["tokens"] / row["seconds"]) if row["tokens"] and row["seconds"] else None}
    return out


def whole(conn, c) -> list[dict]:
    """The messages of the version of the chat on show. One of yours that has been changed
    knows its other versions."""
    rows = thread(conn, c["leaf"])
    files = attached(conn, rows)
    versions = {}
    for r in conn.execute("SELECT id, parent FROM messages WHERE chat_id = ? AND role = 'user' ORDER BY id", (c["id"],)):
        versions.setdefault(r["parent"], []).append(r["id"])
    return [{**shown(r), **({"files": files.get(r["id"], []), "versions": versions[r["parent"]]} if r["role"] == "user" else {})} for r in rows]


def one(conn, table: str, id_: int):
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (id_,)).fetchone()
    return row or abort(404)


@bp.get("/", defaults={"chat_id": None})
@bp.get("/c/<int:chat_id>")
@guarded
def page(chat_id):
    return render_template("chat/index.html", chat_id=chat_id)


@bp.get("/api/chats")
@guarded
def chats():
    q = " ".join((request.args.get("q") or "").split())
    sql, args = "SELECT id, title, updated FROM chats", ()
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        sql += (" WHERE title LIKE ? ESCAPE '\\' OR id IN (SELECT chat_id FROM messages WHERE content LIKE ? ESCAPE '\\')")
        args = (like, like)
    with connect(folder()) as conn:
        return jsonify(chats=[dict(r) for r in conn.execute(sql + " ORDER BY updated DESC LIMIT 300", args)])


@bp.get("/api/chats/<int:chat_id>")
@guarded
def chat(chat_id):
    where = folder()
    with connect(where) as conn:
        one(conn, "chats", chat_id)
        rows = conn.execute("SELECT * FROM messages WHERE chat_id = ? AND status IN (?, ?)", (chat_id, *RUNNING)).fetchall()
    for r in rows:
        worker.tidy(where, r)
    with connect(where) as conn:
        c = one(conn, "chats", chat_id)
        messages = whole(conn, c)
    return jsonify(id=c["id"], title=c["title"], model=c["model"], web=c["web"], think=c["think"],
                   summary=render.html(c["summary"]) if c["summary"] else "", summary_to=c["summary_to"], messages=messages)


@bp.post("/api/chats/<int:chat_id>/rename")
@guarded
def rename(chat_id):
    title = " ".join(str((request.get_json(silent=True) or {}).get("title") or "").split())[:120]
    if not title:
        return problem("Give it a name")
    with connect(folder()) as conn:
        one(conn, "chats", chat_id)
        conn.execute("UPDATE chats SET title = ?, named = 1 WHERE id = ?", (title, chat_id))
    return jsonify(title=title)


@bp.post("/api/chats/<int:chat_id>/delete")
@guarded
def delete(chat_id):
    with connect(folder()) as conn:
        conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))      # an answer being written notices and ends
    return jsonify(ok=True)


@bp.get("/api/models")
@guarded
def models():
    try:
        found = llm.models()
    except llm.ModelError as exc:
        return jsonify(models=[], default="", search=web.providers()[0], error=str(exc))
    return jsonify(models=found, default=llm.default_model(found), search=web.providers()[0])


# --- asking ------------------------------------------------------------------------------------

def choice(data: dict) -> tuple[str, str, int]:
    """The model, web and thinking settings asked for, if they exist."""
    found = llm.models()
    model = data.get("model")
    return (model if any(m["name"] == model for m in found) else llm.default_model(found),
            data.get("web") if data.get("web") in WEB else "auto", int(data["think"]) if data.get("think") in THINK else 0)


def busy(where: str, conn, chat_id: int) -> bool:
    rows = conn.execute("SELECT * FROM messages WHERE chat_id = ? AND status IN (?, ?)", (chat_id, *RUNNING)).fetchall()
    return any([not worker.tidy(where, r) for r in rows])


def ask(conn, chat_id: int, parent: int, model: str, web_mode: str, think: int) -> int:
    reply = add_message(conn, chat_id, "assistant", parent=parent, status="queued", note="Starting", model=model, web=web_mode, think=think)
    conn.execute("UPDATE chats SET updated = ?, model = ?, web = ?, think = ? WHERE id = ?", (time.time(), model, web_mode, think, chat_id))
    show(conn, chat_id, reply)
    return reply


def show(conn, chat_id: int, leaf: int) -> None:
    """Make this the chat's last message. A summary that covers another version of it goes."""
    conn.execute("UPDATE chats SET leaf = ? WHERE id = ?", (leaf, chat_id))
    done = one(conn, "chats", chat_id)["summary_to"]
    if done and done not in {r["id"] for r in thread(conn, leaf)}:
        conn.execute("UPDATE chats SET summary = '', summary_to = 0 WHERE id = ?", (chat_id,))


def written(data: dict, files: bool) -> tuple[str, str]:
    """(your message, what's wrong with it)"""
    text = str(data.get("text") or "").strip()
    if not text and not files:
        return text, "Write something first"
    return text, f"That's too long: {len(text):,} characters, and the most is {TEXT_MAX:,}" if len(text) > TEXT_MAX else ""


@bp.post("/api/send")
@guarded
def send():
    data = request.get_json(silent=True) or {}
    files = data.get("files") or []
    if not isinstance(files, list) or len(files) > FILES_MAX or len(set(map(str, files))) != len(files) or not all(type(i) is int for i in files):
        return problem(f"Up to {FILES_MAX} files at a time")
    text, wrong = written(data, bool(files))
    if wrong:
        return problem(wrong)
    try:
        model, web_mode, think = choice(data)
    except llm.ModelError as exc:
        return problem(str(exc), 503)
    where, chat_id = folder(), data.get("chat_id")
    with connect(where) as conn:
        names = [r["name"] for i in files for r in conn.execute("SELECT name FROM files WHERE id = ? AND chat_id IS NULL", (i,))]
        if len(names) != len(files):
            return problem("One of those files is gone. Attach it again", 409)
        if chat_id is None:
            first = " ".join(text.split()) or ", ".join(names)
            title = first if len(first) <= 60 else first[:60].rsplit(" ", 1)[0] + "…"
            now = time.time()
            chat_id = conn.execute("INSERT INTO chats (title, created, updated) VALUES (?, ?, ?)", (title, now, now)).lastrowid
        else:
            if not isinstance(chat_id, int):
                abort(400)
            one(conn, "chats", chat_id)
            if busy(where, conn, chat_id):
                return problem("It's still answering", 409)
        mine = add_message(conn, chat_id, "user", text, parent=one(conn, "chats", chat_id)["leaf"], files=json.dumps(files))
        for i in files:
            conn.execute("UPDATE files SET chat_id = ? WHERE id = ?", (chat_id, i))
        reply = ask(conn, chat_id, mine, model, web_mode, think)
        c = one(conn, "chats", chat_id)
        out = {"chat_id": chat_id, "title": c["title"], "messages": whole(conn, c)[-2:]}
    worker.start(where, reply)
    return jsonify(out)


@bp.post("/api/messages/<int:message_id>/stop")
@guarded
def stop(message_id):
    with connect(folder()) as conn:
        one(conn, "messages", message_id)
        conn.execute("UPDATE messages SET stop = 1 WHERE id = ?", (message_id,))
    return jsonify(ok=True)


@bp.post("/api/messages/<int:message_id>/retry")
@guarded
def retry(message_id):
    try:
        model, web_mode, think = choice(request.get_json(silent=True) or {})
    except llm.ModelError as exc:
        return problem(str(exc), 503)
    where = folder()
    with connect(where) as conn:
        old = one(conn, "messages", message_id)
        last = one(conn, "chats", old["chat_id"])["leaf"]
        if old["role"] != "assistant" or last != message_id:
            return problem("Only the last answer can be tried again", 409)
        if busy(where, conn, old["chat_id"]):
            return problem("It's still answering", 409)
        conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        reply = ask(conn, old["chat_id"], old["parent"], model, web_mode, think)
        out = shown(one(conn, "messages", reply))
    worker.start(where, reply)
    return jsonify(message=out)


@bp.post("/api/messages/<int:message_id>/edit")
@guarded
def edit(message_id):
    data = request.get_json(silent=True) or {}
    try:
        model, web_mode, think = choice(data)
    except llm.ModelError as exc:
        return problem(str(exc), 503)
    where = folder()
    with connect(where) as conn:
        old = one(conn, "messages", message_id)
        text, wrong = written(data, old["files"] != "[]")
        if old["role"] != "user":
            wrong = "Only your own messages can be changed"
        if wrong:
            return problem(wrong)
        if busy(where, conn, old["chat_id"]):
            return problem("It's still answering", 409)
        mine = add_message(conn, old["chat_id"], "user", text, parent=old["parent"], files=old["files"])
        reply = ask(conn, old["chat_id"], mine, model, web_mode, think)
    worker.start(where, reply)
    return jsonify(ok=True)


@bp.post("/api/messages/<int:message_id>/pick")
@guarded
def pick(message_id):
    where = folder()
    with connect(where) as conn:
        row = one(conn, "messages", message_id)
        if busy(where, conn, row["chat_id"]):
            return problem("It's still answering", 409)
        leaf = message_id
        while after := conn.execute("SELECT MAX(id) FROM messages WHERE chat_id = ? AND parent = ?", (row["chat_id"], leaf)).fetchone()[0]:
            leaf = after
        show(conn, row["chat_id"], leaf)
    return jsonify(ok=True)


# --- files -------------------------------------------------------------------------------------

def upload(where: str, id_) -> str:
    if not re.fullmatch(r"[0-9a-f]{16}", str(id_ or "")):
        abort(400)
    return os.path.join(where, "run", f"up-{id_}")


@bp.post("/api/files/piece")
@guarded
def piece():
    where, at = folder(), request.args.get("at", type=int)
    path = upload(where, request.args.get("id"))
    if request.mimetype != "application/octet-stream" or not 0 < (request.content_length or 0) <= PIECE or at is None:
        abort(400)
    if at + request.content_length > reading.SIZE_MAX:
        return problem(f"That's too big: the most is {reading.SIZE_MAX // 1024 ** 2} MB", 413)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    if at == 0:                                     # what's left of uploads that never finished
        old = sorted((os.path.join(where, "run", n) for n in os.listdir(os.path.join(where, "run")) if n.startswith("up-")), key=os.path.getmtime)
        for p in old[:-UNSENT]:
            os.remove(p)
    if at != (os.path.getsize(path) if os.path.exists(path) else 0):
        return problem("The upload got mixed up. Try again", 409)
    with open(path, "ab") as fh:
        fh.write(request.get_data())
    return jsonify(ok=True)


@bp.post("/api/files/done")
@guarded
def uploaded():
    data = request.get_json(silent=True) or {}
    where = folder()
    path = upload(where, data.get("id"))
    name = re.sub(r"[\x00-\x1f\x7f\[\]]", "", re.split(r"[\\/]", str(data.get("name") or ""))[-1]).strip()[:120] or "File"
    if not os.path.exists(path):
        return problem("The upload got mixed up. Try again", 409)
    try:
        found = reading.read(path)
        if found["kind"] == "photo" and not llm.eyes():
            return problem("None of the models here can see photos", 409)
    except reading.Unreadable as exc:
        return problem(str(exc))
    except llm.ModelError as exc:
        return problem(str(exc), 503)
    finally:
        os.remove(path)
    with connect(where) as conn:
        conn.execute("DELETE FROM files WHERE chat_id IS NULL AND id NOT IN (SELECT id FROM files WHERE chat_id IS NULL ORDER BY id DESC LIMIT ?)", (UNSENT - 1,))
        id_ = conn.execute("INSERT INTO files (name, kind, data, text, pages, created) VALUES (?, ?, ?, ?, ?, ?)",
                           (name, found["kind"], found.get("data"), found.get("text") or "", found.get("pages") or 0, time.time())).lastrowid
    return jsonify(id=id_, name=name, kind=found["kind"], pages=found.get("pages") or 0)


@bp.get("/api/files/<int:file_id>")
@guarded
def file(file_id):
    with connect(folder()) as conn:
        f = one(conn, "files", file_id)
    if f["kind"] == "photo":
        resp = Response(f["data"], mimetype="image/jpeg")
        resp.headers["Cache-Control"] = "private, max-age=86400"
    else:
        text = f["text"] if not f["pages"] else "\n\n".join(f"--- Page {i} ---\n\n{t}" for i, t in enumerate(f["text"].split("\f"), 1))
        resp = Response(text, content_type="text/plain; charset=utf-8")
        resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@bp.post("/api/files/<int:file_id>/delete")
@guarded
def file_delete(file_id):
    with connect(folder()) as conn:
        conn.execute("DELETE FROM files WHERE id = ? AND chat_id IS NULL", (file_id,))
    return jsonify(ok=True)


# --- memory ------------------------------------------------------------------------------------

def memories(conn):
    return jsonify(items=[dict(r) for r in conn.execute("SELECT id, text FROM memory ORDER BY id")], longest=worker.MEMORY_LEN)


@bp.get("/api/memory")
@guarded
def memory():
    with connect(folder()) as conn:
        return memories(conn)


@bp.post("/api/memory", defaults={"memory_id": None})
@bp.post("/api/memory/<int:memory_id>")
@guarded
def memory_save(memory_id):
    text = " ".join(str((request.get_json(silent=True) or {}).get("text") or "").split())
    if len(text) > worker.MEMORY_LEN:
        return problem(f"Keep each one under {worker.MEMORY_LEN} characters")
    with connect(folder()) as conn:
        if memory_id is not None:
            one(conn, "memory", memory_id)
            if text:
                conn.execute("UPDATE memory SET text = ? WHERE id = ?", (text, memory_id))
            else:
                conn.execute("DELETE FROM memory WHERE id = ?", (memory_id,))
        elif text:
            if conn.execute("SELECT COUNT(*) FROM memory").fetchone()[0] >= worker.MEMORY_MAX:
                return problem(f"That's full: the most is {worker.MEMORY_MAX}")
            conn.execute("INSERT INTO memory (text, created) VALUES (?, ?)", (text, time.time()))
        return memories(conn)


@bp.get("/api/messages/<int:message_id>/stream")
@guarded
def stream(message_id):
    where = folder()
    with connect(where) as conn:
        one(conn, "messages", message_id)

    def follow():
        rev, quiet, end = None, 0.0, time.monotonic() + STREAM_S
        yield "retry: 400\n\n"
        while time.monotonic() < end:
            with connect(where) as conn:
                row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
                c = conn.execute("SELECT title, summary_to FROM chats WHERE id = ?", (row["chat_id"],)).fetchone() if row else None
            if row is None:
                yield "event: gone\ndata: {}\n\n"
                return
            if row["rev"] != rev:
                rev, quiet = row["rev"], 0.0
                yield f"data: {json.dumps({**shown(row), 'title': c['title'], 'compacted': bool(c['summary_to'])}, ensure_ascii=False)}\n\n"
                if row["status"] not in RUNNING:
                    return
            elif quiet >= 5:
                quiet = 0.0
                if not worker.tidy(where, row):
                    yield ": still here\n\n"
            time.sleep(0.12)
            quiet += 0.12

    return Response(follow(), mimetype="text/event-stream", headers={"X-Accel-Buffering": "no"})
