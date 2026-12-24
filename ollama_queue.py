"""Take turns at the local model (Ollama) shared by the apps on one machine.

One GPU holds one copy of the model, and a request that asks for a different
context size makes Ollama reload it, so the apps that share it agree
on two things, through this file:

    NUM_CTX              one context size for everyone (OLLAMA_NUM_CTX overrides);
                         12288 fits the longest prompts seen (about 8,600 tokens
                         plus the answer) and still fits the 7B model on a 6 GB GPU
    NUM_GPU              how many layers go on the graphics card: 99, all of them
                         (OLLAMA_NUM_GPU overrides; set it empty to let Ollama decide)
    send(post, url, body)  send a request with both, and again with Ollama deciding if
                         the model didn't fit the card
    check_fit(reply)     raise if Ollama silently cut the prompt to fit
    with turn(app, what, on_wait=...):
        send(requests.post, f"{OLLAMA_URL}/api/generate", {...}, timeout=...)

turn() waits, first come first served, until no other app is using the model,
calling on_wait(note) whenever who's ahead changes (note is None once it's this
caller's turn), so each app can say "waiting for the local model: Notes is
summarising a page". The HTTP timeout only starts once the turn does.
state() says who is using it and who's waiting, for any app to show.

Each app keeps its own identical copy, so it still runs alone. Where there's
no fcntl (Windows) or the queue folder can't be written, turn() doesn't wait at
all and everything works as before. The queue is a folder of small JSON files
plus one lock file: OLLAMA_QUEUE_DIR, default ~/.cache/ollama-queue. A process
that dies drops its lock with it and its entry is ignored.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager

try:
    import fcntl
except ImportError:          # Windows: no queue, no waiting
    fcntl = None

VERSION = 1
NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX") or 12288)
# Left to itself Ollama keeps a margin, and puts part of a model that would only just fit
# on the processor. That made the 7B model write 7 tokens a second instead of 55.
_gpu = os.environ.get("OLLAMA_NUM_GPU", "99").strip()
NUM_GPU = int(_gpu) if _gpu.lstrip("-").isdigit() else None
POLL_S = 1.0
STALE_S = 30                 # a waiter that hasn't checked in this long is gone


def send(post, url: str, body: dict, **kw):
    """post(url, json=body, **kw) (post is requests.post), with the shared context size and
    the whole model on the graphics card. If that fails on Ollama's side, the card hadn't
    the room: once more, with Ollama deciding how much goes on it."""
    options = {**(body.get("options") or {}), "num_ctx": NUM_CTX}
    if NUM_GPU is not None:
        r = post(url, json={**body, "options": {**options, "num_gpu": NUM_GPU}}, **kw)
        if r.status_code < 500:
            return r
    return post(url, json={**body, "options": options}, **kw)


def check_fit(reply: dict) -> None:
    """Ollama cuts a prompt longer than the context without saying so (only its
    log does); its reply then counts a full context of prompt tokens. Raise
    rather than act on an answer to half a question."""
    n = reply.get("prompt_eval_count") or 0
    if n >= NUM_CTX - 1:
        raise RuntimeError(f"the input was too long for the local model ({n} tokens, limit {NUM_CTX}) and was cut short")


class Busy(RuntimeError):
    """Raised by turn(max_wait=...) when the model stayed in use too long."""


def queue_dir() -> str:
    return os.environ.get("OLLAMA_QUEUE_DIR") or os.path.join(os.path.expanduser("~"), ".cache", "ollama-queue")


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError, ValueError, TypeError):
        return True          # someone else's process, or can't tell: keep it
    return True


def _write(path: str, data: dict) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def _entries(d: str) -> list[dict]:
    out, now = [], time.time()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    for fn in names:
        if not fn.endswith(".json"):
            continue
        path = os.path.join(d, fn)
        try:
            with open(path, encoding="utf-8") as fh:
                e = json.load(fh)
        except (OSError, ValueError):
            continue
        gone = not _alive(e.get("pid")) or (e.get("state") == "waiting" and now - (e.get("beat") or 0) > STALE_S)
        if gone:
            try:
                os.remove(path)
            except OSError:
                pass
            continue
        out.append(e)
    return sorted(out, key=lambda e: (e.get("since") or 0, e.get("id") or ""))


def state() -> dict:
    """{"running": entry or None, "waiting": [entries, first in line first]}.
    An entry is {"app", "what", "since", "started"?, "state", "pid", "id"}."""
    es = _entries(queue_dir())
    running = [e for e in es if e.get("state") == "running"]
    return {"running": running[0] if running else None, "waiting": [e for e in es if e.get("state") == "waiting"]}


def _ago(t) -> str:
    s = max(0, int(time.time() - (t or time.time())))
    return f"{s} s" if s < 90 else f"{round(s / 60)} min"


def describe(note: dict | None) -> str:
    """A line for the page: what this caller is waiting behind."""
    if not note:
        return ""
    r, ahead = note.get("running"), note.get("ahead") or []
    if r:
        msg = f"Waiting for the local model: {r.get('app')} is {r.get('what') or 'using it'} ({_ago(r.get('started'))} so far)"
    else:
        msg = "Waiting for the local model"
    others = [e for e in ahead if e is not r]
    if others:
        msg += f"; next in line: {', '.join(dict.fromkeys(e.get('app') or '?' for e in others))}"
    return msg


@contextmanager
def turn(app: str, what: str = "", on_wait=None, max_wait: float | None = None):
    """Hold the model for the body of the with-block. See the module docstring."""
    d = queue_dir()
    lockf = None
    if fcntl is not None:
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
            lockf = open(os.path.join(d, "lock"), "a+")
        except OSError:
            lockf = None
    if lockf is None:
        yield
        return
    me = {"v": VERSION, "id": uuid.uuid4().hex[:12], "app": app, "what": what, "pid": os.getpid(),
          "since": time.time(), "beat": time.time(), "state": "waiting"}
    path = os.path.join(d, f"{me['pid']}-{me['id']}.json")
    told, held = None, False
    try:
        try:
            _write(path, me)
        except OSError:
            path = None
        t0 = time.monotonic()
        while True:
            es = _entries(d)
            ahead = [e for e in es if e.get("id") != me["id"] and e.get("state") == "waiting"
                     and (e.get("since") or 0, e.get("id") or "") < (me["since"], me["id"])]
            if not ahead or path is None:
                try:
                    fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held = True
                    break
                except OSError:
                    pass
            running = next((e for e in es if e.get("state") == "running"), None)
            note = {"running": running, "ahead": ahead + ([running] if running else [])}
            key = ((running or {}).get("id"), tuple(e.get("id") for e in ahead))
            if on_wait and key != told:
                told = key
                on_wait(note)
            if max_wait is not None and time.monotonic() - t0 > max_wait:
                raise Busy(describe(note).replace("Waiting for", "Gave up waiting for", 1))
            time.sleep(POLL_S)
            me["beat"] = time.time()
            if path:
                try:
                    _write(path, me)
                except OSError:
                    pass
        me.update(state="running", started=time.time())
        if path:
            try:
                _write(path, me)
            except OSError:
                pass
        if on_wait and told is not None:
            on_wait(None)
        yield
    finally:
        if held:
            try:
                fcntl.flock(lockf, fcntl.LOCK_UN)
            except OSError:
                pass
        lockf.close()
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
