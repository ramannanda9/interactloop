"""The folder interactloop was started in, read-only, for answers about it.

`interactloop serve` run inside a project can look at that project: list its files, search
them, read parts of them. Never writes, never runs anything but `git ls-files`.

What it will not touch:
- anything outside the folder (paths are resolved, so `..` and symlinks out are refused);
- what git ignores, when the folder is in a git repository; otherwise the usual build,
  cache and dependency folders;
- secrets by name: .env files, keys and certificates, credential files, `*.local.*`;
- binary and very large files.

Your home folder and the filesystem root are never used by default: starting there means no
file access unless a folder is named with --root.

Commands: `run` executes a command the person typed (`! git log -5`) in the folder. Only ever
for the person's own input, never for the model: the files agent can only suggest commands.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = frozenset(
    {
        ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache",
        ".pytest_cache", ".ruff_cache", ".tox", ".nox", "dist", "build", ".next", ".nuxt",
        "target", ".gradle", ".idea", ".cache", "coverage", ".terraform",
    }
)  # fmt: skip
_SECRET = re.compile(
    r"""(^|/)(
        \.env(\..*)? | .*\.(pem|key|p12|pfx|jks|keystore|kdbx|gpg|asc) |
        id_(rsa|dsa|ecdsa|ed25519)(\.pub)? | \.netrc | \.npmrc | \.pypirc | \.htpasswd |
        credentials(\.\w+)? | secrets?(\.\w+)? | .*\.local(\.\w+)?
    )$""",
    re.IGNORECASE | re.VERBOSE,
)
MAX_FILES = 20_000  # listed
MAX_FILE_BYTES = 512 * 1024  # searched or read
MAX_READ_LINES = 200
MAX_HITS = 40
MAX_LINE = 200
LIST_TTL = 10.0  # seconds a listing is reused
RUN_TIMEOUT = 30.0  # a command typed with !
MAX_OUTPUT = 16_000  # characters of its output kept


class FileError(ValueError):
    """A path that can't be read; the message says why."""


@dataclass
class Ran:
    """A command and what it printed (stdout and stderr together)."""

    cmd: str
    output: str
    exit: int | None  # None: stopped after RUN_TIMEOUT
    cut: bool = False  # output was longer than MAX_OUTPUT

    def as_dict(self) -> dict:
        return {"cmd": self.cmd, "text": self.output, "exit": self.exit, "cut": self.cut}


@dataclass
class Excerpt:
    path: str
    start: int
    end: int
    text: str
    total: int  # lines in the file


def usable_root(folder: str | Path, explicit: bool = False) -> tuple[Path | None, str]:
    """(the folder, "") if it may be used, else (None, why not)."""
    path = Path(folder).expanduser().resolve()
    if not path.is_dir():
        return None, f"{path} is not a folder"
    home = Path.home().resolve()
    if path == Path(path.anchor):
        return None, "started at the filesystem root"
    if not explicit and (path == home or path in home.parents):
        return None, f"started in {'your home folder' if path == home else path}"
    return path, ""


def hidden(rel: str) -> bool:
    """Skipped whatever git says: secrets by name, and the usual heavy folders."""
    parts = rel.split("/")
    return bool(_SECRET.search(rel)) or any(p in SKIP_DIRS for p in parts[:-1])


