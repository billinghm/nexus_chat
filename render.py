"""An answer's Markdown as HTML that is safe to put on the page: no HTML of the
model's own, no pictures (fetching one would tell its site something), and links
that open in a new tab. [1] becomes a link to that source."""
from __future__ import annotations

import re
from html import escape

from markdown_it import MarkdownIt
from markdown_it.token import Token
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

NUMBER = re.compile(r"\[(\d{1,2})\]")


def _code(text: str, lang: str, _attrs) -> str:
    try:
        body = highlight(text, get_lexer_by_name(lang), HtmlFormatter(nowrap=True)) if lang else escape(text)
    except ClassNotFound:
        body = escape(text)
    return f'<pre data-lang="{escape(lang)}"><code>{body}</code></pre>'


def _sources(state) -> None:
    sources = state.env.get("sources") or {}
    for block in state.tokens:
        if block.type != "inline" or not sources:
            continue
        out, in_link = [], 0
        for t in block.children:
            in_link += (t.type == "link_open") - (t.type == "link_close")
            if t.type != "text" or in_link or not NUMBER.search(t.content):
                out.append(t)
                continue
            at = 0
            for m in NUMBER.finditer(t.content):
                s = sources.get(int(m.group(1)))
                if not s:
                    continue
                out.append(Token("text", "", 0, content=t.content[at:m.start()].rstrip(" ") if at < m.start() else ""))
                out.append(Token("html_inline", "", 0, content=(
                    f'<a class="ch-cite" href="{escape(s["url"])}" title="{escape(s["title"])}" target="_blank" '
                    f'rel="noopener noreferrer">{s["n"]}</a>')))
                at = m.end()
            out.append(Token("text", "", 0, content=t.content[at:]))
        block.children = out


def _link(self, tokens, idx, options, env):
    tokens[idx].attrSet("target", "_blank")
    tokens[idx].attrSet("rel", "noopener noreferrer")
    return self.renderToken(tokens, idx, options, env)


def _image(self, tokens, idx, options, env):
    return escape(tokens[idx].content)


md = MarkdownIt("commonmark", {"html": False, "highlight": _code, "breaks": True}).enable(["table", "strikethrough"])
md.core.ruler.push("sources", _sources)
md.add_render_rule("link_open", _link)
md.add_render_rule("image", _image)


def html(text: str, sources: list[dict] = ()) -> str:
    safe = {s["n"]: s for s in sources if str(s.get("url", "")).startswith(("http://", "https://"))}
    return md.render(text or "", {"sources": safe}).replace("<table>", '<div class="ch-table"><table>').replace("</table>", "</table></div>")
