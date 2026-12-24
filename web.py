"""The web, for the model: search, and the text of a page.

Search uses a service made for programs, whichever has a key (settings.py), and
Wikipedia's own search when there is none. Only the search words leave this
machine, never the chat.

A page is only text to the model, and could say anything. So a page can't make
the model fetch an address of its choosing (worker.py allows only addresses you
wrote or a search returned), and nothing here can reach this machine or the
network it's on: the address actually connected to must be a public one, checked
for every redirect as well.
"""
from __future__ import annotations

import ipaddress
import re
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


class WebError(Exception):
    """Something to tell the model and show on the page."""


# --- search ------------------------------------------------------------------------------------

def provider() -> str:
    if settings.get("TAVILY_API_KEY"):
        return "Tavily"
    if settings.get("OLLAMA_API_KEY"):
        return "Ollama"
    return "Wikipedia"


def search(query: str) -> list[dict]:
    """[{title, url, text}], best first."""
    query = " ".join(query.split())[:300]
    name = provider()
    try:
        found = {"Tavily": _tavily, "Ollama": _ollama, "Wikipedia": _wikipedia}[name](query)
    except requests.HTTPError as exc:
        code = exc.response.status_code
        why = {401: "it refused the key", 403: "it refused the key", 429: "its limit is used up for now",
               432: "its limit is used up for now"}.get(code, f"it answered with an error ({code})")
        raise WebError(f"{name} search didn't work: {why}") from None
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise WebError(f"{name} search didn't answer") from None
    return [r for r in found if r["url"].startswith(("http://", "https://"))][:RESULTS]


def _result(title, url, text) -> dict:
    return {"title": " ".join(str(title or url).split())[:200], "url": str(url or ""), "text": " ".join(str(text or "").split())[:1200]}


def _post(url: str, key: str, body: dict) -> dict:
    r = requests.post(url, json=body, headers={"Authorization": f"Bearer {key}", "User-Agent": AGENT}, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def _tavily(query):
    data = _post("https://api.tavily.com/search", settings.get("TAVILY_API_KEY"),
                 {"query": query, "max_results": RESULTS, "search_depth": "basic"})
    return [_result(r.get("title"), r.get("url"), r.get("content")) for r in data["results"]]


def _ollama(query):
    data = _post("https://ollama.com/api/web_search", settings.get("OLLAMA_API_KEY"),
                 {"query": query, "max_results": RESULTS})
    return [_result(r.get("title"), r.get("url"), r.get("content")) for r in data["results"]]


def _wikipedia(query):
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
