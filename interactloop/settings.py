"""User settings: ~/.interactloop/config.toml. Today that's web search: whether the model may
search, which sources it may use, and whether pasted links are read.

Nothing here sends anything anywhere. With no file, links you paste are read and the model's
own search is used if it has one; no third-party search source is contacted until you add
one. Keys never live in the file: `$NAME` (or `${NAME}`) in `env`, `headers` or the `mcp`
command names an environment variable, read at startup. A source whose variable is unset is
skipped with a note.

    [search]
    mode = "auto"        # auto: the model decides when to search | off
    builtin = true       # the model's own search tool, when it has one
    max_searches = 5     # per answer, all rounds and sources together
    fetch = true         # read links pasted into a question
    cache_minutes = 60   # reuse a search's results this long (0: never)
    model = "auto"       # the search agent's model: "auto" | "same" | "<model>" | "<provider>:<model>"

    [[search.sources]]
    name = "brave"
    mcp = "npx -y @brave/brave-search-mcp-server"   # a command (stdio) or an https:// URL
    env = { BRAVE_API_KEY = "$BRAVE_API_KEY" }
    tool = "brave_web_search"                       # optional: which of its tools searches

    [search.browser]     # optional: read pages built by JavaScript with a real browser
    mcp = "npx @playwright/mcp --headless --isolated"   # any MCP server like Playwright's

    [[search.sources]]   # paid: only when the free sources below don't fit or find nothing
    name = "linkup"
    when = "fallback"
    mcp = "https://mcp.linkup.so/mcp"                # a remote MCP server over HTTP
    headers = { Authorization = "Bearer $LINKUP_API_KEY" }
    tool = "linkup-search"

    [[search.sources]]
    name = "wikipedia"
    kind = "wikipedia"   # built in, free, no key: wikipedia | hackernews | stackexchange
                         # (programming) | arxiv (papers) | gdelt (news; slow, ~10s)
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised on 3.10 in CI
    import tomli as tomllib

BUILTIN_KINDS = ("gdelt", "wikipedia", "hackernews", "stackexchange", "arxiv")
WHEN = ("always", "fallback")
MODES = ("auto", "off")


class ConfigError(ValueError):
    """A config file that can't be used; the message says what to fix."""


@dataclass
class SourceConfig:
    name: str
    kind: str  # "mcp" or one of BUILTIN_KINDS
    command: list[str] | None = None  # mcp over stdio
    url: str | None = None  # mcp over HTTP
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)  # mcp over HTTP
    tool: str | None = None
    # "fallback": only for general-web queries, or when the source picked returned nothing.
    when: str = "always"
    about: str = ""  # what it's good for; the search step reads this to route queries


@dataclass
class SearchConfig:
    mode: str = "auto"
    builtin: bool = True
    max_searches: int = 5
    fetch: bool = True
    cache_minutes: int = 60
    # The search agent's model. "auto": a small model where we know one (Haiku on Anthropic
    # providers), else the answer's model. "same": the answer's model. "<model>": that model
    # on the answer's provider. "<provider>:<model>": any provider agent-harness supports.
    model: str = "auto"
    sources: list[SourceConfig] = field(default_factory=list)
    # A browser (an MCP server like Playwright's) for pages a plain download can't read
    # because JavaScript builds them. None: pages are only downloaded.
    browser: SourceConfig | None = None
    warnings: list[str] = field(default_factory=list)  # sources skipped, and why

    @property
    def enabled(self) -> bool:
        return self.mode != "off"


def load_config(path: str | Path | None) -> SearchConfig:
    """The [search] settings from `path`; defaults when the file doesn't exist."""
    if path is None or not Path(path).exists():
        return SearchConfig()
    try:
        data = tomllib.loads(Path(path).read_text())
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from None
    return parse_search(data.get("search") or {}, where=str(path))


