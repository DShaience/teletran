"""Git operations: isolating a POC in its own worktree/branch, the commit protocol,
and the no-git workspace-copy fallback (PRD §13.1, §13.2).
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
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
    # Idempotent: re-greenlighting a candidate whose worktree still exists should
    # reattach to it, not hard-fail on "already exists". Abandoning removes the
    # worktree but keeps the branch, so the branch alone may survive from last time.
    if worktree_path.exists():
        return branch_name, worktree_path
    if branch_exists(repo_root, branch_name):
        _run_git(repo_root, ["worktree", "add", str(worktree_path), branch_name])
        return branch_name, worktree_path
    _run_git(repo_root, ["worktree", "add", "-b", branch_name, str(worktree_path), base_branch])
    return branch_name, worktree_path


def branch_exists(repo_root: Path, branch_name: str) -> bool:
    result = _run_git(
        repo_root, ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch_name}"], check=False
    )
    return result.returncode == 0


def uncommitted_paths(worktree_path: Path) -> list[str]:
    """What would be lost if this worktree were removed right now."""
    result = _run_git(worktree_path, ["status", "--porcelain"], check=False)
    if result.returncode != 0:
        return []
    return [line[3:].strip() for line in result.stdout.splitlines() if line.strip()]


def remove_poc_isolation(
    repo_root: Path, isolation_mode: str, isolation_path: Path, discard_uncommitted: bool = False
) -> str:
    """Remove a POC's workspace, and never its branch.

    PRD §13: the code may be worth something later and a branch costs nothing, so
    abandoning reclaims the working directory only. Uncommitted work is different --
    it exists nowhere else -- so removal refuses until it's committed onto the branch
    that survives, or explicitly discarded.
    """
    if isolation_mode == "workspace":
        # A workspace copy has no branch behind it, so everything in it is unrecoverable.
        if not discard_uncommitted:
            raise ValueError(
                f"{isolation_path} is a workspace copy, not a git worktree, so nothing in "
                "it is recoverable once removed. Pass discard_uncommitted=true to delete it."
            )
        shutil.rmtree(isolation_path, ignore_errors=True)
        return f"deleted workspace copy at {isolation_path}"

    if not isolation_path.exists():
        return "no worktree to remove"
    check_worktree_link(repo_root, isolation_path)

    pending = uncommitted_paths(isolation_path)
    if pending and not discard_uncommitted:
        preview = ", ".join(pending[:5]) + ("..." if len(pending) > 5 else "")
        raise ValueError(
            f"{len(pending)} uncommitted change(s) in {isolation_path}: {preview}. Commit them "
            "onto the POC branch (which is kept) before abandoning, or pass "
            "discard_uncommitted=true to throw them away."
        )

    # Teletran's own, never committed: gone first, by Teletran. Seen live: git deleting
    # a torch venv on Windows hit 270-character paths, failed with 255, and left the
    # worktree deregistered but on disk.
    for own in (".deps", ".data"):
        remove_tree(isolation_path / own)
    args = ["worktree", "remove", str(isolation_path)]
    if discard_uncommitted:
        args.append("--force")
    _run_git(repo_root, args)
    return f"removed worktree at {isolation_path}; the branch is kept"


def remove_tree(path: Path) -> None:
    """shutil.rmtree, past Windows' 260-character path limit and read-only files."""
    if not path.exists():
        return
    target = str(path.resolve())
    if os.name == "nt" and not target.startswith("\\\\?\\"):
        target = "\\\\?\\" + target

    def writable_then_retry(function, failed, *_):
        if function is os.scandir:
            # Can't be listed: seen live, the venv's lib64, a Linux symlink made in the
            # container, which Windows can't open (WinError 1920). It's removed as an
            # entry when its parent is emptied, below.
            return
        try:
            os.chmod(failed, stat.S_IWRITE)
        except OSError:
            pass
        try:
            function(failed)
        except OSError:
            os.unlink(failed)

    handler = {"onexc": writable_then_retry} if sys.version_info >= (3, 12) else {"onerror": writable_then_retry}
    shutil.rmtree(target, **handler)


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
    # The worktrees live inside the host repo. A .gitignore of its own keeps them out
    # of the host's `git status` without editing the host's .gitignore.
    own = repo_root / ".teletran"
    own.mkdir(exist_ok=True)
    if not (own / ".gitignore").exists():
        (own / ".gitignore").write_text("# Teletran's POC worktrees and workspaces\n*\n", encoding="utf-8")
    if is_git_repo(repo_root):
        branch_name, path = create_poc_branch(repo_root, poc_id, slug, base_branch)
        return "branch", branch_name, path
    return "workspace", "", create_workspace_copy(repo_root, poc_id)


