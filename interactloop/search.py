"""Web search and page reading for models without a search tool of their own.

A source turns a query into results `{"url", "title", "snippet", "date"?}`. Sources are
whatever the person configured (see `interactloop.settings`): any MCP server with a search
tool, or a built-in keyless one (GDELT for news, Wikipedia). MCP servers answer in many
shapes, so `parse_results` accepts JSON lists, objects that wrap them, and plain text.

Pages are read with `SafeFetch` (http/https only, size-capped, and never this machine or
the local network, checked on every redirect) and reduced to text plus the links on them,
download and data links first. A table (CSV) keeps its header and newest rows. A page built
by JavaScript can be read by a browser instead, when one is configured (`BrowserReader`,
any MCP server like Playwright's). Nothing here decides *whether* to search; the responder
does.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import ipaddress
import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any, ClassVar, Protocol
from urllib.parse import quote, urldefrag, urljoin, urlparse
from xml.etree import ElementTree

from interactloop.settings import SearchConfig, SourceConfig

log = logging.getLogger(__name__)

PER_QUERY = 5  # results kept per query
SOURCE_TIMEOUT = 6.0  # a slow source shouldn't hold up the answer; it becomes a note
MAX_SNIPPET = 400
MAX_PAGE_TEXT = 32_000  # a page's text for the answer: all of most pages (~8K tokens)
MAX_PAGES = 2  # links read per question
MAX_LINKS = 30  # links listed per page read
MAX_PAGE_BYTES = 512 * 1024
MAX_HOPS = 5  # redirects followed
USER_AGENT = "interactloop (local research assistant)"

Result = dict[str, str]


class SearchSource(Protocol):
    name: str

    async def search(self, query: str, limit: int) -> list[Result]: ...

    async def close(self) -> None: ...


# ── sources ───────────────────────────────────────────────────────────────────


class MCPSearch:
    """Any MCP server with a search tool. Connects on first use and stays connected."""

    def __init__(self, cfg: SourceConfig) -> None:
        self.name = cfg.name
        self._cfg = cfg
        self._conn: Any = None
        self._tool: Any = None
        self._arg = "query"
        self._lock = asyncio.Lock()

    async def _connect(self) -> None:
        from tools.mcp import MCPServerConnection  # agent-harness[mcp]

        if self._cfg.url:
            from tools.mcp.auth import StreamableHttpServerParams

            params: Any = StreamableHttpServerParams(url=self._cfg.url, headers=self._cfg.headers)
        else:
            import os

            from mcp import StdioServerParameters

            cmd = self._cfg.command or []
            params = StdioServerParameters(
                command=cmd[0], args=cmd[1:], env={**os.environ, **self._cfg.env}
            )
        conn = MCPServerConnection(params, server_name=self.name)
        await conn.connect()
        self._conn = conn
        self._tool = pick_search_tool(conn.tools, self._cfg.tool)
        self._arg = query_argument(getattr(self._tool, "input_schema", {}) or {})

    async def search(self, query: str, limit: int) -> list[Result]:
        async with self._lock:
            if self._conn is None:
                await self._connect()
        raw = await self._tool.execute(**{self._arg: query})
        if isinstance(raw, dict) and set(raw) == {"error"}:
            raise RuntimeError(str(raw["error"]))
        return parse_results(raw)[:limit]

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None


class BrowserReader:
    """Reads a page in a real browser, through an MCP server like Playwright's: for pages
    that JavaScript builds, which a plain download sees almost empty. It only navigates and
    reads what's shown (no clicking, typing or downloads). Run it isolated (a throwaway
    profile: no cookies, no logins), e.g. `npx @playwright/mcp --headless --isolated`.
    Callers check a link with `check_public` before handing it over."""

    NAVIGATE, SNAPSHOT = "browser_navigate", "browser_snapshot"

    def __init__(self, cfg: SourceConfig) -> None:
        self._cfg = cfg
        self._conn: Any = None
        self._tools: dict[str, Any] = {}
        self._lock = asyncio.Lock()

    async def _connect(self) -> None:
        from tools.mcp import MCPServerConnection  # agent-harness[mcp]

        if self._cfg.url:
            from tools.mcp.auth import StreamableHttpServerParams

            params: Any = StreamableHttpServerParams(url=self._cfg.url, headers=self._cfg.headers)
        else:
            import os
            import tempfile

            from mcp import StdioServerParameters

            cmd = list(self._cfg.command or [])
            if "@playwright/mcp" in " ".join(cmd) and not any(
                c.startswith("--output-dir") for c in cmd
            ):  # its snapshot files go to a temp folder, not wherever the app was started
                cmd.append(f"--output-dir={tempfile.gettempdir()}/interactloop-browser")
            params = StdioServerParameters(
                command=cmd[0], args=cmd[1:], env={**os.environ, **self._cfg.env}
            )
        conn = MCPServerConnection(params, server_name="browser")
        await conn.connect()
        self._tools = {t.name: t for t in conn.tools}
        if self.NAVIGATE not in self._tools or self.SNAPSHOT not in self._tools:
            await conn.close()
            raise RuntimeError(
                f"the browser server needs {self.NAVIGATE} and {self.SNAPSHOT} tools"
            )
        self._conn = conn

    async def read(self, url: str, focus: str = "") -> Result:
        """`{"url", "title", "snippet", "links"}` from the page as the browser shows it."""
        async with self._lock:  # one page at a time: it's one browser tab
            if self._conn is None:
                await self._connect()
            nav = str(await self._tools[self.NAVIGATE].execute(url=url))
            snap = str(await self._tools[self.SNAPSHOT].execute())
        return snapshot_page(snap, fallback_url=url, extra=nav, focus=focus)

    async def close(self) -> None:
        if self._conn is not None:
            with contextlib.suppress(Exception):
                await self._conn.close()
            self._conn = None


_SNAP_LINE = re.compile(r'^(\s*)- (?:(\w[\w-]*)(?: "((?:[^"\\]|\\.)*)")?[^:]*:?\s*(.*))$')


def snapshot_page(snapshot: str, fallback_url: str, extra: str = "", focus: str = "") -> Result:
    """A browser's accessibility snapshot (Playwright MCP's YAML) as page text and links.
    A long page keeps the parts about `focus` (see excerpt)."""
    meta = snapshot + "\n" + extra
    url = (re.search(r"Page URL: (\S+)", meta) or [None, fallback_url])[1]
    title = (re.search(r"Page Title: (.+)", meta) or [None, ""])[1].strip()
    body = snapshot.split("```yaml", 1)[-1].split("```", 1)[0]
    lines: list[str] = []
    links: list[tuple[str, str]] = []
    pending: str | None = None  # a link's name, waiting for its /url line
    for raw in body.split("\n"):
        if raw.strip().startswith("- /url:"):
            if pending is not None:
                links.append((raw.split("/url:", 1)[-1].strip().strip('"'), pending))
                pending = None
            continue
        m = _SNAP_LINE.match(raw)
        if not m:
            continue
        role, name, rest = m.group(2) or "", (m.group(3) or "").replace('\\"', '"'), m.group(4)
        if role == "link":
            pending = name
        if role == "img":
            if note := image_note(name):
                lines.append(note)
            continue
        if role in ("separator", "banner", "navigation", "contentinfo"):
            continue
        value = rest.strip().strip('"') if rest and not rest.startswith("[") else ""
        text = name or (
            value if role in ("text", "generic", "cell", "paragraph", "heading") else ""
        )
        text = re.sub(r"\s+", " ", text).strip()
        if text and (not lines or lines[-1] != text):
            lines.append(text)
    page_links = []
    seen: set[str] = set()
    for href, name in links:
        full = urldefrag(urljoin(url, href))[0]
        if urlparse(full).scheme in ("http", "https") and full not in seen and full != url:
            seen.add(full)
            page_links.append({"text": name.strip()[:80] or _link_name(full), "url": full})
    data = [lk for lk in page_links if _is_data_link(lk["text"], lk["url"])]
    rest_links = [lk for lk in page_links if lk not in data]
    return {
        "url": url,
        "title": title or url,
        "snippet": excerpt("\n".join(lines), focus),
        "links": (data + rest_links)[:MAX_LINKS],  # type: ignore[dict-item]
    }


class GdeltSearch:
    """News articles from the GDELT DOC API: free, keyless, official, recent coverage."""

    URL = "https://api.gdeltproject.org/api/v2/doc/doc"

    def __init__(self, name: str = "gdelt") -> None:
        self.name = name

    async def search(self, query: str, limit: int) -> list[Result]:
        params = {
            "query": query,
            "mode": "artlist",
            "format": "json",
            "maxrecords": str(max(limit, 5)),
            "sort": "datedesc",
            "timespan": "2weeks",
        }
        data = await _get_json(self.URL, params)
        out = []
        for a in (data or {}).get("articles") or []:
            if a.get("url") and a.get("title"):
                out.append(
                    {
                        "url": a["url"],
                        "title": a["title"],
                        "snippet": f"{a.get('domain', '')} · {a.get('sourcecountry', '')}".strip(
                            " ·"
                        ),
                        "date": _gdelt_date(a.get("seendate", "")),
                    }
                )
        return out[:limit]

    async def close(self) -> None:
        pass


class WikipediaSearch:
    """Wikipedia's own search API: free, keyless, official. Background, not news."""

    URL = "https://en.wikipedia.org/w/api.php"

    def __init__(self, name: str = "wikipedia") -> None:
        self.name = name

    async def search(self, query: str, limit: int) -> list[Result]:
        params = {
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": str(limit),
            "format": "json",
            "utf8": "1",
        }
        data = await _get_json(self.URL, params)
        out = []
        for hit in ((data or {}).get("query") or {}).get("search") or []:
            title = hit.get("title", "")
            out.append(
                {
                    "url": "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_")),
                    "title": title,
                    "snippet": _strip_tags(hit.get("snippet", "")),
                }
            )
        return out

    async def close(self) -> None:
        pass


