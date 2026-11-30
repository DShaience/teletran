"""A POC's isolation and end: greenlight, abandon, report (PRD §7, §13).

The guarantees: the main working tree is never disturbed, a branch is never deleted,
and uncommitted work is never thrown away without being told to.
"""

import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from helpers import config, entry, git, git_repo
from teletran import git_ops, ops
from teletran.ledger import load_entry
from teletran.models import CheckResult, Evaluation, POCStatus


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


PLAN = {
    "hypothesis": "If we add a filter, F1 rises.", "approach": "Try it.", "steps": ["Write it", "Run it"],
    "kill_criteria": [], "dependencies": [], "budget_minutes": 30,
    "success_criteria": [{"description": "F1 rises", "check": "python poc/eval.py", "expect_output": "F1"}],
}


def outcome(status="completed-pass", recommendation="promote") -> Evaluation:
    check = CheckResult(description="F1 rises", check="python poc/eval.py", exit_code=0, excerpt="F1 0.91")
    return Evaluation(round=1, at=datetime.now(timezone.utc), run_id="run-1", checks=[check], status=status,
                      summary="F1 rose to 0.91.", recommendation=recommendation)


def built(repo: Path) -> Path:
    ops.greenlight(repo, "c1")
    ops.submit_plan(repo, "c1", PLAN)
    worktree = Path(ops.start_build(repo, "c1").isolation_path)
    (worktree / "result.txt").write_text("F1 0.91\n", encoding="utf-8")  # a check's output, not yet committed
    ops.record_build(repo, "c1", stop_reason="finished", summary="done", steps=3)
    return worktree


def test_an_outcome_reports_commits_and_reclaims_the_worktree(repo: Path) -> None:
    """The worktree goes (its .deps can be gigabytes); the branch, with what the
    checks wrote committed onto it, stays."""
    worktree = built(repo)

    result = ops.report_outcome(repo, "c1", outcome())

    report = result.report_path.read_text(encoding="utf-8")
    assert "`python poc/eval.py`: exit 0" in report and "F1 0.91" in report
    stored = load_entry(repo, "c1")
    assert stored.status == POCStatus.COMPLETED_PASS and stored.isolation_path is None
    assert not worktree.exists()
    assert "result.txt" in git(repo, "ls-tree", "-r", "--name-only", stored.branch)
    assert "c1" in git(repo, "log", "--oneline", "-1", "main")


def test_a_worktree_whose_packages_have_very_long_paths_is_still_removed(repo: Path) -> None:
    """Seen live on Windows: git hit 270-character paths in a torch venv, failed with
    255, and left the worktree deregistered but on disk."""
    worktree = built(repo)
    deep = worktree / ".deps" / "venv" / "lib" / ("d" * 60) / ("e" * 60) / ("f" * 60) / ("g" * 60)
    target = "\\\\?\\" + str(deep.resolve()) if os.name == "nt" else str(deep)
    os.makedirs(target)
    with open(os.path.join(target, "module.py"), "w") as handle:
        handle.write("x = 1\n")

    ops.report_outcome(repo, "c1", outcome())

    assert not worktree.exists() and load_entry(repo, "c1").isolation_path is None


@pytest.mark.parametrize(("candidate_id", "given", "built_first", "message"), [
    ("c1", outcome(), False, "only a built POC awaiting evaluation"),
    ("c1", outcome(status="retry"), True, "status must be one of"),
    ("c1", outcome(recommendation="ship it"), True, "recommendation must be one of"),
    ("../../../escaped", outcome(), False, "invalid candidate_id"),
])
def test_a_refused_outcome_writes_nothing(repo: Path, candidate_id, given, built_first, message) -> None:
    if built_first:
        built(repo)
    with pytest.raises(ops.OpsError, match=message):
        ops.report_outcome(repo, candidate_id, given)

    assert not (repo / "poc-results" / "c1" / "report.md").exists()
    assert not (repo.parent / "escaped").exists()
