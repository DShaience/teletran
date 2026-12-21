"""The Builder's tools (PRD §14.2). File tools run on the host, held inside the POC
worktree; `run` runs in the sandbox, which is the real boundary; packages and
downloads come in from outside through sandbox/outside.py. There is no git tool,
no network tool, and nothing that reads outside the worktree.

A tool that needs a person raises NeedsApproval: the orchestrator turns it into a
stored request and an interrupt, and the Builder gets the answer as that tool's
result when the POC resumes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from ..config import SandboxConfig
from ..sandbox import outside
from ..sandbox.docker import InstallResult, Sandbox, clip, install_packages
from .loop import Tool, ToolError, object_schema, string_list
from .repo_tools import RepoReader, resolve_inside

MAX_WRITE_BYTES = 400_000
# The orchestrator's: the git link, and what came from outside (mounted read-only too).
NOT_WRITABLE = {".git", ".deps", ".data"}


def _nearest(text: str, old: str) -> str:
    """Where `old` was probably aimed, copied exactly. Seen live: a model retyped a
    block with 6-space indents where the file had 12, and failed the same way twice;
    shown the file's exact lines, it can copy them."""
    wanted = [line.strip() for line in old.splitlines() if line.strip()]
    if not wanted:
        return "`old` is empty."
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == wanted[0]]
    if not starts:
        return f"No line of the file is {wanted[0]!r} (ignoring indentation); read_file it and copy exactly."
    start = starts[0]
    block = "\n".join(lines[start:start + max(len(old.splitlines()), 1) + 2])
    return (f"The nearest match starts at line {start + 1}"
            + (f" (one of {len(starts)})" if len(starts) > 1 else "")
            + "; its exact text, indentation included, is:\n" + block)


class NeedsApproval(Exception):
    def __init__(self, kind: str, detail: str, why: str = "") -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind, self.detail, self.why = kind, detail, why


