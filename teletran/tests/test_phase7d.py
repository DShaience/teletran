"""Phase 7d: stale scores and drift since the approved brief (PRD §8.1, §12.7)."""

import asyncio
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from teletran import brief
from teletran.config import DEFAULT_CONFIG_FILENAME
from teletran.ledger import save_entry
from teletran.mcp_server.server import build_server
from teletran.models import LedgerEntry, POCStatus, ScoreBreakdown, ScoreHistoryEntry
from teletran.repo_profile import build_repo_profile

CONFIG = "product_name: Widget\nbase_branch: main\n"

BRIEF_ARGS = {
    "what_it_does": "Counts widgets on assembly-line photos.",
    "current_approach": "Python and OpenCV thresholding.",
    "direction": "Moving to a learned detector.",
    "limitations": "Fails under glare.",
    "constraints": "CPU-only edge box.",
    "sources": ["README.md"],
    "domain_tags": ["widget detection"],
}

GROUNDING = {
    "product_fit": "Targets the glare limitation.",
    "impact_for_product": "Fewer missed widgets.",
    "references": ["https://example.com"],
}


def _call(server, name: str, arguments: dict) -> str:
    return asyncio.run(server.call_tool(name, arguments)).content[0].text


def _read(server, uri: str):
    return json.loads(list(asyncio.run(server.read_resource(uri)))[0].content)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def _entry(entry_id: str) -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title=f"Candidate {entry_id}",
        normalized_title=f"candidate {entry_id}",
        first_seen_at=now,
        last_seen_at=now,
        status=POCStatus.PENDING,
    )


def _score(server, entry_id: str, relevance: float = 4, all_dimensions: float = 3) -> str:
    return _call(
        server,
        "submit_score",
        {
            "candidate_id": entry_id,
            "relevance": relevance,
            "impact": all_dimensions,
            "feasibility": all_dimensions,
            "time_to_signal": all_dimensions,
            **GROUNDING,
        },
    )


def _approve(server, direction: str | None = None) -> str:
    _call(server, "submit_product_brief", {**BRIEF_ARGS, **({"direction": direction} if direction else {})})
    return _call(server, "approve_product_brief", {})


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / DEFAULT_CONFIG_FILENAME).write_text(CONFIG, encoding="utf-8")
    return tmp_path


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    (tmp_path / DEFAULT_CONFIG_FILENAME).write_text(CONFIG, encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "model.py").write_text("x = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "initial")
    return tmp_path


# --- stale scores -------------------------------------------------------------


def test_scores_are_fresh_against_the_brief_they_were_made_under(repo: Path) -> None:
    save_entry(repo, _entry("c1"))
    server = build_server(repo)
    _approve(server)
    _score(server, "c1")

    [row] = _read(server, "poc-mas://ranked-table")

    assert row["stale"] is False
    assert row["scored_against_brief"] == 1
    assert row["current_brief_version"] == 1


def test_a_revised_brief_flags_earlier_scores_stale_but_keeps_their_place(repo: Path) -> None:
    for entry_id in ("high", "low", "watched"):
        save_entry(repo, _entry(entry_id))
    server = build_server(repo)
    _approve(server)
    _score(server, "high", relevance=5, all_dimensions=5)
    _score(server, "low", relevance=3)
    _score(server, "watched", relevance=1)

    result = _approve(server, direction="Pivoting to defect detection.")
    _score(server, "low", relevance=3)  # re-scored against v2

    assert "3 existing score(s)" in result
    ranked = _read(server, "poc-mas://ranked-table")
    assert [(r["id"], r["stale"]) for r in ranked] == [("high", True), ("low", False)]
    watched = _read(server, "poc-mas://watch-list")
    assert [(r["id"], r["stale"]) for r in watched] == [("watched", True)]


def test_a_first_approval_reports_nothing_stale(repo: Path) -> None:
    assert "stale" not in _approve(build_server(repo))


def test_scores_from_before_any_brief_existed_are_stale(repo: Path) -> None:
    legacy = _entry("legacy")
    legacy.status = POCStatus.SCORED
    legacy.score_history.append(
        ScoreHistoryEntry(
            date=datetime.now(timezone.utc),
            weights_used={},
            score=ScoreBreakdown(
                relevance=4, impact=4, feasibility=4, time_to_signal=4, weighted_total=16, rationale="old"
            ),
        )
    )
    save_entry(repo, legacy)
    server = build_server(repo)

    result = _approve(server)

    [row] = _read(server, "poc-mas://ranked-table")
    assert row["stale"] is True
    assert row["scored_against_brief"] is None
    assert "1 existing score(s)" in result


def test_nothing_is_stale_without_an_approved_brief() -> None:
    entry = _entry("c1")
    entry.score_history.append(
        ScoreHistoryEntry(
            date=datetime.now(timezone.utc),
            weights_used={},
            score=ScoreBreakdown(relevance=4, impact=4, feasibility=4, time_to_signal=4, weighted_total=16),
        )
    )

    assert brief.is_stale(entry, None) is False


# --- drift since the approved brief -------------------------------------------


def test_drift_is_zero_right_after_approval(git_repo: Path) -> None:
    server = build_server(git_repo)
    _approve(server)

    drift = _read(server, "poc-mas://repo-profile")["drift_since_brief"]

    assert drift["approved_brief"] == 1
    assert drift["commits_since"] == 0  # the approval commit itself is bookkeeping
    assert drift["changed_paths"]["total"] == 0


def test_drift_counts_product_changes_but_not_bookkeeping(git_repo: Path) -> None:
    server = build_server(git_repo)
    _approve(server)
    (git_repo / "src" / "model.py").write_text("x = 2\n", encoding="utf-8")
    (git_repo / "src" / "train.py").write_text("y = 1\n", encoding="utf-8")
    _git(git_repo, "add", "src")
    _git(git_repo, "commit", "-q", "-m", "Rework model")
    (git_repo / "poc-results" / "collector.log").write_text("run\n", encoding="utf-8")
    _git(git_repo, "add", "-f", "poc-results")
    _git(git_repo, "commit", "-q", "-m", "Collector run: fetched=3")

    drift = _read(server, "poc-mas://repo-profile")["drift_since_brief"]

    assert drift["commits_since"] == 1
    assert sorted(drift["changed_paths"]["shown"]) == ["src/model.py", "src/train.py"]


def test_drift_explains_when_the_brief_has_no_commit(repo: Path) -> None:
    server = build_server(repo)  # not a git repo, so approval records no commit
    _approve(server)

    drift = _read(server, "poc-mas://repo-profile")["drift_since_brief"]

    assert drift["approved_brief"] == 1
    assert "can't be measured" in drift["note"]
    assert "commits_since" not in drift


def test_drift_refuses_a_recorded_commit_that_is_not_a_commit_id(git_repo: Path) -> None:
    profile = build_repo_profile(git_repo, brief_version=1, brief_commit="--output=hijack")

    assert "isn't a valid commit id" in profile["drift_since_brief"]["note"]


def test_drift_explains_a_commit_missing_from_history(git_repo: Path) -> None:
    profile = build_repo_profile(git_repo, brief_version=1, brief_commit="0" * 40)

    assert "isn't in this repo's history" in profile["drift_since_brief"]["note"]
