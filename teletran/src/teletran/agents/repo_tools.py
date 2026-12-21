"""Read-only repo tools for agents that explore the host repo (the Profiler; the Planner
later). Every path is resolved, symlinks included, and refused outside the repo root.

Secrets are refused by name rather than by content scanning: a model has no reason to
read a .env file or a private key, and whatever it reads can end up in a committed
brief.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
from pathlib import Path, PurePosixPath

from ..git_ops import is_link
from .loop import Tool, ToolError, object_schema

MAX_READ_LINES = 400
MAX_LIST_ENTRIES = 200
MAX_SEARCH_HITS = 60
MAX_SEARCH_FILE_BYTES = 1_000_000

SECRET_PATTERNS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
    "credentials*", "*.keystore", ".netrc", ".npmrc", ".pypirc",
)
HIDDEN_DIRS = {".git"}
SANDBOX_DIRS = {".deps", ".data"}  # a POC's installed packages and downloads: never searched


def resolve_inside(root: Path, relative: str) -> Path:
    """The real path of `relative` under `root`, or a ToolError. Shared with the
    Builder's tools, which add write access on top."""
    if not isinstance(relative, str) or not relative.strip():
        raise ToolError("a path is required")
    cleaned = relative.strip().replace("\\", "/")
    if cleaned in (".", "./", "/"):
        return root.resolve()
    if PurePosixPath(cleaned).is_absolute() or re.match(r"^[A-Za-z]:", cleaned):
        raise ToolError(f"{relative!r} is absolute; use a path relative to the repo root")
    target = (root / cleaned).resolve()
    real_root = root.resolve()
    if target != real_root and real_root not in target.parents:
        raise ToolError(f"{relative!r} is outside the repo")
    parts = target.relative_to(real_root).parts
    if any(part in HIDDEN_DIRS for part in parts):
        raise ToolError(f"{relative!r} is inside .git, which is not readable")
    return target


def is_secret(path: Path) -> bool:
    return any(fnmatch.fnmatch(path.name.lower(), pattern) for pattern in SECRET_PATTERNS)