class HackerNewsSearch:
    """Hacker News stories via Algolia's public API: free, keyless. Tech news and discussion."""

    URL = "https://hn.algolia.com/api/v1/search"

    def __init__(self, name: str = "hackernews") -> None:
        self.name = name

    async def search(self, query: str, limit: int) -> list[Result]:
        params = {"query": query, "tags": "story", "hitsPerPage": str(limit)}
        data = await _get_json(self.URL, params)
        out = []
        for hit in (data or {}).get("hits") or []:
            item = f"https://news.ycombinator.com/item?id={hit.get('objectID', '')}"
            if not hit.get("title"):
                continue
            points, comments = hit.get("points") or 0, hit.get("num_comments") or 0
            out.append(
                {
                    "url": hit.get("url") or item,
                    "title": hit["title"],
                    "snippet": _strip_tags(hit.get("story_text") or "")[:MAX_SNIPPET]
                    or f"{points} points, {comments} comments on Hacker News ({item})",
                    "date": str(hit.get("created_at", ""))[:10],
                }
            )
        return out

    async def close(self) -> None:
        pass


class StackExchangeSearch:
    """Stack Overflow questions via the Stack Exchange API: free, keyless (with a daily
    quota per IP). Programming problems and how-tos."""

    URL = "https://api.stackexchange.com/2.3/search/advanced"

    def __init__(self, name: str = "stackexchange", site: str = "stackoverflow") -> None:
        self.name, self.site = name, site

    async def search(self, query: str, limit: int) -> list[Result]:
        params = {
            "q": query,
            "site": self.site,
            "order": "desc",
            "sort": "relevance",
            "pagesize": str(limit),
        }
        data = await _get_json(self.URL, params)
        out = []
        for q in (data or {}).get("items") or []:
            if not q.get("link"):
                continue
            answered = "answered" if q.get("is_answered") else "unanswered"
            tags = ", ".join(q.get("tags") or [])
            out.append(
                {
                    "url": q["link"],
                    "title": html.unescape(q.get("title", "")),
                    "snippet": f"{q.get('score', 0)} votes, {answered}; tags: {tags}",
                    "date": time.strftime("%Y-%m-%d", time.gmtime(q.get("creation_date", 0))),
                }
            )
        return out

    async def close(self) -> None:
        pass


