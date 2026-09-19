"""Abandoning a POC: reclaim the worktree, keep the branch, never lose work silently.

Abandoning mid-flight is the expected outcome of a cheap experiment, not a failure.
Until this existed the only way back was a manual `git worktree remove` outside any
tool Teletran exposes (live trial, pre-trial read, finding 1).
"""

from __future__ import annotations

import asyncio
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from teletran import git_ops
from teletran.config import DEFAULT_CONFIG_FILENAME, ProductConfig, save_config
from teletran.ledger import load_entry, save_entry
from teletran.mcp_server.server import build_server
from teletran.models import LedgerEntry, POCStatus


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    _git(tmp_path.parent, "init", str(tmp_path))
    _git(tmp_path, "config", "user.email", "t@test.local")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "initial")
    branch = git_ops.current_branch(tmp_path)
    save_config(
        ProductConfig(product_name="Widget", base_branch=branch),
        tmp_path / DEFAULT_CONFIG_FILENAME,
    )
    return tmp_path


def _entry(entry_id: str = "gh--lab--tool") -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title="A tool",
        normalized_title="a tool",
        first_seen_at=now,
        last_seen_at=now,
        status=POCStatus.SCORED,
    )


def _call(server, name: str, arguments: dict) -> str:
    async def run() -> str:
        result = await server.call_tool(name, arguments)
        content = result.content if hasattr(result, "content") else result[0]
        return content[0].text if isinstance(content, list) else str(content)

    return asyncio.run(run())


def _greenlit(tmp_path: Path):
    repo = _repo(tmp_path)
    save_entry(repo, _entry())
    server = build_server(repo)
    _call(server, "greenlight", {"candidate_id": "gh--lab--tool", "notes": "worth a try"})
    return repo, server, load_entry(repo, "gh--lab--tool")


def test_abandon_removes_the_worktree_and_keeps_the_branch(tmp_path: Path) -> None:
    repo, server, entry = _greenlit(tmp_path)
    worktree = Path(entry.isolation_path)
    assert worktree.exists()

    message = _call(
        server,
        "abandon_poc",
        {"candidate_id": "gh--lab--tool", "reason": "the approach stopped looking worthwhile"},
    )

    assert "abandoned" in message
    assert not worktree.exists()
    assert git_ops.branch_exists(repo, entry.branch), "the branch must survive -- PRD §13"

    after = load_entry(repo, "gh--lab--tool")
    assert after.status is POCStatus.KILLED_EARLY
    assert "stopped looking worthwhile" in after.decision_reason
    assert after.isolation_path is None


def test_abandon_refuses_to_throw_away_uncommitted_work(tmp_path: Path) -> None:
    """The branch survives, so work can be saved -- but only if we don't delete it first."""
    repo, server, entry = _greenlit(tmp_path)
    (Path(entry.isolation_path) / "experiment.py").write_text("print('wip')\n", encoding="utf-8")

    message = _call(
        server, "abandon_poc", {"candidate_id": "gh--lab--tool", "reason": "changed my mind"}
    )

    assert "error" in message
    assert "experiment.py" in message
    assert "discard_uncommitted" in message
    assert Path(entry.isolation_path).exists()
    assert load_entry(repo, "gh--lab--tool").status is POCStatus.GREENLIT


def test_abandon_discards_when_told_to(tmp_path: Path) -> None:
    repo, server, entry = _greenlit(tmp_path)
    (Path(entry.isolation_path) / "experiment.py").write_text("print('wip')\n", encoding="utf-8")

    message = _call(
        server,
        "abandon_poc",
        {
            "candidate_id": "gh--lab--tool",
            "reason": "not worth finishing",
            "discard_uncommitted": True,
        },
    )

    assert "abandoned" in message
    assert not Path(entry.isolation_path).exists()
    assert load_entry(repo, "gh--lab--tool").status is POCStatus.KILLED_EARLY


def test_abandon_requires_a_reason(tmp_path: Path) -> None:
    _, server, _ = _greenlit(tmp_path)

    message = _call(server, "abandon_poc", {"candidate_id": "gh--lab--tool", "reason": "   "})

    assert "error" in message
    assert "reason is required" in message


def test_only_a_live_poc_can_be_abandoned(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    save_entry(repo, _entry())  # still 'scored', never greenlit
    server = build_server(repo)

    message = _call(server, "abandon_poc", {"candidate_id": "gh--lab--tool", "reason": "nope"})

    assert "error" in message
    assert "scored" in message


def test_regreenlighting_after_abandoning_works(tmp_path: Path) -> None:
    """create_poc_branch used to hard-fail once the branch existed."""
    repo, server, entry = _greenlit(tmp_path)
    _call(server, "abandon_poc", {"candidate_id": "gh--lab--tool", "reason": "too early"})

    reloaded = load_entry(repo, "gh--lab--tool")
    reloaded.status = POCStatus.SCORED
    save_entry(repo, reloaded)

    message = _call(server, "greenlight", {"candidate_id": "gh--lab--tool", "notes": "second look"})

    assert "greenlit" in message
    again = load_entry(repo, "gh--lab--tool")
    assert Path(again.isolation_path).exists()
    assert again.branch == entry.branch  # the same branch, reattached


def test_greenlighting_twice_in_a_row_is_not_an_error(tmp_path: Path) -> None:
    repo, server, entry = _greenlit(tmp_path)

    message = _call(server, "greenlight", {"candidate_id": "gh--lab--tool", "notes": "again"})

    assert "greenlit" in message
    assert Path(load_entry(repo, "gh--lab--tool").isolation_path).exists()


def test_workspace_copies_refuse_removal_unless_discard_is_explicit(tmp_path: Path) -> None:
    """A workspace copy has no branch behind it, so nothing in it is recoverable."""
    workspace = tmp_path / "copy"
    workspace.mkdir()
    (workspace / "file.txt").write_text("work\n", encoding="utf-8")

    with pytest.raises(ValueError) as excinfo:
        git_ops.remove_poc_isolation(tmp_path, "workspace", workspace)

    assert "not a git worktree" in str(excinfo.value)
    assert workspace.exists()

    git_ops.remove_poc_isolation(tmp_path, "workspace", workspace, discard_uncommitted=True)
    assert not workspace.exists()
