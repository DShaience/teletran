"""The Selector and the human controls around it (PRD §8). Selection is code, not a
model decision, and with no per-candidate gate these rules are what stands between a
generous Reviewer and a build queue."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from helpers import approve_minimal_brief, config, entry, score
from teletran import ops
from teletran.config import DEFAULT_CONFIG_FILENAME
from teletran.ledger import load_entry
from teletran.models import POCStatus

# Default weights sum to 4.5. r4 i4 f3 t3 = 16.0, an average of 3.56: just over 3.5.
OVER = {"relevance": 4, "impact": 4, "feasibility": 3, "time_to_signal": 3}
TOP = {"relevance": 5, "impact": 5, "feasibility": 4, "time_to_signal": 4}
UNDER = {"relevance": 4, "impact": 3, "feasibility": 3, "time_to_signal": 3}  # 14.5 -> 3.22


def setup(root: Path, autonomy: str = "", **scores) -> Path:
    config(root, "product_name: Widget\n" + autonomy)
    approve_minimal_brief(root)
    for entry_id, values in scores.items():
        entry(root, entry_id)
        score(root, entry_id, **values)
    return root


@pytest.mark.parametrize(("per_cycle", "chosen"), [(1, ["top"]), (2, ["top", "over"]), (0, [])])
def test_eligible_candidates_are_taken_in_ranked_order_within_the_cap(tmp_path, per_cycle, chosen) -> None:
    repo = setup(tmp_path, f"autonomy:\n  max_builds_per_cycle: {per_cycle}\n", over=OVER, top=TOP, under=UNDER)

    selection = ops.select_for_build(repo)

    assert [c.entry.id for c in selection.chosen] == chosen
    assert all(load_entry(repo, i).selected_by == "selector" for i in chosen)
    assert load_entry(repo, "under").status == POCStatus.SCORED


def test_the_threshold_is_an_average_so_reweighting_does_not_move_it(tmp_path) -> None:
    """3.5 is on the 1-5 scale: doubling every weight doubles the total, not the bar."""
    repo = setup(tmp_path, "rubric_weights: {relevance: 2, impact: 3, feasibility: 2, time_to_signal: 2}\n",
                 over=OVER, under=UNDER)

    selection = ops.select_for_build(repo)

    assert [c.entry.id for c in selection.chosen] == ["over"]
    assert dict(selection.passed_over)["under"].startswith("average 3.22 is below")


def test_a_stale_score_is_never_selected(tmp_path) -> None:
    repo = setup(tmp_path, top=TOP)
    approve_minimal_brief(repo, domain_tags=["widgets", "gadgets"])  # brief v2: the score predates it

    selection = ops.select_for_build(repo)

    assert selection.chosen == [] and selection.stopped == "nothing eligible"
    assert dict(selection.passed_over)["top"] == "its score predates the current brief"


@pytest.mark.parametrize("held", [POCStatus.AWAITING_APPROVAL, POCStatus.NEEDS_ATTENTION])
def test_every_live_poc_takes_a_slot(tmp_path, held) -> None:
    """A POC stuck awaiting approval, or failed and unread, still blocks new builds:
    otherwise failures pile up unattended."""
    repo = setup(tmp_path, "autonomy:\n  max_active_pocs: 2\n", top=TOP)
    entry(repo, "a", POCStatus.PLANNED)
    entry(repo, "b", held)

    selection = ops.select_for_build(repo)

    assert selection.chosen == [] and selection.stopped.startswith("no free slot: 2 active")


def test_pause_stops_selection_and_keeps_the_config_as_written(tmp_path) -> None:
    repo = setup(tmp_path, "# chosen with the lab\nrelevance_threshold: 3.0\n", top=TOP)
    path = repo / DEFAULT_CONFIG_FILENAME

    from teletran.config import set_autonomy_enabled

    set_autonomy_enabled(path, False)
    assert "# chosen with the lab" in path.read_text(encoding="utf-8")
    assert ops.select_for_build(repo).stopped.startswith("paused")

    set_autonomy_enabled(path, True)
    assert [c.entry.id for c in ops.select_for_build(repo).chosen] == ["top"]


def test_a_rejection_with_a_cooldown_returns_to_the_ranking_when_it_ends(tmp_path) -> None:
    repo = setup(tmp_path, top=TOP)
    now = datetime.now(timezone.utc)

    ops.reject(repo, "top", "not until the GPU arrives", cooldown_days=30, now=now)
    assert ops.select_for_build(repo, now=now + timedelta(days=29)).chosen == []

    later = ops.select_for_build(repo, now=now + timedelta(days=31))
    assert later.released == ["top"] and [c.entry.id for c in later.chosen] == ["top"]


def test_a_rejection_without_a_cooldown_is_for_good(tmp_path) -> None:
    repo = setup(tmp_path, top=TOP)
    ops.reject(repo, "top", "licence forbids it")

    assert ops.select_for_build(repo, now=datetime.now(timezone.utc) + timedelta(days=3650)).chosen == []


@pytest.mark.parametrize(
    ("status", "by", "message"),
    [
        (POCStatus.PENDING, "human", "hasn't been reviewed"),
        (POCStatus.DISMISSED, "human", "was dismissed"),
        (POCStatus.WATCHING, "selector", "only scored"),  # a person may overrule the gate; code may not
        (POCStatus.IN_PROGRESS, "human", "already in-progress"),
        (POCStatus.COMPLETED_FAIL, "human", "already ended"),
    ],
)
def test_a_refused_greenlight_changes_nothing(tmp_path, status, by, message) -> None:
    config(tmp_path)
    entry(tmp_path, "c1", status)

    with pytest.raises(ops.OpsError, match=message):
        ops.greenlight(tmp_path, "c1", by=by)
    assert load_entry(tmp_path, "c1").status == status


@pytest.mark.parametrize("status", [POCStatus.PLANNED, POCStatus.COMPLETED_PASS])
def test_a_live_or_finished_poc_is_not_rejected(tmp_path, status) -> None:
    config(tmp_path)
    entry(tmp_path, "c1", status)

    with pytest.raises(ops.OpsError, match="already"):
        ops.reject(tmp_path, "c1", "changed my mind")