class ArxivSearch:
    """Research papers from arXiv's public API: free, keyless."""

    URL = "https://export.arxiv.org/api/query"
    _NS: ClassVar[dict[str, str]] = {"a": "http://www.w3.org/2005/Atom"}

    def __init__(self, name: str = "arxiv") -> None:
        self.name = name

    async def search(self, query: str, limit: int) -> list[Result]:
        params = {"search_query": f"all:{query}", "max_results": str(limit), "sortBy": "relevance"}
        root = ElementTree.fromstring(await _get_text(self.URL, params))
        out = []
        for entry in root.findall("a:entry", self._NS):
            url = (entry.findtext("a:id", "", self._NS) or "").strip()
            title = re.sub(r"\s+", " ", entry.findtext("a:title", "", self._NS) or "").strip()
            if url.startswith("http") and title:
                summary = re.sub(r"\s+", " ", entry.findtext("a:summary", "", self._NS) or "")
                out.append(
                    {
                        "url": url,
                        "title": title,
                        "snippet": summary.strip()[:MAX_SNIPPET],
                        "date": (entry.findtext("a:published", "", self._NS) or "")[:10],
                    }
                )
        return out

    async def close(self) -> None:
        pass


# What each built-in source is good for; the search step routes queries by this.
KIND_ABOUT = {
    "gdelt": "news from the last two weeks, worldwide",
    "wikipedia": "background: people, places, organizations, history, concepts",
    "hackernews": "tech industry news, launches and developer discussion",
    "stackexchange": "programming errors, how-tos and code questions",
    "arxiv": "research papers and preprints",
}
_KINDS = {
    "gdelt": GdeltSearch,
    "wikipedia": WikipediaSearch,
    "hackernews": HackerNewsSearch,
    "stackexchange": StackExchangeSearch,
    "arxiv": ArxivSearch,
}


def build_source(cfg: SourceConfig) -> SearchSource:
    source: Any = _KINDS[cfg.kind](cfg.name) if cfg.kind in _KINDS else MCPSearch(cfg)
    source.about = cfg.about or KIND_ABOUT.get(cfg.kind, "general web search")
    source.fallback = cfg.when == "fallback"
    return source


def _about(source: Any) -> str:
    return getattr(source, "about", "") or "general web search"


def _is_fallback(source: Any) -> bool:
    return bool(getattr(source, "fallback", False))


# ── the search service ────────────────────────────────────────────────────────