def parse_search(raw: dict[str, Any], where: str = "config") -> SearchConfig:
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: [search] must be a table")
    mode = str(raw.get("mode", "auto")).lower()
    if mode not in MODES:
        raise ConfigError(f"{where}: search.mode must be one of {', '.join(MODES)}")
    max_searches = raw.get("max_searches", SearchConfig.max_searches)
    if not isinstance(max_searches, int) or not 1 <= max_searches <= 10:
        raise ConfigError(f"{where}: search.max_searches must be a whole number from 1 to 10")
    cache_minutes = raw.get("cache_minutes", 60)
    if not isinstance(cache_minutes, int) or not 0 <= cache_minutes <= 7 * 24 * 60:
        raise ConfigError(f"{where}: search.cache_minutes must be a whole number from 0 to 10080")
    model = str(raw.get("model", "auto")).strip() or "auto"
    cfg = SearchConfig(
        mode=mode,
        model=model,
        cache_minutes=cache_minutes,
        builtin=bool(raw.get("builtin", True)),
        max_searches=max_searches,
        fetch=bool(raw.get("fetch", True)),
    )
    if raw.get("browser"):
        browser = raw["browser"]
        if not isinstance(browser, dict) or not browser.get("mcp"):
            raise ConfigError(f"{where}: search.browser needs `mcp` (a command or a URL)")
        source = _source({**browser, "name": "browser"}, f"{where}: search.browser")
        missing = sorted(_unset(source))
        if missing:
            names_ = ", ".join(f"${m}" for m in missing)
            cfg.warnings.append(f"search.browser skipped: {names_} not set")
        else:
            _expand_source(source)
            cfg.browser = source
    names: set[str] = set()
    for i, src in enumerate(raw.get("sources") or []):
        here = f"{where}: search.sources[{i}]"
        if not isinstance(src, dict):
            raise ConfigError(f"{here} must be a table")
        source = _source(src, here)
        if source.name in names:
            raise ConfigError(f"{here}: the name {source.name!r} is used twice")
        names.add(source.name)
        missing = sorted(_unset(source))
        if missing:  # an unset variable: skip the source, keep the app usable
            names_ = ", ".join(f"${m}" for m in missing)
            cfg.warnings.append(f"search source {source.name!r} skipped: {names_} not set")
            continue
        _expand_source(source)
        cfg.sources.append(source)
    return cfg


def _source(src: dict[str, Any], here: str) -> SourceConfig:
    name = str(src.get("name", "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", name):
        raise ConfigError(f"{here}: needs a short name (letters, digits, - _ .)")
    env = {str(k): str(v) for k, v in (src.get("env") or {}).items()}
    headers = {str(k): str(v) for k, v in (src.get("headers") or {}).items()}
    tool = str(src["tool"]) if src.get("tool") else None
    when = str(src.get("when", "always")).lower()
    if when not in WHEN:
        raise ConfigError(f"{here}: when must be one of {', '.join(WHEN)}")
    about = str(src.get("about", "")).strip()[:200]
    if src.get("kind"):
        kind = str(src["kind"]).lower()
        if kind not in BUILTIN_KINDS:
            raise ConfigError(f"{here}: kind must be one of {', '.join(BUILTIN_KINDS)}")
        return SourceConfig(name=name, kind=kind, when=when, about=about)
    target = str(src.get("mcp", "")).strip()
    if not target:
        raise ConfigError(f"{here}: set `mcp` (a command or an https:// URL) or `kind`")
    if re.match(r"https?://", target):
        return SourceConfig(
            name=name, kind="mcp", url=target, headers=headers, tool=tool, when=when, about=about
        )
    return SourceConfig(
        name=name,
        kind="mcp",
        command=shlex.split(target),
        env=env,
        tool=tool,
        when=when,
        about=about,
    )


_VAR = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")


def _values(src: SourceConfig) -> list[str]:
    return [*src.env.values(), *src.headers.values(), *(src.command or []), src.url or ""]


def _unset(src: SourceConfig) -> set[str]:
    return {
        m.group(1) or m.group(2)
        for v in _values(src)
        for m in _VAR.finditer(v)
        if (m.group(1) or m.group(2)) not in os.environ
    }


def _expand(value: str) -> str:
    return _VAR.sub(lambda m: os.environ[m.group(1) or m.group(2)], value)


def _expand_source(src: SourceConfig) -> None:
    src.env = {k: _expand(v) for k, v in src.env.items()}
    src.headers = {k: _expand(v) for k, v in src.headers.items()}
    if src.command:
        src.command = [_expand(a) for a in src.command]
    if src.url:
        src.url = _expand(src.url)
