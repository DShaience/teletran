"""Git operations: isolating a POC in its own worktree/branch, the commit protocol,
and the no-git workspace-copy fallback (PRD §13.1, §13.2).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

WORKSPACE_COPY_IGNORE = shutil.ignore_patterns(
    ".git", ".teletran", ".venv", "__pycache__", "*.egg-info", "poc-results"
)


def is_git_repo(repo_root: Path) -> bool:
    result = _run_git(repo_root, ["rev-parse", "--is-inside-work-tree"], check=False)
    return result.returncode == 0 and result.stdout.strip() == "true"


def create_poc_branch(repo_root: Path, poc_id: str, slug: str, base_branch: str) -> tuple[str, Path]:
    """Creates an isolated git worktree on a new poc/<id>-<slug> branch, so the
    Builder's work doesn't disturb whatever's checked out in the main working tree
    (or whoever else has it open). Returns (branch_name, worktree_path)."""
    branch_name = f"poc/{poc_id}-{slug}"
    worktree_path = repo_root / ".teletran" / "worktrees" / poc_id
    _run_git(repo_root, ["worktree", "add", "-b", branch_name, str(worktree_path), base_branch])
    return branch_name, worktree_path


def create_workspace_copy(repo_root: Path, poc_id: str) -> Path:
    """Fallback isolation when git is unavailable/disabled (PRD §13.2): a plain
    directory copy instead of a branch/worktree. poc-results/ is excluded --
    Teletran's own bookkeeping stays centralized in repo_root, not duplicated per POC."""
    workspace_path = repo_root / ".teletran" / "workspaces" / poc_id
    if not workspace_path.exists():
        shutil.copytree(repo_root, workspace_path, ignore=WORKSPACE_COPY_IGNORE)
    return workspace_path


def isolate_poc(repo_root: Path, poc_id: str, slug: str, base_branch: str) -> tuple[str, str, Path]:
    """Returns (isolation_mode, branch_or_none, path). isolation_mode is "branch" or
    "workspace" depending on whether repo_root is a git repo."""
    if is_git_repo(repo_root):
        branch_name, path = create_poc_branch(repo_root, poc_id, slug, base_branch)
        return "branch", branch_name, path
    return "workspace", "", create_workspace_copy(repo_root, poc_id)


def current_branch(repo_root: Path) -> str:
    result = _run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def head_commit(repo_root: Path) -> str | None:
    result = _run_git(repo_root, ["rev-parse", "HEAD"], check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def commit_base_branch(repo_root: Path, message: str, paths: list[str], base_branch: str) -> str:
    """Commits Teletran's own bookkeeping on the base branch, per the commit protocol
    in PRD §13.1 -- called only after report_outcome and after each Collector run,
    never on every write. Returns a human-readable status for the caller to surface.

    Refuses to commit when HEAD isn't on base_branch: the files are already written
    to disk either way, and committing poc-results/ onto whatever branch a human
    happened to check out would quietly break the "durable memory, independent of
    experimental code" guarantee that poc-results/ exists for."""
    if not is_git_repo(repo_root):
        return "not a git repo, nothing committed"

    checked_out = current_branch(repo_root)
    if checked_out != base_branch:
        return (
            f"NOT COMMITTED: HEAD is on {checked_out!r} but base_branch is "
            f"{base_branch!r}. Files are written to disk; commit them yourself once "
            "you're back on the base branch."
        )

    existing_paths = [p for p in paths if (repo_root / p).exists()]
    if not existing_paths:
        return "nothing to commit"

    # -f: poc-results/ is Teletran's own dedicated bookkeeping directory and must
    # always be trackable, even if the host repo's own .gitignore has a blanket
    # rule (e.g. a generic "*.log") that would otherwise silently exclude it.
    _run_git(repo_root, ["add", "-f", *existing_paths])
    nothing_staged = _run_git(repo_root, ["diff", "--cached", "--quiet"], check=False)
    if nothing_staged.returncode == 0:
        return "nothing changed, no commit needed"

    _run_git(repo_root, ["commit", "-m", message])
    return f"committed on {base_branch}"


def _run_git(repo_root: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=check,
    )
