"""A model-free, deterministic map of the host repo (PRD §12.7).

The Profiler's starting point for the Product Brief. It is a map, not a pack: it
points at where to look -- structure, manifests, docs, recent activity -- and never
includes file contents, which would burn the agent's context and risk copying
secrets into artifacts.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath

from .git_ops import is_git_repo

TREE_DEPTH = 2
MAX_DIRECTORIES = 40
MAX_MANIFESTS = 30
MAX_DOCS = 40
MAX_EXTENSIONS = 10
MAX_RECENT_COMMITS = 20
ACTIVITY_WINDOW_COMMITS = 100
MAX_CHANGED_PATHS = 15

# Only used when git can't list the files, in which case .gitignore can't be honoured.
FALLBACK_IGNORED_DIRS = {
    ".git", ".teletran", ".venv", "venv", "env", "node_modules", "__pycache__",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build",
}

# Teletran's own bookkeeping commits (PRD §13.1) would otherwise dominate recent
# history in any repo where the Collector runs regularly.
TELETRAN_COMMIT_PATTERNS = ("^Collector run:", "^Report outcome for ", "^Approve Product Brief v")
TELETRAN_PATHS = ("poc-mas.yaml", "poc-results", ".teletran")

MANIFEST_NAMES = {
    "pyproject.toml", "setup.py", "setup.cfg", "Pipfile", "environment.yml",
    "environment.yaml", "package.json", "Cargo.toml", "go.mod", "pom.xml",
    "build.gradle", "build.gradle.kts", "Gemfile", "composer.json",
    "CMakeLists.txt", "Makefile", "Dockerfile",
}

LANGUAGES = {
    ".py": "Python", ".ipynb": "Jupyter Notebook", ".js": "JavaScript",
    ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".go": "Go",
    ".rs": "Rust", ".java": "Java", ".kt": "Kotlin", ".c": "C",
    ".h": "C/C++ header", ".cc": "C++", ".cpp": "C++", ".hpp": "C++", ".cs": "C#",
    ".rb": "Ruby", ".php": "PHP", ".swift": "Swift", ".r": "R", ".jl": "Julia",
    ".scala": "Scala", ".m": "MATLAB/Objective-C", ".sh": "Shell",
    ".ps1": "PowerShell", ".sql": "SQL",
}

DOC_SUFFIXES = {".md", ".rst", ".txt", ".adoc", ""}
DOC_KEYWORDS = (
    "readme", "changelog", "contributing", "roadmap", "plan", "design",
    "architecture", "spec", "prd", "rfc", "adr", "todo", "overview",
)


def build_repo_profile(
    repo_root: Path,
    context_docs: list[str] | None = None,
    brief_version: int | None = None,
    brief_commit: str | None = None,
) -> dict:
    uses_git = is_git_repo(repo_root)
    files, listing = _list_files(repo_root, uses_git)
    files = [path for path in files if not _is_teletran_path(path)]

    return {
        "file_listing": listing,
        "total_files": len(files),
        "directories": _capped_counts(_directory_counts(files), MAX_DIRECTORIES, "path"),
        "languages": [
            {"language": name, "files": count}
            for name, count in _language_counts(files).most_common()
        ],
        "other_extensions": [
            {"extension": ext, "files": count}
            for ext, count in _other_extension_counts(files).most_common(MAX_EXTENSIONS)
        ],
        "manifests": _capped_paths([path for path in files if _is_manifest(path)], MAX_MANIFESTS),
        "docs": _capped_paths([path for path in files if _is_doc(path)], MAX_DOCS),
        "context_docs": [
            {"path": path, "exists": (repo_root / path).is_file()} for path in context_docs or []
        ],
        "recent_activity": (
            _recent_activity(repo_root)
            if uses_git
            else {"note": "git is unavailable, so there is no history to report"}
        ),
        "drift_since_brief": _drift_since_brief(repo_root, uses_git, brief_version, brief_commit),
    }


def _list_files(repo_root: Path, uses_git: bool) -> tuple[list[str], str]:
    if uses_git:
        tracked = [path for path in _git(repo_root, "ls-files", "-z").split("\0") if path]
        if tracked:
            return tracked, "git ls-files (tracked files only, so .gitignore is respected)"
        reason = "git tracks no files under this path"
    else:
        reason = "git is unavailable, so .gitignore is not applied"
    return _walk(repo_root), f"filesystem walk ({reason})"


def _walk(repo_root: Path) -> list[str]:
    files = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = sorted(d for d in dirnames if d not in FALLBACK_IGNORED_DIRS)
        relative = Path(dirpath).relative_to(repo_root)
        files.extend((relative / name).as_posix() for name in sorted(filenames))
    return files


def _is_teletran_path(path: str) -> bool:
    return path == "poc-mas.yaml" or path.startswith(("poc-results/", ".teletran/"))


def _directory_counts(files: list[str]) -> Counter:
    counts: Counter = Counter()
    for path in files:
        parents = PurePosixPath(path).parts[:-1]
        counts["/".join(parents[:TREE_DEPTH]) if parents else "."] += 1
    return counts


def _suffix(path: str) -> str:
    return PurePosixPath(path).suffix.lower()


def _language_counts(files: list[str]) -> Counter:
    return Counter(LANGUAGES[suffix] for suffix in map(_suffix, files) if suffix in LANGUAGES)


def _other_extension_counts(files: list[str]) -> Counter:
    return Counter(suffix for suffix in map(_suffix, files) if suffix and suffix not in LANGUAGES)


def _is_manifest(path: str) -> bool:
    name = PurePosixPath(path).name
    return (
        name in MANIFEST_NAMES
        or (name.startswith("requirements") and name.endswith(".txt"))
        or name.endswith(".csproj")
    )


def _is_doc(path: str) -> bool:
    pure = PurePosixPath(path)
    suffix = pure.suffix.lower()
    if suffix == ".prd":
        return True
    if suffix not in DOC_SUFFIXES:
        return False
    if len(pure.parts) > 1 and pure.parts[0].lower() in ("docs", "doc"):
        return True
    # Split camelCase before lowercasing ("ImplementationPlan" -> "implementation plan"),
    # then match word prefixes rather than substrings, so "explanation.md" doesn't
    # match "plan".
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", pure.stem)
    words = re.split(r"[^a-z0-9]+", spaced.lower())
    return any(word.startswith(keyword) for word in words for keyword in DOC_KEYWORDS)


def _capped_counts(counts: Counter, cap: int, key: str) -> dict:
    return {
        "total": len(counts),
        "shown": [{key: name, "files": count} for name, count in counts.most_common(cap)],
    }


def _capped_paths(paths: list[str], cap: int) -> dict:
    ordered = sorted(paths, key=lambda path: (path.count("/"), path))
    return {"total": len(ordered), "shown": ordered[:cap]}


def _recent_activity(repo_root: Path) -> dict:
    skip_teletran = ["--invert-grep", *(f"--grep={pattern}" for pattern in TELETRAN_COMMIT_PATTERNS)]
    commits = _git(
        repo_root, "log", f"-{MAX_RECENT_COMMITS}", "--date=short", "--format=%h %ad %s",
        *skip_teletran, "--", ".",
    )
    changed = _git(
        repo_root, "log", f"-{ACTIVITY_WINDOW_COMMITS}", "--name-only", "--format=",
        "--relative", *skip_teletran, "--", ".",
    )
    path_counts = Counter(
        line for line in changed.splitlines() if line and not _is_teletran_path(line)
    )
    return {
        "recent_commits": [line for line in commits.splitlines() if line],
        "most_changed_paths": [
            {"path": path, "commits": count}
            for path, count in path_counts.most_common(MAX_CHANGED_PATHS)
        ],
    }


def _drift_since_brief(
    repo_root: Path, uses_git: bool, brief_version: int | None, brief_commit: str | None
) -> dict:
    if brief_version is None:
        return {"approved_brief": None, "note": "No Product Brief has been approved yet."}

    drift = {"approved_brief": brief_version, "derived_from_commit": brief_commit}
    if not uses_git or not brief_commit:
        return {
            **drift,
            "note": "The approved brief wasn't derived from a git commit, so drift can't be measured.",
        }
    # The commit id is read from a file on disk, so check its shape before passing it
    # to git as an argument.
    if not re.fullmatch(r"[0-9a-f]{7,40}", brief_commit):
        return {
            **drift,
            "note": "The brief's recorded commit isn't a valid commit id, so drift can't be measured.",
        }
    if _git(repo_root, "cat-file", "-t", brief_commit).strip() != "commit":
        return {
            **drift,
            "note": (
                "The brief's commit isn't in this repo's history (rewritten or shallow), "
                "so drift can't be measured."
            ),
        }

    product_only = ["--", ".", *(f":(exclude){path}" for path in TELETRAN_PATHS)]
    commits = _git(repo_root, "rev-list", "--count", f"{brief_commit}..HEAD", *product_only).strip()
    changed = _git(
        repo_root, "diff", "--name-only", "--relative", f"{brief_commit}..HEAD", *product_only
    ).splitlines()
    return {
        **drift,
        "commits_since": int(commits or 0),
        "changed_paths": _capped_paths([path for path in changed if path], MAX_CHANGED_PATHS),
        "note": "Counts product changes only; Teletran's own bookkeeping commits and files are excluded.",
    }


def _git(repo_root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout if result.returncode == 0 else ""
