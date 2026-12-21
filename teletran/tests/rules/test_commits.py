"""Teletran's own commits (PRD §13): bookkeeping lands on the base branch or nowhere."""

from pathlib import Path

import pytest

from helpers import config, entry, git, git_repo
from teletran import git_ops, ops
from teletran.orchestrator.build import open_checkpointer
from teletran.trace import Tracer


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git_repo(tmp_path)
    config(tmp_path, "product_name: Widget\nbase_branch: main\n")
    git(tmp_path, "add", "poc-mas.yaml")
    git(tmp_path, "commit", "-q", "-m", "config")
    return tmp_path


def test_a_triage_pass_is_committed_once_with_its_note(repo: Path) -> None:
    entry(repo, "c1")
    entry(repo, "c2")

    result = ops.commit_ledger(repo, "triaged 2 candidates")

    assert result.files == 2 and "committed on" in result.commit_status
    assert "triaged 2 candidates" in git(repo, "log", "-1", "--format=%s")
    assert ops.commit_ledger(repo).committed_anything is False, "nothing left to commit"


def test_nothing_is_committed_off_the_base_branch(repo: Path) -> None:
    """A human switching branches in the main tree must not cause Teletran to commit
    poc-results onto whatever happens to be checked out."""
    entry(repo, "c1")
    git(repo, "checkout", "-q", "-b", "some-feature")

    result = ops.commit_ledger(repo)

    assert "NOT COMMITTED" in result.commit_status and "some-feature" in result.commit_status
    assert git(repo, "log", "--format=%s").count("\n") == 2


def test_bookkeeping_is_committed_even_when_the_host_repo_ignores_it(repo: Path) -> None:
    """Regression: a blanket '*.log' rule in the host repo hid collector.log."""
    (repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
    log = repo / "poc-results" / "collector.log"
    log.parent.mkdir()
    log.write_text("a run happened", encoding="utf-8")

    git_ops.commit_base_branch(repo, "collector run", ["poc-results/collector.log"], "main")

    assert "collector run" in git(repo, "log", "-1", "--format=%s")


def test_traces_and_checkpoints_are_never_committed_and_untracked_if_they_were(repo: Path) -> None:
    """Seen live: `add -f` overrode their own .gitignore files, and every trace (full
    prompts, repo excerpts) and the checkpoint database went into the history."""
    Tracer.for_run(repo, "run-1").event("note", text="a prompt")
    open_checkpointer(repo).conn.close()
    old = repo / "poc-results" / "traces" / "run-0.jsonl"
    old.write_text("{}\n", encoding="utf-8")
    git(repo, "add", "-f", "poc-results/traces/run-0.jsonl")
    git(repo, "commit", "-q", "-m", "an install that hit the bug")
    entry(repo, "c1")

    ops.commit_ledger(repo)

    tracked = git(repo, "ls-files", "poc-results")
    assert "ledger/c1.yaml" in tracked
    assert "traces" not in tracked and ".state" not in tracked
    assert old.exists()  # untracked, not deleted


@pytest.mark.parametrize("paths", [["README.md"], ["does-not-exist"]])
def test_a_commit_with_nothing_to_record_is_skipped(repo: Path, paths) -> None:
    git_ops.commit_base_branch(repo, "should not happen", paths, "main")

    assert git(repo, "log", "--format=%s").count("\n") == 2


def test_outside_git_there_is_nothing_to_commit_and_no_error(tmp_path: Path) -> None:
    config(tmp_path)
    entry(tmp_path, "c1")

    assert git_ops.uncommitted_teletran_paths(tmp_path) == []
    git_ops.commit_base_branch(tmp_path, "x", ["poc-results"], "main")
