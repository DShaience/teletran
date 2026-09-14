"""Phase 7b: the model-free repo profile (PRD §12.7)."""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from teletran import repo_profile
from teletran.config import DEFAULT_CONFIG_FILENAME, ProductConfig, save_config
from teletran.mcp_server.server import build_server
from teletran.repo_profile import build_repo_profile


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _write(root: Path, relative: str, content: str = "x\n") -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _commit(root: Path, message: str, *paths: str) -> None:
    _git(root, "add", *paths)
    _git(root, "commit", "-q", "-m", message)


def _init_git_repo(root: Path) -> None:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")


@pytest.fixture
def product_repo(tmp_path: Path) -> Path:
    _init_git_repo(tmp_path)
    _write(tmp_path, "README.md", "# Widget\n")
    _write(tmp_path, "pyproject.toml", "[project]\nname = 'widget'\n")
    _write(tmp_path, "requirements-dev.txt", "pytest\n")
    _write(tmp_path, "src/widget/model.py", "SECRET_MARKER_7B = 1\n")
    _write(tmp_path, "src/widget/train.py")
    _write(tmp_path, "docs/implemented_features.md")
    _write(tmp_path, "feature_implementation_plan.md")
    _write(tmp_path, "notes/explanation.md")
    _write(tmp_path, ".gitignore", "secret.txt\n")
    _commit(tmp_path, "Add widget pipeline", ".")
    _write(tmp_path, "secret.txt", "ignored\n")
    _write(tmp_path, "scratch.py", "untracked\n")
    return tmp_path


def test_lists_only_tracked_files(product_repo: Path) -> None:
    profile = build_repo_profile(product_repo)
    dumped = json.dumps(profile)

    assert "git ls-files" in profile["file_listing"]
    assert "scratch.py" not in dumped
    assert "secret.txt" not in dumped


def test_never_includes_file_contents(product_repo: Path) -> None:
    assert "SECRET_MARKER_7B" not in json.dumps(build_repo_profile(product_repo))


def test_reports_languages_manifests_and_docs(product_repo: Path) -> None:
    profile = build_repo_profile(product_repo)

    assert {"language": "Python", "files": 2} in profile["languages"]
    assert set(profile["manifests"]["shown"]) == {"pyproject.toml", "requirements-dev.txt"}
    docs = profile["docs"]["shown"]
    assert "README.md" in docs
    assert "docs/implemented_features.md" in docs
    assert "feature_implementation_plan.md" in docs
    # "plan" matches as a word prefix, not a substring of "explanation"
    assert "notes/explanation.md" not in docs


def test_directory_summary_groups_two_levels_deep(product_repo: Path) -> None:
    directories = {d["path"]: d["files"] for d in build_repo_profile(product_repo)["directories"]["shown"]}

    assert directories["src/widget"] == 2
    assert directories["docs"] == 1
    assert directories["."] == 5


def test_excludes_teletran_bookkeeping(product_repo: Path) -> None:
    _write(product_repo, "poc-mas.yaml", "product_name: Widget\n")
    _write(product_repo, "poc-results/ledger/gh--a--b.yaml", "id: x\n")
    _commit(product_repo, "Collector run: fetched=1 new=1", "poc-mas.yaml", "poc-results")
    _write(product_repo, "poc-results/briefs/v1.yaml", "brief_version: 1\n")
    _commit(product_repo, "Approve Product Brief v1", "poc-results")
    _write(product_repo, "poc-results/gh--a--b/report.md", "# Report\n")
    _commit(product_repo, "Report outcome for gh--a--b: completed-pass", "poc-results")

    profile = build_repo_profile(product_repo)
    dumped = json.dumps(profile)
    commits = profile["recent_activity"]["recent_commits"]

    assert "poc-results" not in dumped
    assert "poc-mas.yaml" not in dumped
    assert not any(
        marker in commit
        for commit in commits
        for marker in ("Collector run", "Approve Product Brief", "Report outcome for")
    )


def test_recent_activity_reports_commits_and_changed_paths(product_repo: Path) -> None:
    _write(product_repo, "src/widget/model.py", "SECRET_MARKER_7B = 2\n")
    _commit(product_repo, "Tune model", "src/widget/model.py")

    activity = build_repo_profile(product_repo)["recent_activity"]

    assert any("Tune model" in c for c in activity["recent_commits"])
    assert activity["most_changed_paths"][0] == {"path": "src/widget/model.py", "commits": 2}


def test_context_docs_report_whether_they_exist(product_repo: Path) -> None:
    profile = build_repo_profile(product_repo, ["README.md", "missing.md"])

    assert profile["context_docs"] == [
        {"path": "README.md", "exists": True},
        {"path": "missing.md", "exists": False},
    ]


def test_drift_reports_no_brief_yet(product_repo: Path) -> None:
    assert build_repo_profile(product_repo)["drift_since_brief"]["approved_brief"] is None


def test_caps_report_the_true_total(product_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repo_profile, "MAX_DOCS", 1)

    docs = build_repo_profile(product_repo)["docs"]

    assert docs["total"] == 3
    assert docs["shown"] == ["README.md"]  # shallowest path first


def test_falls_back_to_a_filesystem_walk_without_git(tmp_path: Path) -> None:
    _write(tmp_path, "README.md")
    _write(tmp_path, "app/main.py")
    _write(tmp_path, ".venv/lib/site.py")
    _write(tmp_path, "node_modules/pkg/index.js")

    profile = build_repo_profile(tmp_path)

    assert "filesystem walk" in profile["file_listing"]
    assert profile["total_files"] == 2
    assert "note" in profile["recent_activity"]


def test_falls_back_when_git_tracks_nothing_under_the_path(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    _write(tmp_path, "README.md")

    profile = build_repo_profile(tmp_path)

    assert "filesystem walk" in profile["file_listing"]
    assert profile["total_files"] == 1


def test_doc_detection_handles_camel_case_names_and_prd_files(tmp_path: Path) -> None:
    for name in ("ImplementationPlan.md", "MultiPOCAgent.prd", "APIDesign.rst", "ExplanationNotes.md"):
        _write(tmp_path, name)

    docs = build_repo_profile(tmp_path)["docs"]["shown"]

    assert "ImplementationPlan.md" in docs  # camelCase split into "implementation plan"
    assert "MultiPOCAgent.prd" in docs  # a .prd file is a doc by definition
    assert "APIDesign.rst" in docs
    assert "ExplanationNotes.md" not in docs


def test_repo_profile_resource(product_repo: Path) -> None:
    save_config(
        ProductConfig(product_name="Widget", context_docs=["README.md"]),
        product_repo / DEFAULT_CONFIG_FILENAME,
    )
    server = build_server(product_repo)

    contents = list(asyncio.run(server.read_resource("poc-mas://repo-profile")))
    profile = json.loads(contents[0].content)

    assert profile["total_files"] > 0
    assert profile["context_docs"] == [{"path": "README.md", "exists": True}]
