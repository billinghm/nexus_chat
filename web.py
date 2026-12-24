"""The web, for the model: search, and the text of a page.

Search uses services made for programs: one you have a key for (settings.py), else
those that are free without one, in turn: Parallel, Exa, Wikipedia. Only the search
words leave this machine, never the chat.

A page is only text to the model, and could say anything. So a page can't make
the model fetch an address of its choosing (worker.py allows only addresses you
wrote or a search returned), and nothing here can reach this machine or the
network it's on: the address actually connected to must be a public one, checked
for every redirect as well.
"""
from __future__ import annotations

import ipaddress
import json
import re
import time
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

from . import settings

AGENT = "nexus-chat/1.0 (personal assistant; one page at a time)"
TIMEOUT = (6, 12)
MAX_BYTES = 3_000_000
MAX_REDIRECTS = 5
RESULTS = 5
TEXT = 1800                     # characters of each result, to the model
GAP = 1.5                       # seconds between searches: Parallel refuses two at once
SITE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}")


class WebError(Exception):
    """Something to tell the model and show on the page."""


# --- search ------------------------------------------------------------------------------------

def providers() -> list[str]:
    """Who to ask, in order: the next only if one doesn't answer or its limit is used up."""
    keyed = [name for name, key in (("Tavily", "TAVILY_API_KEY"), ("Ollama", "OLLAMA_API_KEY")) if settings.get(key)]
    return keyed + ["Parallel", "Exa", "Wikipedia"]


def split_site(query: str, site: str = "") -> tuple[str, str]:
    """The words, and the one site to look on (reddit.com), given apart or as site:reddit.com."""
    for word in re.findall(r"\bsite:(\S+)", query):
        site = site or word
    site = re.sub(r"^(https?://)?(www\.)?", "", site.strip().lower()).split("/")[0]
    return " ".join(re.sub(r"\bsite:\S+", "", query).split())[:300], site if SITE.fullmatch(site) else ""


