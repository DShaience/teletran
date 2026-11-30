"""A POC's isolation and end: greenlight, abandon, report (PRD §7, §13).

The guarantees: the main working tree is never disturbed, a branch is never deleted,
and uncommitted work is never thrown away without being told to.
"""

from pathlib import Path

import pytest

from helpers import config, entry, git, git_repo
from teletran import git_ops, ops
from teletran.ledger import load_entry
from teletran.models import POCStatus


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git_repo(tmp_path)
    config(tmp_path, "product_name: Widget\nbase_branch: main\n")
    entry(tmp_path, "c1", POCStatus.SCORED, title="My Great Idea")
    return tmp_path


def test_greenlight_isolates_the_poc_without_touching_the_main_tree(repo: Path) -> None:
    result = ops.greenlight(repo, "c1", "worth a shot")

    assert (result.mode, result.entry.branch) == ("branch", "poc/c1-my-great-idea")
    assert (result.path / "README.md").exists()
    assert git(repo, "branch", "--show-current").strip() == "main"
    assert ".teletran" not in git(repo, "status", "--porcelain")  # the worktree inside it doesn't show


def test_without_git_a_poc_gets_a_copy_without_bookkeeping(tmp_path: Path) -> None:
    config(tmp_path)
    entry(tmp_path, "c1", POCStatus.SCORED)
    (tmp_path / "src.py").write_text("print('hi')\n", encoding="utf-8")

    result = ops.greenlight(tmp_path, "c1")

    assert result.mode == "workspace"
    assert (result.path / "src.py").exists()
    assert not (result.path / "poc-results").exists()


def test_abandoning_removes_the_worktree_and_keeps_the_branch(repo: Path) -> None:
    worktree = ops.greenlight(repo, "c1").path

    result = ops.abandon_poc(repo, "c1", "stopped looking worthwhile")

    assert not worktree.exists()
    assert git_ops.branch_exists(repo, result.kept_branch)
    assert load_entry(repo, "c1").status == POCStatus.KILLED_EARLY


def test_abandoning_refuses_to_lose_uncommitted_work_unless_told(repo: Path) -> None:
    worktree = ops.greenlight(repo, "c1").path
    (worktree / "experiment.py").write_text("print('wip')\n", encoding="utf-8")

    with pytest.raises(ops.OpsError, match="experiment.py"):
        ops.abandon_poc(repo, "c1", "changed my mind")
    assert worktree.exists() and load_entry(repo, "c1").status == POCStatus.GREENLIT

    ops.abandon_poc(repo, "c1", "not worth finishing", discard_uncommitted=True)
    assert not worktree.exists()


def test_a_workspace_copy_is_only_removed_when_told(tmp_path: Path) -> None:
    """A copy has no branch behind it, so nothing in it is recoverable."""
    workspace = tmp_path / "copy"
    workspace.mkdir()

    with pytest.raises(ValueError, match="not a git worktree"):
        git_ops.remove_poc_isolation(tmp_path, "workspace", workspace)
    git_ops.remove_poc_isolation(tmp_path, "workspace", workspace, discard_uncommitted=True)

    assert not workspace.exists()


@pytest.mark.parametrize(
    ("greenlit", "reason", "message"),
    [(True, "   ", "reason is required"), (False, "nope", "scored")],
)
def test_a_refused_abandon_changes_nothing(repo: Path, greenlit, reason, message) -> None:
    if greenlit:
        ops.greenlight(repo, "c1")
    before = load_entry(repo, "c1").status

    with pytest.raises(ops.OpsError, match=message):
        ops.abandon_poc(repo, "c1", reason)

    assert load_entry(repo, "c1").status == before


def test_greenlighting_again_reattaches_the_same_branch(repo: Path) -> None:
    """create_poc_branch used to hard-fail once the branch existed. Greenlighting a
    live POC is refused outright; after an abandon, the same branch comes back."""
    first = ops.greenlight(repo, "c1")
    with pytest.raises(ops.OpsError, match="already greenlit"):
        ops.greenlight(repo, "c1")
    ops.abandon_poc(repo, "c1", "too early")
    reopened = load_entry(repo, "c1")
    reopened.status = POCStatus.SCORED
    from teletran.ledger import save_entry
    save_entry(repo, reopened)

    again = ops.greenlight(repo, "c1", "second look")

    assert again.path.exists() and again.entry.branch == first.entry.branch


def test_an_outcome_writes_the_report_and_commits_it(repo: Path) -> None:
    entry(repo, "c1", POCStatus.IN_PROGRESS)

    result = ops.report_outcome(repo, "c1", status="completed-pass", evidence="Worked on 20 samples.",
                                summary="Signs of oil.", recommendation="promote")

    assert "Signs of oil." in result.report_path.read_text(encoding="utf-8")
    assert load_entry(repo, "c1").status == POCStatus.COMPLETED_PASS
    assert "c1" in git(repo, "log", "--oneline", "-1")


@pytest.mark.parametrize(("candidate_id", "status", "message"), [
    ("c1", "greenlit", "status must be one of"),
    ("c1", "nonsense", "status must be one of"),
    ("../../../escaped", "completed-pass", "invalid candidate_id"),
])
def test_a_refused_outcome_writes_nothing(repo: Path, candidate_id, status, message) -> None:
    with pytest.raises(ops.OpsError, match=message):
        ops.report_outcome(repo, candidate_id, status=status, evidence="x", summary="x", recommendation="x")

    assert not (repo / "poc-results" / "c1").exists()
    assert not (repo.parent / "escaped").exists()