def uncommitted_teletran_paths(repo_root: Path) -> list[str]:
    """Teletran's own bookkeeping files that differ from HEAD.

    Triage tools write ledger entries but aren't commit points (PRD §13.1), so a
    session's decisions can sit on disk until something else commits them. Counting
    them is what makes that visible rather than merely true.
    """
    if not is_git_repo(repo_root):
        return []
    result = _run_git(
        repo_root,
        ["status", "--porcelain", "--untracked-files=all", "--", "poc-results", "poc-mas.yaml"],
        check=False,
    )
    if result.returncode != 0:
        return []
    return [line[3:].strip() for line in result.stdout.splitlines() if line.strip()]


def current_branch(repo_root: Path) -> str:
    result = _run_git(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def head_commit(repo_root: Path) -> str | None:
    result = _run_git(repo_root, ["rev-parse", "HEAD"], check=False)
    return result.stdout.strip() if result.returncode == 0 else None


NEVER_COMMITTED = ("poc-results/traces", "poc-results/.state")
"""Local debugging data and execution state: each ignores itself, and -f must not override that."""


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
    # -f also overrides Teletran's own "never commit" .gitignore files, so those
    # directories are excluded by name. Seen live: every trace (prompts, repo
    # excerpts) and the checkpoint database had been committed this way; an install
    # that has them tracked gets them untracked here (the files stay on disk).
    _run_git(repo_root, ["add", "-f", "--", *existing_paths, *(f":(exclude){p}" for p in NEVER_COMMITTED)])
    _run_git(repo_root, ["rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", *NEVER_COMMITTED])
    nothing_staged = _run_git(repo_root, ["diff", "--cached", "--quiet"], check=False)
    if nothing_staged.returncode == 0:
        return "nothing changed, no commit needed"

    _run_git(repo_root, ["commit", "-m", message])
    return f"committed on {base_branch}"


MAX_COMMITTED_FILE_BYTES = 5_000_000
POC_EXCLUDES = [":(exclude).deps", ":(exclude).data"]


def check_worktree_link(repo_root: Path, worktree: Path) -> None:
    """The worktree's `.git` file must still point into the host repo's own
    .git/worktrees/. Code in the sandbox can write the worktree; if it could aim
    `.git` at a directory it planted, that directory's config (core.fsmonitor, for
    one) would run commands on the host at the next git call. The sandbox mounts
    `.git` read-only; this is the check that doesn't depend on that."""
    link = worktree / ".git"
    if not link.is_file():
        raise ValueError(f"{link} is not a worktree link file; refusing to run git there")
    text = link.read_text(encoding="utf-8", errors="replace").strip()
    if not text.startswith("gitdir:"):
        raise ValueError(f"{link} doesn't hold a gitdir line; refusing to run git there")
    gitdir = Path(text[len("gitdir:"):].strip())
    if not gitdir.is_absolute():
        gitdir = worktree / gitdir
    admin = (repo_root / ".git" / "worktrees").resolve()
    if admin not in gitdir.resolve().parents:
        raise ValueError(f"{link} points outside {admin}; refusing to run git there")


def is_link(path: Path) -> bool:
    """A symlink, or on Windows any reparse point. A link the Builder makes in the
    sandbox (`ln -s` into /deps) is a WSL reparse point on a Windows host: Python
    doesn't call it a link, and git can't open it to index it. Seen live: staging one
    failed the whole commit. It would point nowhere outside the sandbox anyway."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                              & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def clear_leftovers(repo_root: Path, worktree: Path) -> list[str]:
    """Before a new Builder round: removes what the last round left on disk but never
    committed (symlinks, and files a crash kept from being committed), so the round
    starts from the committed state its opening describes. Seen live: round 3's
    links and stub package were still in /work, and round 4's `import EmbedSeg`
    loaded the stub instead of the installed package. `.deps/`, `.data/`, ignored
    files and files too big to commit stay. Returns what was removed."""
    check_worktree_link(repo_root, worktree)
    changed = _run_git(worktree, ["ls-files", "--others", "--exclude-standard", "-z",
                                  "--", ".", *POC_EXCLUDES]).stdout.split("\0")
    removed = []
    for rel in filter(None, changed):
        path = worktree / rel
        try:
            if is_link(path):
                try:
                    os.unlink(path)
                except OSError:
                    os.rmdir(path)  # a Windows directory link
            elif path.is_file() and path.stat().st_size <= MAX_COMMITTED_FILE_BYTES:
                path.unlink()
            else:
                continue
        except OSError:
            continue
        removed.append(rel)
    for directory in sorted({(worktree / rel).parent for rel in removed}, key=lambda p: len(p.parts), reverse=True):
        while directory != worktree and directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
            directory = directory.parent
    return sorted(removed)


def commit_poc_step(repo_root: Path, worktree: Path, message: str) -> tuple[str, list[str]]:
    """Commits the Builder's changes in a POC worktree, on its own branch only
    (PRD §13): the branch history is the build log. Installed packages and downloads
    stay out, as does any file over 5 MB (results, weights) and any symlink, which
    are reported instead.
    Hooks never run: a hook config the Builder wrote would run on the host, outside
    the sandbox. Returns (commit sha or "", files left out)."""
    check_worktree_link(repo_root, worktree)
    branch = current_branch(worktree)
    if not branch.startswith("poc/"):
        raise ValueError(f"refusing to commit in {worktree}: it is on {branch!r}, not a POC branch")
    changed = _run_git(worktree, ["ls-files", "--others", "--modified", "--exclude-standard", "-z",
                                  "--", ".", *POC_EXCLUDES]).stdout.split("\0")
    links = sorted({rel for rel in filter(None, changed) if is_link(worktree / rel)})
    _run_git(worktree, ["add", "-A", "--", ".", *POC_EXCLUDES, *(f":(exclude,literal){rel}" for rel in links)])
    staged = _run_git(worktree, ["diff", "--cached", "--name-only", "-z"]).stdout.split("\0")
    left_out = list(links)
    for rel in filter(None, staged):
        path = worktree / rel
        if path.is_file() and path.stat().st_size > MAX_COMMITTED_FILE_BYTES:
            _run_git(worktree, ["reset", "-q", "--", rel])
            left_out.append(rel)
    if _run_git(worktree, ["diff", "--cached", "--quiet"], check=False).returncode == 0:
        return "", left_out
    _run_git(worktree, ["-c", "user.name=Teletran Builder", "-c", "user.email=teletran@localhost",
                        "-c", "core.hooksPath=/dev/null", "commit", "-q", "--no-verify", "-m", message])
    return _run_git(worktree, ["rev-parse", "--short", "HEAD"]).stdout.strip(), left_out


def poc_diff(repo_root: Path, worktree: Path, base_branch: str, first: list[str], limit: int) -> str:
    """What the POC branch changed since it left the base branch, for the Evaluator
    (PRD §14.5): a stat, then each file's diff, the files in `first` (the ones the
    checks name) before the rest, cut at `limit` characters. No external diff or
    textconv drivers: git runs here on the host."""
    check_worktree_link(repo_root, worktree)
    since = f"{base_branch}...HEAD"
    plain = ["diff", "--no-ext-diff", "--no-textconv", "--no-color"]

    def git(*args: str) -> str:
        result = subprocess.run(["git", *args], cwd=worktree, capture_output=True, encoding="utf-8",
                                errors="replace", check=False)
        return result.stdout

    names = [n for n in git(*plain, "--name-only", since).splitlines() if n.strip()]
    if not names:
        return "The POC branch changes no files."
    ordered = [n for n in first if n in names] + [n for n in names if n not in first]
    parts = [git(*plain, "--stat=120", since).rstrip()]
    used = len(parts[0])
    for shown, name in enumerate(ordered):
        diff = git(*plain, since, "--", name)
        if used + len(diff) > limit:
            room = limit - used
            if room > 800:
                parts.append(diff[:room] + f"\n[... the diff of {name} is cut here]")
                shown += 1
            parts.append(f"[{len(ordered) - shown} more file(s) not shown: {', '.join(ordered[shown:shown + 20])}]")
            break
        parts.append(diff.rstrip())
        used += len(diff)
    return "\n\n".join(parts)


def _run_git(repo_root: Path, args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=check,
    )