def on_site(url: str, site: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return not site or host == site or host.endswith("." + site)


_last = 0.0


def search(query: str, site: str = "") -> tuple[list[dict], str]:
    """([{title, url, text}], best first; who found them). site: only there."""
    global _last
    query, site = split_site(query, site)
    time.sleep(max(0.0, _last + GAP - time.monotonic()))
    _last = time.monotonic()
    ask = {"Tavily": _tavily, "Ollama": _ollama, "Parallel": _parallel, "Exa": _exa, "Wikipedia": _wikipedia}
    answered = False
    for name in providers():
        try:
            found = [r for r in ask[name](query, site) if r["url"].startswith(("http://", "https://")) and on_site(r["url"], site)][:RESULTS]
        except (requests.RequestException, ValueError, KeyError, TypeError, IndexError, AttributeError):
            continue
        answered = True
        if found or (name == "Wikipedia" and not site):
            return found, name
    raise WebError(f"nothing was found on {site}" if site and answered else "no search service answered")


def _result(title, url, text) -> dict:
    return {"title": " ".join(str(title or url).split())[:200], "url": str(url or ""), "text": " ".join(str(text or "").split())[:TEXT]}


def _post(url: str, key: str, body: dict) -> dict:
    r = requests.post(url, json=body, headers={"Authorization": f"Bearer {key}", "User-Agent": AGENT}, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def _tavily(query, site):
    data = _post("https://api.tavily.com/search", settings.get("TAVILY_API_KEY"),
                 {"query": query, "max_results": RESULTS, "search_depth": "basic", "include_domains": [site] if site else []})
    return [_result(r.get("title"), r.get("url"), r.get("content")) for r in data["results"]]


def _ollama(query, site):
    data = _post("https://ollama.com/api/web_search", settings.get("OLLAMA_API_KEY"),
                 {"query": f"site:{site} {query}" if site else query, "max_results": RESULTS})
    return [_result(r.get("title"), r.get("url"), r.get("content")) for r in data["results"]]


def _tool(url: str, name: str, args: dict) -> str:
    """The text a tool of a public MCP server gives back. (MCP is how programs offer tools to
    models: a JSON-RPC call, answered as JSON or as one server-sent event.)"""
    r = requests.post(url, timeout=TIMEOUT, headers={"User-Agent": AGENT, "Accept": "application/json, text/event-stream"},
                      json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    r.raise_for_status()
    body = r.content.decode("utf-8", "replace")
    events = [line[5:] for line in body.splitlines() if line.startswith("data:")]
    result = json.loads(events[-1] if events else body)["result"]
    if result.get("isError"):               # a used-up limit comes back this way too
        raise ValueError("the tool refused")
    return result["content"][0]["text"]


def _parallel(query, site):
    words = f"site:{site} {query}" if site else query
    found = json.loads(_tool("https://search.parallel.ai/mcp", "web_search", {"objective": words, "search_queries": [words]}))["results"]
    return [_result(r.get("title"), r.get("url"), " ... ".join(r.get("excerpts") or [])) for r in found]


def _exa(query, site):
    query = f"{query} {site}".strip()
    text = _tool("https://mcp.exa.ai/mcp", "web_search_exa", {"query": query, "objective": query, "numResults": RESULTS})
    # Title: ... / URL: ... / Published: ... / Author: ... / Highlights: then text, for each result
    parts = re.split(r"(?:^|\n)Title: (.*)\nURL: (\S+)\n", text)[1:]
    return [_result(parts[i], parts[i + 1], re.sub(r"^(?:Published|Author|Highlights):.*\n?", "", parts[i + 2], flags=re.M))
            for i in range(0, len(parts), 3)]


def _wikipedia(query, site):
    if site and not site.endswith("wikipedia.org"):
        return []
    r = requests.get("https://en.wikipedia.org/w/api.php", timeout=TIMEOUT, headers={"User-Agent": AGENT}, params={
        "action": "query", "format": "json", "generator": "search", "gsrsearch": query, "gsrlimit": RESULTS,
        "prop": "extracts|info", "exintro": 1, "explaintext": 1, "exchars": 1100, "exlimit": RESULTS, "inprop": "url"})
    r.raise_for_status()
    pages = (r.json().get("query") or {}).get("pages") or {}
    return [_result(p.get("title"), p.get("fullurl"), p.get("extract")) for p in sorted(pages.values(), key=lambda p: p.get("index", 99))]


# --- reading a page ----------------------------------------------------------------------------

class _Private(Exception):
    pass


def is_public(ip: str) -> bool:
    address = ipaddress.ip_address(ip.split("%")[0])
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_global and not address.is_multicast


class _Checked:
    """A connection that hangs up, before sending anything, if it reached a private address.
    Checked on the socket itself: a name can't resolve to one address for the check and
    another for the request."""

    def _new_conn(self):
        sock = super()._new_conn()
        if not is_public(sock.getpeername()[0]):
            sock.close()
            raise _Private()
        return sock


class _HTTP(_Checked, HTTPConnection):
    pass


class _HTTPS(_Checked, HTTPSConnection):
    pass


class _HTTPPool(HTTPConnectionPool):
    ConnectionCls = _HTTP


class _HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _HTTPS


class _PublicOnly(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _HTTPPool, "https": _HTTPSPool}


def _get(url: str):
    s = requests.Session()
    s.trust_env = False                 # no proxy from the environment: it would do the connecting
    s.max_redirects = MAX_REDIRECTS
    s.mount("http://", _PublicOnly())
    s.mount("https://", _PublicOnly())
    return s.get(url, timeout=TIMEOUT, stream=True, headers={"User-Agent": AGENT, "Accept": "text/html,text/plain;q=0.9"})


def read_page(url: str) -> dict:
    """{title, url, text} of a public web page."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise WebError("that isn't a web address")
    host = parts.hostname
    try:
        with _get(url) as r:
            if r.status_code >= 400:
                raise WebError(f"{host} refused ({r.status_code})" if r.status_code in (401, 403, 429)
                               else f"{host} answered with an error ({r.status_code})")
            kind = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if kind not in ("text/html", "application/xhtml+xml", "text/plain", "text/markdown", "application/json", ""):
                raise WebError(f"{host} sent a file, not a page ({kind})")
            body = b""
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            final, encoding = r.url, r.encoding if "charset" in r.headers.get("Content-Type", "").lower() else None
    except _Private:
        raise WebError("that address isn't on the public web") from None
    except requests.TooManyRedirects:
        raise WebError(f"{host} kept redirecting") from None
    except (requests.RequestException, OSError, ValueError):
        raise WebError(f"{host} didn't answer") from None
    if kind in ("text/plain", "text/markdown", "application/json"):
        return {"title": final, "url": final, "text": body.decode(encoding or "utf-8", "replace")}
    title, text = page_text(body, encoding)
    if len(text) < 80:
        raise WebError(f"{host} has no text to read without a browser")
    return {"title": title or final, "url": final, "text": text}


JUNK = ("script", "style", "noscript", "template", "svg", "nav", "header", "footer", "aside", "form", "iframe", "button", "figure")


def page_text(body: bytes, encoding: str | None = None) -> tuple[str, str]:
    soup = BeautifulSoup(body, "html.parser", from_encoding=encoding)
    title = " ".join(soup.title.get_text(" ").split())[:200] if soup.title else ""
    whole = soup.body or soup
    main = max(soup.find_all(["article", "main"]) or [whole], key=lambda t: len(t.get_text()))
    if len(main.get_text(strip=True)) < 400:
        main = whole
    for tag in main.find_all(JUNK):
        tag.decompose()
    lines = []
    for line in main.get_text("\n").splitlines():
        line = " ".join(line.split())
        if line:
            lines.append(line)
    # Inline tags leave a line break in the middle of a sentence: join what doesn't end one.
    out = []
    for line in lines:
        if out and not re.search(r"[.!?:;»”\"]$", out[-1]) and (line[0].islower() or line[0] in ",.;:)%"):
            out[-1] += ("" if line[0] in ",.;:)%" else " ") + line
        else:
            out.append(line)
    return title, "\n".join(out)
