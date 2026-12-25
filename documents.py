"""Attached files, on their way to the model: all of the text if there's room for it, or
the parts closest to the question."""
from __future__ import annotations

import re

from . import llm
from .reading import shrunk as photo  # noqa: F401  (worker.py makes photos fit with it)

PART = 4000                     # characters: what stands in for a page in a file without any
BIT = 900                       # and about this much is picked at a time


def unit(doc: dict) -> str:
    return "page" if doc["pages"] else "part"


def split(doc: dict) -> list[str]:
    """Its pages, or parts of about the same length."""
    return doc["text"].split("\f") if doc["pages"] else bits(doc["text"], PART)


def bits(text: str, size: int) -> list[str]:
    """Pieces of up to that size, cut at the ends of paragraphs, lines or words where possible."""
    out = []
    while len(text) > size:
        cut = next((at for sep in ("\n\n", "\n", " ") if (at := text.rfind(sep, size // 2, size)) > 0), size)
        out.append(text[:cut])
        text = text[cut:].lstrip("\n ")
    return out + [text] if text.strip() or not out else out


def closest(doc: dict, question: str, room: int) -> str:
    """The parts of a long document that share the most telling words with the question, in
    order. With nothing to go by, parts spread evenly over it."""
    what = unit(doc)
    all_ = [(page, bit) for page, text in enumerate(split(doc), 1) for bit in bits(text, BIT) if bit.strip()]
    stems = {w[:6] for w in re.findall(r"\w{3,}", question.lower())}
    low = [bit.lower() for _, bit in all_]
    rare = {s: 1 / n for s in stems if 0 < (n := sum(s in b for b in low)) < max(4, len(low) // 2)}
    score = [sum(v for s, v in rare.items() if s in b) for b in low]
    # The start says what it is. Equal scores: 0.618 steps never bunch up.
    order = [0] + sorted(range(1, len(all_)), key=lambda i: (-score[i], i * 0.618 % 1))
    pick = set()
    for i in order:
        cost = llm.tokens(all_[i][1]) + 8
        if cost > room:
            break
        room -= cost
        pick.add(i)
    out, last = [], None
    for i in sorted(pick):
        page, bit = all_[i]
        if last is not None and i != last + 1:
            out.append("[...]")
        if last is None or page != all_[last][0]:
            out.append(f"[{what.capitalize()} {page}]")
        out.append(bit)
        last = i
    return "\n".join(out)


def shown(docs: list[dict], question: str, room: int, more: bool = True) -> tuple[str, bool]:
    """(their text for the model, whether that's all of it). more: it can ask for other pages. Short ones first get what they need."""
    out, whole = {}, True
    for left, d in zip(range(len(docs), 0, -1), sorted(docs, key=lambda d: len(d["text"]))):
        share = room // left
        text = "\n".join(f"[Page {i}]\n{t}" for i, t in enumerate(split(d), 1)) if d["pages"] else d["text"]
        about = f"{d['pages']} pages" if d["pages"] else "text"
        if llm.tokens(text) > share:
            whole = False
            text = closest(d, question, share)
            about += f", too long to show whole: only the parts closest to the question" + (f". read_file gets any other {unit(d)}, 1 to {len(split(d))}" if more else "")
        room -= llm.tokens(text)
        out[d["n"]] = f"=== File {d['n']}: {d['name']} ({about}) ===\n{text}\n=== End of file {d['n']} ==="
    return "\n\n".join(out[n] for n in sorted(out)), whole
