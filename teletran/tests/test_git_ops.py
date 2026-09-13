import subprocess
from pathlib import Path

from teletran import git_ops


def _init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, check=True)
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=path, check=True)


def test_is_git_repo_true_for_real_repo(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)

    assert git_ops.is_git_repo(tmp_path) is True


def test_is_git_repo_false_for_plain_directory(tmp_path: Path) -> None:
    assert git_ops.is_git_repo(tmp_path) is False


def test_create_poc_branch_creates_isolated_worktree_without_disturbing_main(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)

    branch_name, worktree_path = git_ops.create_poc_branch(tmp_path, "POC-1", "my-idea", "main")

    assert branch_name == "poc/POC-1-my-idea"
    assert worktree_path.exists()
    assert (worktree_path / "README.md").exists()

    current = subprocess.run(
        ["git", "branch", "--show-current"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert current.stdout.strip() == "main"


def test_create_workspace_copy_excludes_git_and_bookkeeping(tmp_path: Path) -> None:
    (tmp_path / "poc-results").mkdir()
    (tmp_path / "poc-results" / "ledger.yaml").write_text("x", encoding="utf-8")
    (tmp_path / "src.py").write_text("print('hi')\n", encoding="utf-8")

    workspace = git_ops.create_workspace_copy(tmp_path, "POC-1")

    assert (workspace / "src.py").exists()
    assert not (workspace / "poc-results").exists()


def test_isolate_poc_uses_branch_mode_for_git_repo(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)

    mode, branch_name, path = git_ops.isolate_poc(tmp_path, "POC-1", "my-idea", "main")

    assert mode == "branch"
    assert branch_name == "poc/POC-1-my-idea"
    assert path.exists()


def test_isolate_poc_uses_workspace_mode_without_git(tmp_path: Path) -> None:
    mode, branch_name, path = git_ops.isolate_poc(tmp_path, "POC-1", "my-idea", "main")

    assert mode == "workspace"
    assert branch_name == ""
    assert path.exists()


def test_commit_base_branch_commits_when_something_staged(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    (tmp_path / "poc-results").mkdir()
    (tmp_path / "poc-results" / "note.txt").write_text("hello", encoding="utf-8")

    git_ops.commit_base_branch(tmp_path, "test commit", ["poc-results"], "main")

    log = subprocess.run(
        ["git", "log", "--oneline", "-1"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert "test commit" in log.stdout


def test_commit_base_branch_is_noop_when_nothing_changed(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)

    git_ops.commit_base_branch(tmp_path, "should not happen", ["README.md"], "main")

    log = subprocess.run(
        ["git", "log", "--oneline"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert log.stdout.count("\n") == 1


def test_commit_base_branch_is_noop_for_missing_paths(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)

    git_ops.commit_base_branch(tmp_path, "should not error", ["does-not-exist"], "main")

    log = subprocess.run(
        ["git", "log", "--oneline"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert log.stdout.count("\n") == 1


def test_commit_base_branch_force_adds_paths_ignored_by_gitignore(tmp_path: Path) -> None:
    """Regression test: a host repo's own .gitignore (e.g. a blanket '*.log' rule,
    which this very project's .gitignore has) must not prevent Teletran from
    committing its own poc-results/ bookkeeping."""
    _init_git_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("*.log\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add gitignore"], cwd=tmp_path, check=True)

    (tmp_path / "poc-results").mkdir()
    (tmp_path / "poc-results" / "collector.log").write_text("a run happened", encoding="utf-8")

    git_ops.commit_base_branch(tmp_path, "collector run", ["poc-results/collector.log"], "main")

    log = subprocess.run(
        ["git", "log", "--oneline", "-1"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert "collector run" in log.stdout


def test_commit_base_branch_is_noop_outside_git_repo(tmp_path: Path) -> None:
    (tmp_path / "poc-results").mkdir()
    (tmp_path / "poc-results" / "note.txt").write_text("hello", encoding="utf-8")

    git_ops.commit_base_branch(tmp_path, "should not error", ["poc-results"], "main")


def test_commit_base_branch_refuses_when_head_is_not_on_base_branch(tmp_path: Path) -> None:
    """A human switching branches in the main working tree must not cause Teletran
    to quietly commit poc-results/ onto whatever happened to be checked out."""
    _init_git_repo(tmp_path)
    subprocess.run(["git", "checkout", "-q", "-b", "some-other-branch"], cwd=tmp_path, check=True)
    (tmp_path / "poc-results").mkdir()
    (tmp_path / "poc-results" / "note.txt").write_text("hello", encoding="utf-8")

    status = git_ops.commit_base_branch(tmp_path, "should not land here", ["poc-results"], "main")

    assert "NOT COMMITTED" in status
    assert "some-other-branch" in status
    log = subprocess.run(
        ["git", "log", "--oneline"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert "should not land here" not in log.stdout