class RepoReader:
    def __init__(self, root: Path, *, include_untracked: bool = False) -> None:
        """`include_untracked` is for the Builder, whose own new files are untracked
        until the orchestrator commits them. The Profiler reads only what the repo
        tracks: an untracked file in someone's checkout may be private."""
        self.root = root.resolve()
        self.include_untracked = include_untracked
        self.files_read: list[str] = []
        self._chunks_shown: set[tuple[str, int, int]] = set()

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix() or "."

    def tracked_files(self) -> list[str]:
        try:
            out = subprocess.run(
                ["git", "-C", str(self.root), "ls-files", "-z"]
                + (["--cached", "--others", "--exclude-standard"] if self.include_untracked else []),
                capture_output=True, check=True,
            ).stdout.decode("utf-8", errors="replace")
            files = [p for p in out.split("\0") if p and p.split("/")[0] not in SANDBOX_DIRS]
            if files:
                return files
        except (OSError, subprocess.CalledProcessError):
            pass
        return [
            self._rel(p) for p in self.root.rglob("*")
            if p.is_file() and not any(part in HIDDEN_DIRS for part in p.relative_to(self.root).parts)
        ]

    # ------------------------------------------------------------------ tools

    def list_dir(self, args: dict) -> str:
        target = resolve_inside(self.root, args.get("path") or ".")
        if not target.is_dir():
            raise ToolError(f"{args.get('path')!r} is not a directory")
        entries = []
        for child in sorted(target.iterdir(), key=lambda p: (is_link(p) or not p.is_dir(), p.name.lower())):
            if child.name in HIDDEN_DIRS:
                continue
            if is_link(child):
                # Seen live: a link made in the sandbox can't even be stat'ed on a
                # Windows host, and doing so failed the whole tool call.
                entries.append(f"{child.name}  (a symlink; not followed, never committed)")
            elif child.is_dir():
                entries.append(f"{child.name}/")
            else:
                entries.append(f"{child.name}  ({child.stat().st_size} bytes)")
        shown = entries[:MAX_LIST_ENTRIES]
        more = f"\n[... {len(entries) - len(shown)} more]" if len(entries) > len(shown) else ""
        return f"{self._rel(target)}/\n" + "\n".join(shown) + more

    def read_file(self, args: dict) -> str:
        target = resolve_inside(self.root, args.get("path", ""))
        if is_link(target) or not target.is_file():
            raise ToolError(f"{args.get('path')!r} is not a file" + (" (it is a symlink)" if is_link(target) else ""))
        if is_secret(target):
            raise ToolError(f"{args.get('path')!r} looks like a secrets file and is not readable")
        data = target.read_bytes()
        if b"\0" in data[:4096]:
            raise ToolError(f"{args.get('path')!r} is a binary file ({len(data)} bytes)")
        lines = data.decode("utf-8", errors="replace").splitlines()
        start = max(int(args.get("start_line") or 1), 1)
        end = min(start + MAX_READ_LINES - 1, len(lines))
        rel = self._rel(target)
        # Keyed on the file's mtime too: after the Builder edits a file, it must see the new text.
        chunk = (rel, start, target.stat().st_mtime_ns)
        if chunk in self._chunks_shown:
            # Seen live: the model re-read an 18k-character file it already had, and the
            # wasted context is what pushed it past where it reasons well.
            return f"{rel} (from line {start}) is already in this conversation above; use that copy."
        self._chunks_shown.add(chunk)
        if rel not in self.files_read:
            self.files_read.append(rel)
        body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(start, end + 1))
        footer = (
            f"\n[lines {start}-{end} of {len(lines)}; call again with start_line={end + 1} for more]"
            if end < len(lines) else f"\n[end of file, {len(lines)} lines]"
        )
        return f"{rel}\n{body}{footer}"

    def search(self, args: dict) -> str:
        pattern = args.get("pattern", "")
        if not pattern:
            raise ToolError("a pattern is required")
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise ToolError(f"invalid regular expression: {exc}") from exc
        scope = (args.get("path") or "").strip().replace("\\", "/").strip("/")
        if scope:
            resolve_inside(self.root, scope)
        hits = []
        for rel in self.tracked_files():
            if scope and not (rel == scope or rel.startswith(scope + "/")):
                continue
            path = self.root / rel
            try:
                if is_secret(path) or path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            if b"\0" in data[:4096]:
                continue
            for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
                if regex.search(line):
                    hits.append(f"{rel}:{number}: {line.strip()[:200]}")
                    if len(hits) >= MAX_SEARCH_HITS:
                        return "\n".join(hits) + f"\n[stopped at {MAX_SEARCH_HITS} matches; narrow the pattern or path]"
        return "\n".join(hits) if hits else "no matches"

    def tools(self) -> list[Tool]:
        return [
            Tool(
                "list_dir",
                "List a directory in the repo. Use '.' for the root.",
                object_schema({"path": {"type": "string", "description": "Directory relative to the repo root"}}),
                self.list_dir,
            ),
            Tool(
                "read_file",
                f"Read a text file in the repo, {MAX_READ_LINES} lines at a time, with line numbers.",
                object_schema(
                    {
                        "path": {"type": "string", "description": "File relative to the repo root"},
                        "start_line": {"type": "integer", "description": "First line to show (default 1)"},
                    },
                    required=["path"],
                ),
                self.read_file,
            ),
            Tool(
                "search",
                "Search tracked files for a regular expression (case-insensitive). Returns path:line: text.",
                object_schema(
                    {
                        "pattern": {"type": "string", "description": "A regular expression"},
                        "path": {"type": "string", "description": "Optional directory or file to limit the search to"},
                    },
                    required=["pattern"],
                ),
                self.search,
            ),
        ]
