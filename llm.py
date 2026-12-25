"""Talking to Ollama."""
from __future__ import annotations

import json
import re
import time

import requests

from . import settings
from .ollama_queue import NUM_CTX

ANSWER = 2400                   # the most tokens in one reply; kept free in the context
THINKING = {0: 0, 1: 2600, 2: 12600}    # and this many more to think first: Fast, Think, Deep
WIDE = 10000                    # and this much more context for long documents, with a model small enough
SMALL = 3.6e9                   # bytes: that small
EYES_MAX = 5.5e9                # bytes: of the models that can see, one no bigger than this looks for the others
LOAD_TIMEOUT = 180              # a model read off a disk for the first time takes a while


class ModelError(Exception):
    pass


_models: tuple[float, str, list] = (0.0, "", [])


def models() -> list[dict]:
    """[{name, size, tools, thinks, sees, bytes}] of the models that can chat. Asked again every minute."""
    global _models
    url = settings.ollama_url()
    if _models[1] == url and time.monotonic() - _models[0] < 60:
        return _models[2]
    try:
        r = requests.get(f"{url}/api/tags", timeout=5)
        r.raise_for_status()
        found = []
        for m in r.json().get("models", []):
            show = requests.post(f"{url}/api/show", json={"model": m["name"]}, timeout=5)
            can = show.json().get("capabilities") or [] if show.ok else []
            if not can or "completion" in can:
                found.append({"name": m["name"], "size": (m.get("details") or {}).get("parameter_size") or "", "tools": "tools" in can, "thinks": "thinking" in can,
                              "sees": "vision" in can, "bytes": m.get("size") or 0})
    except (requests.RequestException, ValueError, KeyError):
        raise ModelError("The model server isn't answering") from None
    _models = (time.monotonic(), url, sorted(found, key=lambda m: m["name"]))
    return _models[2]


def no_thinking(model: str) -> bool | None:
    """For chat(think=...), when an answer should come straight away."""
    return False if any(m["name"] == model and m["thinks"] for m in models()) else None


def fits_card(model: str) -> bool:
    """Whether the whole model might go on the graphics card."""
    try:
        card = float(settings.get("CHAT_CARD_GB", "6"))
    except ValueError:
        card = 6.0
    return next((m["bytes"] for m in models() if m["name"] == model), 0) < card * 1e9


def eyes() -> str | None:
    """The model that looks at photos for one that can't see."""
    can = sorted((m for m in models() if m["sees"]), key=lambda m: m["bytes"])
    want = settings.get("CHAT_VISION_MODEL")
    if any(m["name"] == want for m in can):
        return want
    fits = [m for m in can if m["bytes"] <= EYES_MAX]
    return (fits[-1] if fits else can[0])["name"] if can else None


def default_model(found: list[dict]) -> str:
    names = [m["name"] for m in found]
    want = settings.get("CHAT_MODEL", settings.DEFAULT_MODEL)
    return want if want in names else (names[0] if names else want)


def tokens(text: str) -> int:
    """About how many tokens: 3.5 letters each in English, fewer in other alphabets."""
    plain = sum(ch < "\x80" for ch in text)
    return int(plain / 3.5 + (len(text) - plain) / 1.6) + 4


def _size(m: dict) -> int:
    return tokens(m.get("content") or "") + m.get("px", 0) // 1000 + (tokens(json.dumps(m["tool_calls"])) if m.get("tool_calls") else 0)


def context(think: int | None) -> int:
    """Deep gets a longer context for its thinking, so as much of the chat still fits. The
    model takes a few seconds to load again when this changes."""
    return NUM_CTX + max(0, THINKING[think or 0] - THINKING[1])