class SearchCache:
    """Search results kept on this machine for a while, so asking again (a follow-up, a
    reload, the same question in another conversation) doesn't pay for the same search.
    One table in the app's SQLite file; rows older than the TTL are ignored and purged.
    Only successful searches with results are kept."""

    def __init__(
        self, path: str, ttl_seconds: float, clock: Callable[[], float] = time.time
    ) -> None:
        self.ttl = ttl_seconds
        self._clock = clock
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS search_cache (source TEXT, query TEXT, at REAL,"
            " results TEXT, PRIMARY KEY (source, query))"
        )
        self._db.commit()

    @staticmethod
    def _key(query: str) -> str:
        return re.sub(r"\s+", " ", query).strip().lower()

    def get(self, source: str, query: str) -> list[Result] | None:
        row = self._db.execute(
            "SELECT results FROM search_cache WHERE source = ? AND query = ? AND at > ?",
            (source, self._key(query), self._clock() - self.ttl),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, source: str, query: str, results: list[Result]) -> None:
        now = self._clock()
        self._db.execute("DELETE FROM search_cache WHERE at <= ?", (now - self.ttl,))
        self._db.execute(
            "INSERT OR REPLACE INTO search_cache VALUES (?, ?, ?, ?)",
            (source, self._key(query), now, json.dumps(results, ensure_ascii=False)),
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()


class WebSearch:
    """The configured sources, queried together. Failures become notes, never errors."""

    def __init__(
        self,
        config: SearchConfig,
        sources: list[SearchSource] | None = None,
        cache: SearchCache | None = None,
    ) -> None:
        self.config = config
        self.sources = sources if sources is not None else [build_source(s) for s in config.sources]
        self.cache = cache
        self.meter: Any = None  # set by the responder: counts searches per source

    @property
    def names(self) -> list[str]:
        return [s.name for s in self.sources]

    @property
    def primary(self) -> list[Any]:
        return [s for s in self.sources if not _is_fallback(s)]

    @property
    def fallback(self) -> list[Any]:
        return [s for s in self.sources if _is_fallback(s)]

    def choices(self) -> list[dict[str, str]]:
        """What the search step may route a query to: each first-choice source, and "web"
        (the fallback sources) when there are any."""
        out = [{"name": s.name, "about": _about(s)} for s in self.primary]
        if self.fallback:
            out.append({"name": "web", "about": "general web search, for anything else"})
        return out

    def _route(self, where: str | None) -> tuple[list[Any], list[Any]]:
        """→ (sources to ask first, sources to ask if those find nothing)."""
        primary, fallback = self.primary, self.fallback
        named = next((s for s in primary if s.name == where), None)
        if named is not None:
            return [named], fallback
        if where:  # "web", a fallback source's name, or a name we don't have
            return (fallback or primary), []
        return (primary or fallback), (fallback if primary else [])

    async def search(
        self, plan: list[str] | list[tuple[str, str | None]]
    ) -> tuple[list[Result], list[str]]:
        """Each query goes to the source it was routed to (or every first-choice source);
        a query that finds nothing there goes to the fallback sources.
        → (results deduplicated by URL in query order, notes about sources that failed)."""
        routed = [(p, None) if isinstance(p, str) else p for p in plan]
        first = [(q, *self._route(where)) for q, where in routed]
        found: dict[str, list[Any]] = {q: [] for q, _ in routed}
        for (q, _src), got in await self._run([(q, s) for q, ss, _ in first for s in ss]):
            found[q].append(got)
        empty = [
            (q, fb)
            for q, _, fb in first
            if fb and not any(isinstance(g, list) and g for g in found[q])
        ]
        for (q, _src), got in await self._run([(q, s) for q, fb in empty for s in fb]):
            found[q].append(got)
        results: list[Result] = []
        seen: set[str] = set()
        notes: list[str] = []
        for q, _ in routed:
            for got in found[q]:
                if isinstance(got, tuple):  # (source name, exception)
                    notes.append(got[0])
                    continue
                for r in got:
                    if r["url"] not in seen:
                        seen.add(r["url"])
                        results.append(r)
        return results, sorted(set(notes))

    async def _run(self, jobs: list[tuple[str, Any]]) -> list[tuple[tuple[str, Any], Any]]:
        """Ask each (query, source), from the cache when fresh. A failure comes back as
        (note, exception) instead of results."""
        cached = [self.cache.get(s.name, q) if self.cache else None for q, s in jobs]
        misses = [job for job, hit in zip(jobs, cached, strict=True) if hit is None]
        fetched = iter(
            await asyncio.gather(
                *(asyncio.wait_for(s.search(q, PER_QUERY), SOURCE_TIMEOUT) for q, s in misses),
                return_exceptions=True,
            )
        )
        out: list[tuple[tuple[str, Any], Any]] = []
        for (_q, source), hit in zip(jobs, cached, strict=True):
            if self.meter is not None:  # every call to a source counts, failed or not
                self.meter.search(source.name, cached=hit is not None)
        for (query, source), hit in zip(jobs, cached, strict=True):
            got: Any = hit if hit is not None else next(fetched)
            if isinstance(got, BaseException):
                log.warning("search source %s failed for %r: %r", source.name, query, got)
                reason = "timed out" if isinstance(got, asyncio.TimeoutError) else "failed"
                got = (f"{source.name} {reason}", got)
            elif hit is None and self.cache and got:
                self.cache.put(source.name, query, got)
            out.append(((query, source), got))
        return out

    async def close(self) -> None:
        for s in self.sources:
            try:
                await s.close()
            except Exception:
                log.debug("closing %s failed", s.name, exc_info=True)
        if self.cache:
            self.cache.close()


# ── reading pages ─────────────────────────────────────────────────────────────

_URL = re.compile(r"https?://[^\s<>\"'()\[\]]+[^\s<>\"'()\[\].,;:!?]")


def links_in(text: str) -> list[str]:
    """http(s) links in what the person wrote, in order, without duplicates."""
    seen: list[str] = []
    for url in _URL.findall(text or ""):
        if url not in seen:
            seen.append(url)
    return seen[:MAX_PAGES]


class BlockedURL(ValueError):
    """A link the app won't open on its own: not http(s), or this machine or local network."""


_LOCAL_NAMES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


async def check_public(url: str) -> None:
    """BlockedURL unless `url` is http(s) on a public address. Pages can point anywhere,
    so a link they hand the model must not reach 127.0.0.1, the router or the LAN."""
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedURL(f"only http(s) links can be read: {url}")
    host = parts.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(_LOCAL_NAMES):
        raise BlockedURL(f"{host} is on this machine or its network")
    try:
        addrs = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, parts.port or 443)
        except OSError as exc:
            raise BlockedURL(f"{host} can't be found") from exc
        addrs = {ipaddress.ip_address(info[4][0].split("%")[0]) for info in infos}
    for ip in addrs:
        if not ip.is_global or ip.is_multicast:
            raise BlockedURL(f"{host} is on this machine or its network")


