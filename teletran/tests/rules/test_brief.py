"""The Product Brief's lifecycle: draft, approval, and what approval does to config and
to earlier scores (PRD §8.1, §12.6)."""

import sys
from pathlib import Path

import pytest

from helpers import config, entry, git, git_repo, score
from teletran import brief, ops, views
from teletran.config import DEFAULT_CONFIG_FILENAME, apply_brief_fields, load_config
from teletran.ledger import load_entry
from teletran.models import POCStatus, ScoreBreakdown, ScoreHistoryEntry

COMMENTED = """# Widget product config -- hand-written note
product_name: Widget   # the product we watch
domain_tags:
- computer vision
base_branch: main
"""

BRIEF = {
    "what_it_does": "Counts widgets on assembly-line photos.",
    "current_approach": "Python and OpenCV thresholding.",
    "direction": "Moving to a learned detector.",
    "limitations": "Fails under glare.",
    "constraints": "CPU-only edge box.",
    "sources": ["README.md"],
    "domain_tags": ["widget detection", "edge inference"],
    "exclusions": ["face recognition"],
}


def draft(root: Path, **changes):
    return ops.submit_product_brief(root, **{**BRIEF, **changes})


@pytest.mark.parametrize(
    ("change", "problem"),
    [({"what_it_does": "   "}, "what_it_does is required"), ({"sources": []}, "sources"), ({"domain_tags": ["  "]}, "domain_tags")],
)
def test_an_incomplete_brief_is_refused_without_writing(tmp_path: Path, change, problem) -> None:
    config(tmp_path)

    with pytest.raises(ops.OpsError, match=problem):
        draft(tmp_path, **change)

    assert brief.list_briefs(tmp_path) == []


def test_resubmitting_revises_the_draft_instead_of_adding_versions(tmp_path: Path) -> None:
    config(tmp_path)
    draft(tmp_path)
    draft(tmp_path, direction="On-device.")

    assert [(b.brief_version, b.direction) for b in brief.list_briefs(tmp_path)] == [(1, "On-device.")]


def test_approval_without_a_draft_is_refused(tmp_path: Path) -> None:
    config(tmp_path)

    with pytest.raises(ops.OpsError, match="no draft"):
        ops.approve_product_brief(tmp_path)


def test_approval_writes_config_in_place_and_commits_it_with_the_brief(tmp_path: Path) -> None:
    git_repo(tmp_path)
    config(tmp_path, COMMENTED)
    git(tmp_path, "add", DEFAULT_CONFIG_FILENAME)
    git(tmp_path, "commit", "-q", "-m", "config")
    head = git(tmp_path, "rev-parse", "HEAD").strip()
    draft(tmp_path)

    result = ops.approve_product_brief(tmp_path, notes="Looks right.")

    text = (tmp_path / DEFAULT_CONFIG_FILENAME).read_text(encoding="utf-8")
    assert "# Widget product config -- hand-written note" in text and "# the product we watch" in text
    assert load_config(tmp_path / DEFAULT_CONFIG_FILENAME).exclusions == ["face recognition"]
    assert result.changes["domain_tags"] == {"before": ["computer vision"], "after": ["widget detection", "edge inference"]}
    assert git(tmp_path, "log", "-1", "--format=%s").strip() == "Approve Product Brief v1"
    committed = set(git(tmp_path, "show", "--name-only", "--format=", "HEAD").split())
    assert {"poc-mas.yaml", "poc-results/product-brief.md", "poc-results/briefs/v1.yaml"} <= committed
    assert brief.latest_approved(tmp_path).derived_from_commit == head


def test_approval_refuses_cleanly_without_ruamel(tmp_path: Path, monkeypatch) -> None:
    """An editable install made before ruamel.yaml was a dependency won't have it."""
    config(tmp_path, COMMENTED)
    draft(tmp_path)
    monkeypatch.setitem(sys.modules, "ruamel.yaml", None)

    with pytest.raises(ops.OpsError, match="ruamel.yaml"):
        ops.approve_product_brief(tmp_path)

    assert brief.latest_approved(tmp_path) is None
    assert (tmp_path / DEFAULT_CONFIG_FILENAME).read_text(encoding="utf-8") == COMMENTED


def test_config_write_back_keeps_crlf_line_endings(tmp_path: Path) -> None:
    path = config(tmp_path, COMMENTED.replace("\n", "\r\n")) / DEFAULT_CONFIG_FILENAME

    apply_brief_fields(path, {"domain_tags": ["widget detection"]})

    raw = path.read_bytes()
    assert b"\n" not in raw.replace(b"\r\n", b"")


def test_a_revised_brief_marks_earlier_scores_stale_but_keeps_their_place(tmp_path: Path) -> None:
    config(tmp_path)
    draft(tmp_path)
    ops.approve_product_brief(tmp_path)
    for entry_id in ("high", "low", "watched"):
        entry(tmp_path, entry_id)
    score(tmp_path, "high", relevance=5, impact=5)
    score(tmp_path, "low", relevance=3)
    score(tmp_path, "watched", relevance=1)

    draft(tmp_path, direction="Pivoting to defect detection.")
    result = ops.approve_product_brief(tmp_path)
    score(tmp_path, "low", relevance=3)  # re-scored against v2

    assert sorted(result.stale_ids) == ["high", "low", "watched"]
    assert [(r["id"], r["stale"]) for r in views.ranked_table(tmp_path)] == [("high", True), ("low", False)]
    assert [(r["id"], r["stale"]) for r in views.watch_list(tmp_path)] == [("watched", True)]


def test_a_score_from_before_any_brief_is_stale_and_still_loads(tmp_path: Path) -> None:
    """Entries written before the brief existed have no brief_version or grounding."""
    config(tmp_path)
    old = entry(tmp_path, "legacy", POCStatus.SCORED, score_history=[ScoreHistoryEntry(
        date="2026-01-01T00:00:00Z", weights_used={},
        score=ScoreBreakdown(relevance=4, impact=4, feasibility=4, time_to_signal=4, weighted_total=16, rationale="old"),
    )])
    assert brief.is_stale(old, None) is False, "nothing is stale before any brief is approved"

    draft(tmp_path)
    result = ops.approve_product_brief(tmp_path)

    assert result.stale_ids == ["legacy"]
    assert load_entry(tmp_path, "legacy").score_history[0].score.rationale == "old"
