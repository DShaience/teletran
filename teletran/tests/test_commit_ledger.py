"""Committing a triage pass, and making uncommitted decisions visible.

Scoring, dismissing, greenlighting and rejecting write ledger files but aren't
commit points (PRD §13.1). Nothing is lost -- the files are on disk and the next
Collector run commits them -- but without a scheduled Collector a session's
decisions can sit uncommitted until someone switches branches and wonders what
these changes are. Found while smoke-testing Phase 7.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from teletran import git_ops
from teletran.config import DEFAULT_CONFIG_FILENAME, ProductConfig, save_config
from teletran.ledger import save_entry
from teletran.mcp_server.server import build_server
from teletran.models import (
    LedgerEntry,
    POCStatus,
    ScoreBreakdown,
    ScoreHistoryEntry,
)

from brief_helpers import approve_minimal_brief


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    _git(tmp_path.parent, "init", str(tmp_path))
    _git(tmp_path, "config", "user.email", "t@test.local")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "initial")
    save_config(
        ProductConfig(product_name="Widget", base_branch=git_ops.current_branch(tmp_path)),
        tmp_path / DEFAULT_CONFIG_FILENAME,
    )
    return tmp_path


def _scored_entry(entry_id: str = "gh--lab--tool") -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title="A tool",
        normalized_title="a tool",
        first_seen_at=now,
        last_seen_at=now,
        status=POCStatus.SCORED,
        score_history=[
            ScoreHistoryEntry(
                date=now,
                weights_used={"relevance": 1.0},
                brief_version=1,
                score=ScoreBreakdown(
                    relevance=4,
                    impact=4,
                    feasibility=4,
                    time_to_signal=4,
                    weighted_total=18.0,
                    product_fit="fits",
                    impact_for_product="helps",
                    references=["https://example.test"],
                ),
            )
        ],
    )


def _call(server, name: str, arguments: dict) -> str:
    async def run() -> str:
        result = await server.call_tool(name, arguments)
        content = result.content if hasattr(result, "content") else result[0]
        return content[0].text if isinstance(content, list) else str(content)

    return asyncio.run(run())


def _read(server, uri: str) -> dict:
    async def run() -> str:
        contents = list(await server.read_resource(uri))
        return contents[0].content

    return json.loads(asyncio.run(run()))


def test_commit_ledger_commits_pending_decisions(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    save_entry(repo, _scored_entry())
    server = build_server(repo)
    assert git_ops.uncommitted_teletran_paths(repo), "the ledger file should be pending"

    message = _call(server, "commit_ledger", {"note": "triaged 20 candidates"})

    assert "committed on" in message
    assert git_ops.uncommitted_teletran_paths(repo) == []
    log = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--pretty=%s"], capture_output=True, text=True
    ).stdout
    assert "Triage:" in log
    assert "triaged 20 candidates" in log


def test_commit_ledger_says_so_when_there_is_nothing_to_do(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    save_entry(repo, _scored_entry())
    server = build_server(repo)
    _call(server, "commit_ledger", {})

    message = _call(server, "commit_ledger", {})

    assert "nothing to commit" in message


def test_commit_ledger_refuses_off_the_base_branch(tmp_path: Path) -> None:
    """Committing poc-results onto whatever branch happens to be checked out would
    break the durable-memory guarantee poc-results exists for."""
    repo = _repo(tmp_path)
    save_entry(repo, _scored_entry())
    _git(repo, "checkout", "-q", "-b", "some-feature")
    server = build_server(repo)

    message = _call(server, "commit_ledger", {})

    assert "NOT COMMITTED" in message
    assert "some-feature" in message


def test_a_triage_decision_reminds_you_that_nothing_is_committed(tmp_path: Path) -> None:
    """The reminder lands where the decision is made, rather than in a resource the
    agent may not read again. The ranked table stays a plain array."""
    repo = _repo(tmp_path)
    approve_minimal_brief(repo)
    save_entry(repo, _scored_entry("gh--lab--one"))
    save_entry(repo, _scored_entry("gh--lab--two"))
    server = build_server(repo)

    message = _call(
        server, "reject", {"candidate_id": "gh--lab--one", "reason": "not worth building"}
    )

    assert "commit_ledger" in message
    assert "uncommitted" in message


def test_no_reminder_once_the_ledger_is_committed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    approve_minimal_brief(repo)
    save_entry(repo, _scored_entry("gh--lab--one"))
    server = build_server(repo)
    _call(server, "commit_ledger", {})

    message = _call(
        server, "reject", {"candidate_id": "gh--lab--one", "reason": "not worth building"}
    )

    assert "commit_ledger" not in message


def test_the_ranked_table_is_still_a_plain_array(tmp_path: Path) -> None:
    """Reshaping the most-read resource mid-trial would break the driving agent."""
    repo = _repo(tmp_path)
    approve_minimal_brief(repo)
    save_entry(repo, _scored_entry())
    server = build_server(repo)

    view = _read(server, "poc-mas://ranked-table")

    assert isinstance(view, list)


def test_uncommitted_paths_is_empty_outside_a_git_repo(tmp_path: Path) -> None:
    assert git_ops.uncommitted_teletran_paths(tmp_path) == []