class SafeFetch:
    """GET a page the way a reader should: public http(s) only (every redirect checked),
    size-capped, no cookies kept. Same result shape as agent-harness's HTTPFetch."""

    def __init__(self, max_bytes: int = MAX_PAGE_BYTES, timeout: float = 15.0) -> None:
        self._max_bytes = max_bytes
        self._timeout = timeout

    async def execute(
        self, url: str, timeout_seconds: float | None = None, raw: bool = False
    ) -> dict[str, Any]:
        """`raw`: the body as bytes (an image), not decoded text."""
        import httpx

        try:
            async with httpx.AsyncClient(
                timeout=timeout_seconds or self._timeout,
                follow_redirects=False,  # each hop is checked before it's followed
                # httpx's own User-Agent: some sites (FRED) stall on ones they don't know.
            ) as client:
                for _ in range(MAX_HOPS + 1):
                    await check_public(url)
                    async with client.stream("GET", url) as resp:
                        if resp.is_redirect and resp.headers.get("location"):
                            url = urljoin(url, resp.headers["location"])
                            continue
                        body, truncated = b"", False
                        async for chunk in resp.aiter_bytes():
                            body += chunk
                            if len(body) > self._max_bytes:
                                body, truncated = body[: self._max_bytes], True
                                break
                        return {
                            "status": resp.status_code,
                            "content_type": resp.headers.get("content-type", ""),
                            "body": body
                            if raw
                            else body.decode(resp.encoding or "utf-8", "replace"),
                            "truncated": truncated,
                            "url": str(resp.url),
                        }
                return {"error": "too many redirects"}
        except BlockedURL as exc:
            return {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001 — a page that can't be read is an error result
            return {"error": f"{type(exc).__name__}: {exc}"}


_TABLE_TYPES = ("text/csv", "application/csv", "text/tab-separated-values", "text/tsv")
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # the most a model takes in one image
MAX_IMAGES = 8  # listed per page
_IMAGE_MAGIC = {
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF87a": "image/gif",
    b"GIF89a": "image/gif",
}


def image_type(body: bytes) -> str | None:
    """What kind of image `body` is, from its first bytes (servers often say
    application/octet-stream), or None if it isn't one a model can look at."""
    for magic, kind in _IMAGE_MAGIC.items():
        if body.startswith(magic):
            return kind
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    return None


async def fetch_image(url: str, fetcher: Any = None) -> tuple[bytes, str]:
    """(bytes, media type) of a public image, checked like a page (every redirect), at
    most MAX_IMAGE_BYTES. Raises with a reason a person can read."""
    fetcher = fetcher or SafeFetch(max_bytes=MAX_IMAGE_BYTES)
    got = await fetcher.execute(url=url, raw=True)
    if "error" in got:
        raise RuntimeError(got["error"])
    if got.get("status", 200) >= 400:
        raise RuntimeError(f"HTTP {got['status']}")
    if got.get("truncated"):
        raise RuntimeError(f"the image is over {MAX_IMAGE_BYTES // (1024 * 1024)} MB")
    body = got.get("body") or b""
    if isinstance(body, str):
        body = body.encode("latin-1", "replace")
    kind = image_type(body)
    if kind is None:
        raise RuntimeError("not a PNG, JPEG, GIF or WebP image")
    return body, kind


async def read_page(url: str, fetcher: Any = None, focus: str = "") -> Result:
    """The page as text: `{"url", "title", "snippet", "links"?, "table"?}`. `snippet` is its
    text, capped: a long page keeps its start and the parts about `focus` (what's being
    looked for; see excerpt); for a table (CSV/TSV), its header and newest rows. `links`: what the page
    links to, as [{"text", "url"}], download and data links first.
    Raises on links that aren't public http(s), network errors and non-text responses."""
    if fetcher is None:
        await check_public(url)
        fetcher = SafeFetch()
    elif urlparse(url).scheme not in ("http", "https"):
        raise BlockedURL(f"only http(s) links can be read: {url}")
    got = await fetcher.execute(url=url)
    if "error" in got:
        raise RuntimeError(got["error"])
    if got.get("status", 200) >= 400:
        raise RuntimeError(f"HTTP {got['status']}")
    final = got.get("url") or url
    kind = got.get("content_type", "").split(";")[0].strip().lower()
    body = got.get("body", "")
    path = urlparse(final).path.lower()
    links: list[dict[str, str]] = []
    images: list[dict[str, str]] = []
    if kind in _TABLE_TYPES or (
        not kind.startswith("text/html") and path.endswith((".csv", ".tsv"))
    ):
        text = table_tail(body, MAX_PAGE_TEXT)
        return {"url": final, "title": _table_title(final), "snippet": text, "table": "yes"}
    if "html" in kind or body.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
        title, text = html_to_text(body)
        links = html_links(body, final)
        images = html_images(body, final)
    elif kind.startswith("text/") or kind in ("application/json", "application/xml") or not kind:
        title, text = "", body
    else:
        raise RuntimeError(f"not a text page ({kind})")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    out: Result = {"url": final, "title": title or final, "snippet": excerpt(text, focus)}
    if links:
        out["links"] = links  # type: ignore[assignment]
    if images:
        out["images"] = images  # type: ignore[assignment]
    return out


_STOP_WORDS = (  # left out when matching a page to what's looked for
    "the and for with that this what how why who are was were from into about does did"
    " its you your can could would should use used using get explain tell show page read"
    " look find check figure out all any some more most also has have had not but which"
    " where when there their them they then than been being just like over only other such"
    " these those"
)
_STOP = frozenset(_STOP_WORDS.split())
_BLOCK = 500  # characters a long page is scored in


def _terms(focus: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9_.+-]*[a-z0-9]", focus.lower())
    parts = {p for w in words for p in re.split(r"[-_.]", w)} | set(words)
    return {w for w in parts if len(w) >= 3 and w not in _STOP}


def _blocks(text: str) -> list[str]:
    """The page in pieces of about _BLOCK characters, broken at line ends (and at spaces
    inside a very long line), so every piece can be scored on its own."""
    lines: list[str] = []
    for ln in text.split("\n"):
        while len(ln) > _BLOCK * 3 // 2:
            cut = ln.rfind(" ", 0, _BLOCK) + 1 or _BLOCK
            lines.append(ln[:cut].rstrip())
            ln = ln[cut:]
        lines.append(ln)
    blocks, cur = [], ""
    for ln in lines:
        if cur and len(cur) + len(ln) >= _BLOCK * 3 // 2:  # never much over a block
            blocks.append(cur)
            cur = ""
        cur = f"{cur}\n{ln}" if cur else ln
        if len(cur) >= _BLOCK:
            blocks.append(cur)
            cur = ""
    if cur:
        blocks.append(cur)
    return blocks


def excerpt(text: str, focus: str = "", limit: int = MAX_PAGE_TEXT) -> str:
    """A long page cut to `limit`: its start (what the page is), then the parts that mention
    what's being looked for, in page order. Without a focus, or when nothing matches, its
    start and end (head_and_tail). A model card's architecture section sits in the middle,
    where a fixed cut loses it."""
    terms = _terms(focus)
    if len(text) <= limit or not terms:
        return head_and_tail(text, limit)
    head = text[: limit // 5]
    head = head.rsplit("\n", 1)[0] if "\n" in head else head.rsplit(" ", 1)[0]
    blocks = _blocks(text[len(head) :].lstrip())

    def score(b: str) -> int:
        low = b.lower()
        hits = [len(re.findall(rf"(?<![a-z0-9]){re.escape(t)}", low)) for t in terms]
        return 3 * sum(1 for n in hits if n) + sum(min(n, 3) for n in hits)

    scores = [score(b) for b in blocks]
    room = limit - len(head) - 60  # the markers between parts
    keep: set[int] = set()
    for i in sorted(range(len(blocks)), key=lambda i: (-scores[i], i)):
        if scores[i] == 0:
            break
        if len(blocks[i]) + 3 <= room:
            keep.add(i)
            room -= len(blocks[i]) + 3
    if not keep:
        return head_and_tail(text, limit)
    out = [head]
    for i in sorted(keep):
        if i - 1 not in keep:
            out.append("…")
        out.append(blocks[i])
    if max(keep) < len(blocks) - 1:
        out.append("…(rest of the page not about this left out)")
    return "\n".join(out)


def head_and_tail(text: str, limit: int = MAX_PAGE_TEXT) -> str:
    """A long page's beginning and end: what it is, and (for pages that grow at the bottom,
    like a table of observations) the newest part."""
    if len(text) <= limit:
        return text
    head = text[: limit * 3 // 5].rsplit("\n", 1)[0]
    tail = text[-(limit - len(head) - 30) :].split("\n", 1)[-1]
    return f"{head}\n…(middle of the page not shown)…\n{tail}"


def table_tail(text: str, limit: int) -> str:
    """A table's header and as many of its last rows as fit: data series grow at the end,
    so the newest rows are the ones that matter."""
    lines = [ln for ln in text.replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        return ""
    header, rows = lines[0], lines[1:]
    kept: list[str] = []
    room = limit - len(header) - 40
    for row in reversed(rows):
        if room - len(row) - 1 < 0:
            break
        kept.append(row)
        room -= len(row) + 1
    kept.reverse()
    skipped = len(rows) - len(kept)
    note = [f"…({skipped} earlier rows not shown)"] if skipped else []
    return "\n".join([header, *note, *kept])


def _table_title(url: str) -> str:
    parts = urlparse(url)
    name = parts.path.rsplit("/", 1)[-1] or parts.hostname or url
    return f"{name}{'?' + parts.query if parts.query else ''} (data) · {parts.hostname}"


_DATA_LINK = re.compile(
    r"\b(csv|tsv|xlsx?|json|download|data|dataset|table|api|export)\b|\.(csv|tsv|xlsx?|json)\b",
    re.IGNORECASE,
)


def html_links(body: str, base: str) -> list[dict[str, str]]:
    """Links on the page as [{"text", "url"}]: absolute, http(s), no same-page anchors, each
    once; download and data links first (that's usually what a reader goes looking for)."""
    parser = _Links()
    try:
        parser.feed(body)
    except Exception:  # noqa: BLE001 — a page this broken just has no links
        return []
    here = urldefrag(base)[0]
    seen: set[str] = set()
    data, other = [], []
    for href, text in parser.links:
        url = urldefrag(urljoin(base, href.strip()))[0]
        if urlparse(url).scheme not in ("http", "https") or url == here or url in seen:
            continue
        seen.add(url)
        text = re.sub(r"\s+", " ", text).strip()[:80] or _link_name(url)
        (data if _is_data_link(text, url) else other).append({"text": text, "url": url})
    return (data + other)[:MAX_LINKS]


def _is_data_link(text: str, url: str) -> bool:
    """A download or data link, by its words and its path (not its host: data.gov's
    "About" page isn't data)."""
    parts = urlparse(url)
    return bool(_DATA_LINK.search(f"{text} {parts.path} {parts.query}"))


def _link_name(url: str) -> str:
    """A name for a link that has no text: the last part of its path, or its host."""
    parts = urlparse(url)
    return (parts.path.rstrip("/").rsplit("/", 1)[-1] or parts.hostname or url)[:80]


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("script", "style", "template"):
            self._skip += 1
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            self._href = (
                href if href and not href.startswith(("#", "javascript:", "mailto:")) else None
            )
            self._text = []
        elif tag == "img" and self._href is not None:
            self._text.append(dict(attrs).get("alt") or "")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "template"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join(self._text)))
            self._href = None

    def handle_data(self, data: str) -> None:
        if self._href is not None and not self._skip:
            self._text.append(data)


_DECOR = re.compile(
    r"\b(avatar|logo|icon|badge|profile (picture|photo)|thumbnail)s?\b", re.IGNORECASE
)


def html_images(body: str, base: str) -> list[dict[str, str]]:
    """The figures on a page, as [{"text": caption, "url"}]: images whose alt text says
    something (see image_note), absolute http(s) links, each once, MAX_IMAGES at most."""
    parser = _Images()
    parser.feed(body)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for src, alt in parser.found:
        url = urldefrag(urljoin(base, src))[0]
        note = image_note(alt)
        if not note or urlparse(url).scheme not in ("http", "https") or url in seen:
            continue
        seen.add(url)
        out.append({"text": note[len("[image: ") : -1], "url": url})
    return out[:MAX_IMAGES]


class _Images(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "img":
            a = dict(attrs)
            if a.get("src"):
                self.found.append((a["src"], a.get("alt") or ""))


def image_note(alt: str) -> str:
    """An image as a line of page text, from its alt text: "[image: Qwen4 architecture …]".
    Empty for alt text that says nothing (blank, one word, a file name or hash), so
    icons and spacers don't clutter the page."""
    alt = re.sub(r"\s+", " ", alt).strip().strip('"').strip()
    if len(alt) < 12 or " " not in alt or _DECOR.search(alt):
        return ""
    return f"[image: {alt[:300]}]"


class _Text(HTMLParser):
    SKIP = frozenset(
        {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "template"}
    )
    BLOCK = frozenset(
        {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "section", "article", "pre"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._pre = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "img" and not self._skip:  # the text can't show a figure; say there is one
            if note := image_note(dict(attrs).get("alt") or ""):
                self.parts.append(f"\n{note}\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")  # a table row stays one line: "2026-11-01 | 159209"
        elif tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "pre":
            self._pre += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "pre":
            self._pre = max(0, self._pre - 1)
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:  # line breaks come from the tags, except in <pre>
            self.parts.append(data if self._pre else re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> tuple[str, str]:
    parser = _Text()
    parser.feed(html)
    lines = (
        re.sub(r"[ \t\r\f\v]+", " ", ln).strip(" |") for ln in "".join(parser.parts).split("\n")
    )
    text = "\n".join(ln for ln in lines if ln)
    return re.sub(r"\s+", " ", parser.title).strip(), text


# ── tolerant parsing of what MCP search tools return ─────────────────────────

_URL_KEYS = ("url", "link", "href", "uri")
_TITLE_KEYS = ("title", "name", "headline")
_SNIPPET_KEYS = ("description", "snippet", "content", "text", "summary", "body", "extra_snippets")
_DATE_KEYS = ("date", "age", "page_age", "published", "published_date", "publishedDate")


def parse_results(raw: Any) -> list[Result]:
    """Search results from a JSON list, an object wrapping one, or plain text."""
    if isinstance(raw, str):
        try:
            return parse_results(json.loads(raw))
        except (json.JSONDecodeError, ValueError):
            return _from_text(raw)
    if isinstance(raw, list) and raw and all(isinstance(x, dict) for x in raw):
        if any(_first(x, _URL_KEYS) for x in raw):
            return [r for r in (_from_dict(x) for x in raw) if r]
        # MCP content parts: [{"type": "text", "content": "..."}]
        texts = [str(x.get("content") or x.get("text") or "") for x in raw]
        return parse_results("\n".join(texts))
    if isinstance(raw, dict):
        for value in raw.values():  # {"web": {"results": [...]}}, {"results": [...]}, ...
            found = parse_results(value) if isinstance(value, (list, dict)) else []
            if found:
                return found
        single = _from_dict(raw)
        return [single] if single else []
    return []


def _from_dict(d: dict) -> Result | None:
    url = _first(d, _URL_KEYS)
    if not url or not str(url).startswith(("http://", "https://")):
        return None
    out = {
        "url": str(url),
        "title": str(_first(d, _TITLE_KEYS) or url)[:200],
        "snippet": _strip_tags(_flat(_first(d, _SNIPPET_KEYS)))[:MAX_SNIPPET],
    }
    date = _first(d, _DATE_KEYS)
    if date:
        out["date"] = str(date)[:40]
    return out


def _from_text(text: str) -> list[Result]:
    """Plain-text results: blocks with Title:/URL:/Description: lines, or bare links."""
    out: list[Result] = []
    for block in re.split(r"\n\s*\n", text):
        url = re.search(r"https?://\S+", block)
        if not url:
            continue
        lines = [ln.strip() for ln in block.strip().splitlines() if ln.strip()]
        fields = {}
        for ln in lines:
            m = re.match(r"(\w+)\s*:\s*(.+)", ln)
            if m:
                fields[m.group(1).lower()] = m.group(2).strip()
        title = fields.get("title") or next((ln for ln in lines if url.group(0) not in ln), "")
        snippet = fields.get("description") or fields.get("snippet") or ""
        out.append(
            {
                "url": url.group(0).rstrip(".,;)"),
                "title": (title or url.group(0))[:200],
                "snippet": snippet[:MAX_SNIPPET],
            }
        )
    return out


def _first(d: dict, keys: tuple[str, ...]) -> Any:
    for k in keys:
        if d.get(k):
            return d[k]
    return None


def _flat(value: Any) -> str:
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return str(value or "")


def _strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()


def pick_search_tool(tools: list[Any], wanted: str | None) -> Any:
    if not tools:
        raise RuntimeError("the MCP server offers no tools")
    if wanted:
        for t in tools:
            if t.name == wanted:
                return t
        raise RuntimeError(f"no tool named {wanted!r} (it has {', '.join(t.name for t in tools)})")
    for t in tools:
        if "search" in t.name.lower() and "image" not in t.name.lower():
            return t
    raise RuntimeError(
        "no search tool found; set `tool` to one of " + ", ".join(t.name for t in tools)
    )


def query_argument(schema: dict) -> str:
    props = schema.get("properties") or {}
    for name in ("query", "q", "search_query", "search", "term"):
        if name in props:
            return name
    for name in schema.get("required") or []:
        if (props.get(name) or {}).get("type") == "string":
            return name
    return "query"


def _gdelt_date(raw: str) -> str:
    m = re.match(r"(\d{4})(\d{2})(\d{2})", raw or "")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""


async def _get_text(url: str, params: dict[str, str]) -> str:
    import httpx

    async with httpx.AsyncClient(timeout=SOURCE_TIMEOUT, headers={"User-Agent": USER_AGENT}) as c:
        resp = await c.get(url, params=params)
        resp.raise_for_status()
        return resp.text[:2_000_000]


async def _get_json(url: str, params: dict[str, str]) -> Any:
    import httpx

    async with httpx.AsyncClient(timeout=SOURCE_TIMEOUT, headers={"User-Agent": USER_AGENT}) as c:
        resp = await c.get(url, params=params)
        resp.raise_for_status()
        try:
            return resp.json()
        except ValueError as exc:  # GDELT answers plain text for bad queries
            raise RuntimeError(resp.text[:200]) from exc