def fit(messages: list[dict], think: int = 0, more: list[dict] = (), ctx: int = 0) -> list[dict]:
    """The messages, cut to what the model can hold: the oldest go first, but never the
    instructions or what's happened since your last message; then web text is shortened.
    more: added after your last message, by the chat itself. ctx: as in chat()."""
    room = (ctx or context(think)) - ANSWER - THINKING[think] - 500
    last = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=0)
    messages = [dict(m) for m in (*messages, *more)]
    while sum(map(_size, messages)) > room and last > 1:
        del messages[1]
        last -= 1
        while last > 1 and messages[1]["role"] != "user":
            del messages[1]
            last -= 1
    while (over := sum(map(_size, messages)) - room) > 0:
        long = max((m for m in messages if m["role"] in ("tool", "user")), key=lambda m: len(m["content"]), default=None)
        if long is None or len(long["content"]) < 400:
            break
        keep = max(300, int(len(long["content"]) * max(0.3, 1 - over * 1.1 / _size(long))))
        long["content"] = long["content"][:keep] + "\n[cut short]"
    return messages


def chat(model: str, messages: list[dict], tools=None, think: int | None = None, limit: int = ANSWER, temperature: float = 0.5, ctx: int = 0):
    """Yields Ollama's pieces as they come: {"message": {content, thinking, tool_calls}, "done", ...}.
    think: 0 not at all, 1 or 2 how much room for it (Ollama itself only knows on and off);
    None for a model that can't be asked. ctx: the context to use, if not that level's own."""
    ctx = ctx or context(think)
    options = {"num_ctx": ctx, "num_predict": limit + THINKING[think or 0], "temperature": temperature}
    layers = settings.get("CHAT_NUM_GPU", "99")
    # Ollama is careful and leaves part of a model that would just fit off the card, which
    # makes it several times slower. Ask for all of it, and let Ollama decide if that fails.
    # Not for a model bigger than the card: each failed try throws out the loaded model, and
    # a big one takes a minute or more to load again.
    tries = [{**options, "num_gpu": int(layers)}] if layers.lstrip("-").isdigit() and fits_card(model) else []
    tries.append(options)
    messages = [{k: v for k, v in m.items() if k in ("role", "content", "images", "tool_calls", "tool_name")} for m in messages]
    for i, opts in enumerate(tries):
        body = {"model": model, "messages": messages, "stream": True, "options": opts}
        if tools:
            body["tools"] = tools
        if think is not None:
            body["think"] = bool(think)
        try:
            r = requests.post(f"{settings.ollama_url()}/api/chat", json=body, stream=True, timeout=(5, LOAD_TIMEOUT))
        except requests.Timeout:
            raise ModelError("The model took too long to start") from None
        except requests.RequestException:
            raise ModelError("The model server isn't answering") from None
        with r:
            if r.status_code >= 500 and i + 1 < len(tries):
                continue
            if r.status_code == 404:
                raise ModelError(f"{model} isn't installed any more")
            if not r.ok:
                raise ModelError(f"The model server answered with an error ({r.status_code})")
            try:
                for line in r.iter_lines():
                    if not line:
                        continue
                    piece = json.loads(line)
                    if piece.get("error"):
                        raise ModelError("The model stopped with an error")
                    if piece.get("done") and (piece.get("prompt_eval_count") or 0) >= ctx - 1:
                        raise ModelError("This chat has grown too long for the model")
                    yield piece
            except (requests.RequestException, ValueError):
                raise ModelError("The model stopped partway") from None
            return


CALL = re.compile(r"<tool_call>\s*(\{.*?\})\s*(?:</tool_call>|$)", re.S)


def calls_in_text(text: str, names) -> list[dict]:
    """Tool calls a small model wrote out as its answer instead of making."""
    bare = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    out = []
    for blob in CALL.findall(text) or ([bare] if bare.startswith("{") and bare.endswith("}") else []):
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("name") in names and isinstance(data.get("arguments"), dict):
            out.append({"function": {"name": data["name"], "arguments": data["arguments"]}})
    return out


def may_be_call(text: str) -> bool:
    """Whether the start of an answer looks like a written-out tool call: not shown until it's clear."""
    t = text.lstrip()
    return bool(t) and (t.startswith(("<tool_call", '{"name"', "```json\n{\"name\"")) or "<tool_call>".startswith(t[:11])
                        or '{"name"'.startswith(t[:7]))
