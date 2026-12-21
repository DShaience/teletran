"""Dismissing, rejecting, and what the ranked views show (PRD §7, §8)."""

from pathlib import Path

import pytest

from helpers import approve_minimal_brief, config, entry, score
from teletran import ops, views
from teletran.ledger import list_entries, load_entry
from teletran.models import POCStatus


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    config(tmp_path)
    approve_minimal_brief(tmp_path)
    return tmp_path


def test_a_dismissal_records_its_reason_and_leaves_the_queue(repo: Path) -> None:
    entry(repo, "c1")
    entry(repo, "c2")

    ops.dismiss(repo, "c1", "  interview checklist, not a tool  ")

    assert load_entry(repo, "c1").decision_reason == "interview checklist, not a tool"
    assert [e.id for e in list_entries(repo) if e.status == POCStatus.PENDING] == ["c2"]


@pytest.mark.parametrize(
    ("status", "candidate_id", "reason", "category", "message"),
    [
        (POCStatus.PENDING, "c1", "   ", None, "reason is required"),
        (POCStatus.SCORED, "c1", "changed my mind", None, "only pending"),
        (POCStatus.PENDING, "../escape", "x", None, "invalid candidate_id"),
        # Seen live, three runs running: papers dismissed for having no linked code.
        # There is no category for that; it lowers feasibility instead.
        (POCStatus.PENDING, "c1", "no code repository", "no_code", "score the candidate instead"),
        (POCStatus.PENDING, "c1", "no code repository", "none", "score the candidate instead"),
    ],
)
def test_a_refused_dismissal_changes_nothing(repo: Path, status, candidate_id, reason, category, message) -> None:
    entry(repo, "c1", status)

    with pytest.raises(ops.OpsError, match=message):
        ops.dismiss(repo, candidate_id, reason, category=category)

    assert load_entry(repo, "c1").status == status


def test_a_rejection_is_a_veto_on_later_scoring(repo: Path) -> None:
    entry(repo, "c1", POCStatus.SCORED)

    ops.reject(repo, "c1", "too complex right now")

    assert load_entry(repo, "c1").decision_reason == "too complex right now"
    with pytest.raises(ops.OpsError, match="rejected"):
        score(repo)


def test_ranked_table_and_watch_list_are_disjoint_and_ordered(repo: Path) -> None:
    for entry_id in ("low", "mid", "top"):
        entry(repo, entry_id)
    score(repo, "low", relevance=1)
    score(repo, "mid", relevance=4, impact=2)
    score(repo, "top", relevance=5, impact=5)

    assert [row["id"] for row in views.ranked_table(repo)] == ["top", "mid"]
    assert [row["id"] for row in views.watch_list(repo)] == ["low"]


def test_an_entry_without_provenance_says_unknown_rather_than_guessing(repo: Path) -> None:
    entry(repo, "old", POCStatus.SCORED, schema_version=2)

    [row] = views.ranked_table(repo)

    assert row["provenance"]["status"] == "unknown"