class LocalFiles:
    def __init__(self, root: Path, clock=time.monotonic) -> None:
        self.root = root.resolve()
        self.name = self.root.name or str(self.root)
        self._clock = clock
        self._listing: tuple[float, list[str]] | None = None

    # ── what's here ───────────────────────────────────────────────────────────

    def files(self) -> list[str]:
        """Relative posix paths of every file that may be read, sorted."""
        now = self._clock()
        if self._listing and now - self._listing[0] < LIST_TTL:
            return self._listing[1]
        found = self._git_files()
        if found is None:
            found = self._walk()
        listing = sorted(p for p in found if not hidden(p))[:MAX_FILES]
        self._listing = (now, listing)
        return listing

    def _git_files(self) -> list[str] | None:
        """Tracked plus untracked-but-not-ignored files, or None outside a git repo."""
        try:
            out = subprocess.run(
                ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                cwd=self.root,
                capture_output=True,
                timeout=10,
                check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        paths = {p for p in out.decode("utf-8", "replace").split("\0") if p}
        return [p for p in paths if (self.root / p).is_file()]  # deleted but tracked: gone

    def _walk(self) -> list[str]:
        out: list[str] = []
        for here, dirs, names in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            rel = Path(here).relative_to(self.root).as_posix()
            out += [n if rel == "." else f"{rel}/{n}" for n in names]
            if len(out) > MAX_FILES:
                break
        return out

    def overview(self, max_files: int = 250) -> list[str]:
        """Every file, or, in a big project, folders with their file counts."""
        files = self.files()
        if len(files) <= max_files:
            return files
        counts: dict[str, int] = {}
        top: list[str] = []
        for f in files:
            parts = f.split("/")
            if len(parts) == 1:
                top.append(f)
            else:
                key = "/".join(parts[: min(2, len(parts) - 1)]) + "/"
                counts[key] = counts.get(key, 0) + 1
        return top + [f"{d} ({n} files)" for d, n in sorted(counts.items())]

    # ── looking ───────────────────────────────────────────────────────────────

    def glob(self, pattern: str, limit: int = 60) -> list[str]:
        pattern = pattern.strip().removeprefix("./").lstrip("/") or "*"
        by_name = "/" not in pattern
        return [
            f
            for f in self.files()
            if fnmatch.fnmatch(f.rsplit("/", 1)[-1] if by_name else f, pattern)
            or (pattern.startswith("**/") and fnmatch.fnmatch(f, pattern[3:]))
        ][:limit]

    def grep(self, pattern: str, within: str | None = None) -> list[tuple[str, int, str]]:
        """(path, line number, line) for lines matching, case-insensitive. A pattern that
        isn't a valid regex is searched as plain text."""
        try:
            rx = re.compile(pattern, re.IGNORECASE)
        except re.error:
            rx = re.compile(re.escape(pattern), re.IGNORECASE)
        hits: list[tuple[str, int, str]] = []
        for rel in self.glob(within, limit=MAX_FILES) if within else self.files():
            lines = self._lines(rel)
            if lines is None:
                continue
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    hits.append((rel, i, line.strip()[:MAX_LINE]))
                    if len(hits) >= MAX_HITS:
                        return hits
        return hits

    def read(self, path: str, start: int = 1, end: int | None = None) -> Excerpt:
        rel = self.check(path)
        lines = self._lines(rel)
        if lines is None:
            raise FileError(f"{rel} is binary or too large to read")
        total = len(lines)
        start = max(1, min(int(start), max(total, 1)))
        end = min(total, int(end) if end else start + MAX_READ_LINES - 1)
        end = max(start, min(end, start + MAX_READ_LINES - 1))
        return Excerpt(rel, start, end, "\n".join(lines[start - 1 : end]), total)

    def whole(self, path: str) -> tuple[str, list[str]]:
        """(relative path, every line) of a file that may be read, for showing it."""
        rel = self.check(path)
        lines = self._lines(rel)
        if lines is None:
            raise FileError(f"{rel} is binary or too large to show")
        return rel, lines

    def check(self, path: str) -> str:
        """The relative path of a file that may be read, or FileError."""
        raw = str(path).strip()
        try:
            full = (self.root / raw.lstrip("/")).resolve()
            rel = full.relative_to(self.root).as_posix()
        except (ValueError, OSError):
            raise FileError(f"{raw} is outside {self.name}") from None
        if rel not in set(self.files()):
            raise FileError(f"{rel} isn't one of the files here (or is ignored or private)")
        return rel

    def _lines(self, rel: str) -> list[str] | None:
        full = self.root / rel
        try:
            if full.stat().st_size > MAX_FILE_BYTES:
                return None
            data = full.read_bytes()
        except OSError:
            return None
        if b"\0" in data[:4096]:
            return None
        return data.decode("utf-8", "replace").splitlines()

    # ── running what the person typed ─────────────────────────────────────────

    async def run(self, cmd: str, timeout: float = RUN_TIMEOUT) -> Ran:
        """Run `cmd` in the folder, no input, killed after `timeout` (or when cancelled:
        Stop stops the command too, and anything it started)."""
        proc = await asyncio.create_subprocess_shell(
            cmd,
            cwd=self.root,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "GIT_PAGER": "cat", "PAGER": "cat", "TERM": "dumb"},
            start_new_session=True,  # its own process group, so a kill reaches its children
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            await _kill(proc)
            return Ran(cmd, f"(stopped after {timeout:.0f}s)", None)
        except asyncio.CancelledError:
            await _kill(proc)
            raise
        text = out.decode("utf-8", "replace").rstrip()
        return Ran(cmd, text[:MAX_OUTPUT], proc.returncode, cut=len(text) > MAX_OUTPUT)


async def _kill(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, 9)
    await proc.wait()
