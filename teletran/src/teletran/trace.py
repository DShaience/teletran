"""Run traces (PRD §18): one JSONL file per run, one JSON object per event.

The trace is the answer to "why did it do that?" It records the exact messages sent to
the model, the model's reasoning, its raw answer, every tool call and its result, and
every refusal from the operations layer, in order. Traces are debugging artefacts, not
the record of what was learned (that is the ledger), so they are gitignored.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

TRACES_DIR = Path("poc-results") / "traces"

# Event kinds. Kept as plain strings so a trace stays readable with grep and jq.
LLM_REQUEST = "llm_request"
LLM_RESPONSE = "llm_response"
LLM_ERROR = "llm_error"
TOOL_CALL = "tool_call"
TOOL_RESULT = "tool_result"
TRANSITION = "transition"
OPS_ERROR = "ops_error"
ERROR = "error"
NOTE = "note"

# Tool output can be large (a test run's log, a directory listing). The model sees a
# truncated version anyway; the trace keeps a little more, and always the full length.
MAX_TOOL_OUTPUT_CHARS = 20_000


def new_run_id(now: Optional[datetime] = None) -> str:
    """Sortable by time, unique within a second: 20261129T142501Z-3f9a."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(2)}"


def traces_dir(repo_root: Path) -> Path:
    return repo_root / TRACES_DIR


def _ensure_ignored(directory: Path) -> None:
    """A .gitignore inside the directory itself, so the trace can never be staged -- not
    by a human's `git add -A`, and not by commit_ledger, which stages all of poc-results."""
    directory.mkdir(parents=True, exist_ok=True)
    ignore = directory / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# Teletran run traces: local debugging data, never committed\n*\n", encoding="utf-8")


def truncate(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> dict[str, Any]:
    if len(text) <= limit:
        return {"text": text, "length": len(text)}
    return {"text": text[:limit], "length": len(text), "truncated": True}


@dataclass
class Tracer:
    """Appends events to one run's trace. Context (thread, role, candidate) set with
    `bind` is stamped on every event, so a caller doesn't thread it through by hand."""

    path: Optional[Path]
    run_id: str
    context: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def for_run(cls, repo_root: Path, run_id: Optional[str] = None) -> "Tracer":
        run_id = run_id or new_run_id()
        directory = traces_dir(repo_root)
        _ensure_ignored(directory)
        return cls(path=directory / f"{run_id}.jsonl", run_id=run_id)

    @classmethod
    def disabled(cls) -> "Tracer":
        return cls(path=None, run_id="untraced")

    def bind(self, **context: Any) -> "Tracer":
        """A tracer writing to the same file with extra context."""
        return Tracer(path=self.path, run_id=self.run_id, context={**self.context, **context})

    def event(self, kind: str, **payload: Any) -> None:
        if self.path is None:
            return
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            **self.context,
            "kind": kind,
            **payload,
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def read_trace(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def list_runs(repo_root: Path) -> list[Path]:
    directory = traces_dir(repo_root)
    if not directory.exists():
        return []
    return sorted(directory.glob("*.jsonl"))


def find_run(repo_root: Path, run_id: str) -> Optional[Path]:
    """Exact id, or a unique prefix, or 'last'."""
    runs = list_runs(repo_root)
    if run_id == "last":
        return runs[-1] if runs else None
    matches = [p for p in runs if p.stem == run_id] or [p for p in runs if p.stem.startswith(run_id)]
    return matches[0] if len(matches) == 1 else None


# --------------------------------------------------------------------------- reading


def _one_line(text: str, limit: int) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def format_event(event: dict[str, Any], full: bool = False) -> list[str]:
    """Human-readable lines for one event: a timeline by default, everything with full."""
    kind = event.get("kind")
    ts = str(event.get("ts", ""))[11:19]
    who = event.get("role") or ""
    subject = f" [{event['candidate_id']}]" if event.get("candidate_id") else ""
    if kind == LLM_REQUEST:
        if not full:
            return []
        lines = [f"{ts} {who}{subject} -> model {event.get('model')} "
                 f"(thinking={'on' if event.get('thinking') else 'off'}, max_tokens={event.get('max_tokens')})"]
        for message in event.get("messages") or []:
            lines.append(f"    [{message.get('role')}] {message.get('content') or ''}")
        return lines
    if kind == LLM_RESPONSE:
        usage = event.get("usage") or {}
        calls = ", ".join(c.get("name", "?") for c in event.get("tool_calls") or [])
        head = (f"{ts} {who}{subject} model {event.get('elapsed_seconds')}s, "
                f"{usage.get('prompt_tokens', '?')} in / {usage.get('completion_tokens', '?')} out"
                + (f", thought {len(event.get('reasoning') or '')} chars" if event.get("reasoning") else "")
                + (f" -> {calls}" if calls else ""))
        lines = [head]
        if full and event.get("reasoning"):
            lines.append("    reasoning: " + event["reasoning"])
        if event.get("content"):
            lines.append("    answer: " + (event["content"] if full else _one_line(event["content"], 160)))
        return lines
    if kind == TOOL_CALL:
        args = json.dumps(event.get("arguments"), ensure_ascii=False) if event.get("arguments") is not None \
            else f"<invalid JSON: {event.get('raw_arguments')}>"
        return [f"    call {event.get('tool')}({args if full else _one_line(args, 120)})"]
    if kind == TOOL_RESULT:
        result = event.get("result") or {}
        if isinstance(result, str):  # written so by an early 13f build
            result = {"text": result}
        text = result.get("text", "")
        size = f"{result.get('length', len(text))} chars"
        if full:
            return [f"    result ({size}):", *("      " + line for line in text.splitlines())]
        return [f"    -> {_one_line(text, 120)} ({size})"]
    if kind in (LLM_ERROR, OPS_ERROR, ERROR):
        return [f"{ts} {who}{subject} ! {kind}: {event.get('error')}"]
    if kind == NOTE:
        return [f"{ts} {who}{subject} note to model: {event.get('text') if full else _one_line(event.get('text', ''), 140)}"]
    if kind == TRANSITION:
        details = {k: v for k, v in event.items() if k not in ("ts", "run_id", "kind", "role", "candidate_id", "stage")}
        return [f"{ts} {who}{subject} == {event.get('stage')} {details if details else ''}".rstrip()]
    return [f"{ts} {kind}: {_one_line(json.dumps(event, default=str), 160)}"]
