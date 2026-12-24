"""Pages.

    GET  /chat/                              a new chat
    GET  /chat/c/<id>                        a saved one
    GET  /chat/api/chats                     the list; ?q= searches titles and messages
    GET  /chat/api/chats/<id>                its messages
    POST /chat/api/chats/<id>/rename         {title}
    POST /chat/api/chats/<id>/delete
    GET  /chat/api/models                    what can be picked, and what searches the web
    POST /chat/api/send                      {chat_id?, text, model, web: auto|always|reddit|off, think: 0|1|2}
    GET  /chat/api/messages/<id>/stream      an answer as it's written (server-sent events)
    POST /chat/api/messages/<id>/stop
    POST /chat/api/messages/<id>/retry       {model, web, think}: the last answer again
"""
from __future__ import annotations

import functools
import json
import os
import time

from flask import Response, abort, current_app, jsonify, redirect, render_template, request

from . import llm, people, render, web, worker
from . import nexus_chat_bp as bp
from .db import RUNNING, add_message, connect, save

APP_DIR = os.path.dirname(os.path.abspath(__file__))
WEB = ("auto", "always", "reddit", "off")
THINK = (0, 1, 2)               # Fast, Think, Deep
TEXT_MAX = 24000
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
                "sources": sources, "model": row["model"], "rev": row["rev"],
                "speed": round(row["tokens"] / row["seconds"]) if row["tokens"] and row["seconds"] else None}
    return out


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
        c = one(conn, "chats", chat_id)
        rows = conn.execute("SELECT * FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()
    if any([worker.tidy(where, r) for r in rows]):
        with connect(where) as conn:
            rows = conn.execute("SELECT * FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()
    return jsonify(id=c["id"], title=c["title"], model=c["model"], web=c["web"], think=c["think"],
                   summary=render.html(c["summary"]) if c["summary"] else "", summary_to=c["summary_to"], messages=[shown(r) for r in rows])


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
    row = conn.execute("SELECT * FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT 1", (chat_id,)).fetchone()
    return bool(row and row["status"] in RUNNING) and not worker.tidy(where, row)


def ask(where: str, conn, chat_id: int, model: str, web_mode: str, think: int) -> int:
    conn.execute("UPDATE chats SET updated = ?, model = ?, web = ?, think = ? WHERE id = ?", (time.time(), model, web_mode, think, chat_id))
    return add_message(conn, chat_id, "assistant", status="queued", note="Starting", model=model, web=web_mode, think=think)


@bp.post("/api/send")
@guarded
def send():
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()
    if not text:
        return problem("Write something first")
    if len(text) > TEXT_MAX:
        return problem(f"That's too long: {len(text):,} characters, and the most is {TEXT_MAX:,}")
    try:
        model, web_mode, think = choice(data)
    except llm.ModelError as exc:
        return problem(str(exc), 503)
    where, chat_id = folder(), data.get("chat_id")
    with connect(where) as conn:
        if chat_id is None:
            first = " ".join(text.split())
            title = first if len(first) <= 60 else first[:60].rsplit(" ", 1)[0] + "…"
            now = time.time()
            chat_id = conn.execute("INSERT INTO chats (title, created, updated) VALUES (?, ?, ?)", (title, now, now)).lastrowid
        else:
            if not isinstance(chat_id, int):
                abort(400)
            one(conn, "chats", chat_id)
            if busy(where, conn, chat_id):
                return problem("It's still answering", 409)
        mine = add_message(conn, chat_id, "user", text)
        reply = ask(where, conn, chat_id, model, web_mode, think)
        out = {"chat_id": chat_id, "title": one(conn, "chats", chat_id)["title"],
               "messages": [shown(one(conn, "messages", i)) for i in (mine, reply)]}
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
        last = conn.execute("SELECT MAX(id) FROM messages WHERE chat_id = ?", (old["chat_id"],)).fetchone()[0]
        if old["role"] != "assistant" or last != message_id:
            return problem("Only the last answer can be tried again", 409)
        if busy(where, conn, old["chat_id"]):
            return problem("It's still answering", 409)
        conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        reply = ask(where, conn, old["chat_id"], model, web_mode, think)
        out = shown(one(conn, "messages", reply))
    worker.start(where, reply)
    return jsonify(message=out)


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