@dataclass
class BuilderTools:
    worktree: Path
    sandbox: Sandbox
    config: SandboxConfig
    installer: Callable[[Path, list[str], SandboxConfig], InstallResult] = install_packages
    package_check: Callable[..., Optional[str]] = outside.package_problem
    downloader: Callable[..., Path] = outside.download
    resolve: Callable = outside._resolve
    installed: dict[str, str] = field(default_factory=dict)
    changed: bool = False

    def __post_init__(self) -> None:
        self.worktree = self.worktree.resolve()
        self.reader = RepoReader(self.worktree, include_untracked=True)

    # ------------------------------------------------------------------ files

    def _writable(self, path: str) -> Path:
        target = resolve_inside(self.worktree, path)
        rel = target.relative_to(self.worktree)
        if not rel.parts:
            raise ToolError("a file path is required, not the repo root")
        if rel.parts[0] in NOT_WRITABLE:
            raise ToolError(f"{rel.parts[0]}/ is not writable: packages come from install_packages, "
                            "downloads from fetch, and git is the orchestrator's")
        return target

    def write_file(self, args: dict) -> str:
        target = self._writable(str(args.get("path") or ""))
        content = str(args.get("content") or "")
        if len(content.encode("utf-8")) > MAX_WRITE_BYTES:
            raise ToolError(f"that is more than {MAX_WRITE_BYTES // 1000} kB; write data with code, not by hand")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        self.changed = True
        return f"wrote {target.relative_to(self.worktree).as_posix()} ({len(content.splitlines())} lines)"

    def replace_in_file(self, args: dict) -> str:
        target = self._writable(str(args.get("path") or ""))
        if not target.is_file():
            raise ToolError(f"{args.get('path')!r} doesn't exist; use write_file to create it")
        old, new = str(args.get("old") or ""), str(args.get("new") or "")
        text = target.read_text(encoding="utf-8")
        count = text.count(old) if old else 0
        if count > 1:
            raise ToolError(f"`old` appears {count} times; it must appear exactly once. "
                            "Include more surrounding lines to make it unique.")
        if count == 0:
            raise ToolError("`old` doesn't appear in the file. " + _nearest(text, old))
        target.write_text(text.replace(old, new), encoding="utf-8", newline="\n")
        self.changed = True
        return f"replaced 1 occurrence in {target.relative_to(self.worktree).as_posix()}"

    # ------------------------------------------------------------------ sandbox

    def run(self, args: dict) -> str:
        command = str(args.get("command") or "").strip()
        if not command:
            raise ToolError("a command is required")
        result = self.sandbox.run(command)
        self.changed = True  # a command can write files in /work
        head = f"exit code {result.exit_code}" + (" (timed out)" if result.timed_out else "")
        return head + "\n" + clip(result.output, self.config.output_chars)

    # ------------------------------------------------------------------ outside

    def install(self, specs: list[str], *, approved: bool = False) -> str:
        specs = [str(s).strip() for s in specs if str(s).strip()]
        if not specs:
            raise ToolError("name at least one package")
        if self.config.packages == "ask" and not approved:
            raise NeedsApproval("install", " ".join(specs), "sandbox.packages is ask")
        problems = [p for p in (self.package_check(s, min_age_days=self.config.min_package_age_days)
                                for s in specs) if p]
        if problems:
            raise ToolError("nothing was installed:\n- " + "\n- ".join(problems))
        result = self.installer(self.worktree, specs, self.config)
        if not result.ok:
            raise ToolError("pip failed:\n" + clip(result.output, self.config.output_chars))
        self.installed.update(result.installed)
        wanted = {outside.requirement_name(s).lower().replace("_", "-") for s in specs}
        versions = ", ".join(f"{n}=={v}" for n, v in result.installed.items() if n.replace("_", "-") in wanted)
        return f"installed {versions or ', '.join(specs)} ({len(result.installed)} packages in the environment)"

    def install_packages(self, args: dict) -> str:
        return self.install(list(args.get("names") or []))

    def fetch(self, args: dict, *, approved: bool = False) -> str:
        url = str(args.get("url") or "").strip()
        why = str(args.get("why") or "")
        if not approved and not outside.host_allowed(url, self.config.fetch_domains):
            outside.check_url(url, self.resolve)  # a private or non-http URL is refused outright, never queued
            raise NeedsApproval("download", url, why)
        try:
            path = self.downloader(url, self.worktree / ".data", domains=self.config.fetch_domains,
                                   max_bytes=self.config.max_download_mb * 1_000_000,
                                   filename=args.get("filename") or None, approved=approved, resolve=self.resolve)
        except outside.OffList as exc:
            # Seen live: a listed host (huggingface.co) redirected to an unlisted CDN.
            # A person decides on the whole download, redirects included.
            raise NeedsApproval("download", url, f"{why} (it redirects to {exc.host}, which isn't listed)") from exc
        return f"saved to .data/{path.name} ({path.stat().st_size} bytes); read-only at /work/.data/{path.name}"

    def request_external_action(self, args: dict) -> str:
        raise NeedsApproval(str(args.get("kind") or "other"), str(args.get("detail") or ""), str(args.get("why") or ""))

    # ------------------------------------------------------------------ the list

    def tools(self, finish: Callable[[dict], object]) -> list[Tool]:
        path = {"type": "string", "description": "Path relative to the repo root"}
        return self.reader.tools() + [
            Tool("write_file", "Create or overwrite a text file in the repo with the whole content.",
                 object_schema({"path": path, "content": {"type": "string"}}), self.write_file),
            Tool("replace_in_file", "Replace one exact, unique piece of text in a file.",
                 object_schema({"path": path, "old": {"type": "string"}, "new": {"type": "string"}}),
                 self.replace_in_file),
            Tool("run", "Run one shell command in the sandbox, from the repo root (/work). No network. "
                 "Shows the exit code and the output (long output is cut in the middle).",
                 object_schema({"command": {"type": "string"}}), self.run),
            Tool("install_packages", "Install PyPI packages into the sandbox's environment. Names are checked "
                 "on PyPI first; a name that doesn't exist or is brand new is refused.",
                 object_schema({"names": string_list("PyPI names, optionally with versions: torch>=2.2")}),
                 self.install_packages),
            Tool("fetch", "Download a file (model weights, a dataset) into .data/, read-only at /work/.data/. "
                 "Hosts outside the allowed list wait for a person's approval.",
                 object_schema({"url": {"type": "string"}, "filename": {"type": "string", "description": "Optional"},
                                "why": {"type": "string"}}, required=["url", "why"]), self.fetch),
            Tool("request_external_action", "Ask a person for something else from outside the sandbox, such as "
                 "network access for the code while it runs. Not for downloads: fetch asks for you when a "
                 "host needs approval. The build waits for the answer.",
                 object_schema({"kind": {"type": "string"}, "detail": {"type": "string"}, "why": {"type": "string"}}),
                 self.request_external_action),
            Tool("finish", "Stop building: say what you built, how you ran the plan's checks, and what they showed.",
                 object_schema({"summary": {"type": "string"}}), finish, finishes=True),
        ]
