"""Phase 13a: the operations layer, called directly with no MCP in the way.

The rules themselves are covered by the older MCP-level tests, which now exercise ops
through thin adapters. These tests pin the contract the agents will rely on: typed
results on success, and an OpsError whose message is fit to show a model on refusal.
"""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from brief_helpers import approve_minimal_brief
from teletran import ops, views
from teletran.config import DEFAULT_CONFIG_FILENAME
from teletran.ledger import load_entry, save_entry
from teletran.models import LedgerEntry, POCStatus

GROUNDING = {
    "product_fit": "Targets the CPU-only constraint named in the brief.",
    "impact_for_product": "Halves inference time on the edge box.",
    "references": ["https://example.com/paper"],
}


def _repo(root: Path, threshold: float = 3) -> Path:
    (root / DEFAULT_CONFIG_FILENAME).write_text(
        f"product_name: Widget\nrelevance_threshold: {threshold}\n", encoding="utf-8"
    )
    return root


def _pending(root: Path, entry_id: str = "c1") -> LedgerEntry:
    now = datetime.now(timezone.utc)
    entry = LedgerEntry(
        id=entry_id,
        title=f"Candidate {entry_id}",
        normalized_title=f"candidate {entry_id}",
        first_seen_at=now,
        last_seen_at=now,
    )
    save_entry(root, entry)
    return entry


def _score(root: Path, entry_id: str = "c1", relevance: float = 4, **overrides):
    args = {"relevance": relevance, "impact": 4, "feasibility": 3, "time_to_signal": 3, **GROUNDING}
    args.update(overrides)
    return ops.submit_score(root, entry_id, **args)


def test_score_returns_a_typed_result(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    approve_minimal_brief(root)
    _pending(root)

    result = _score(root, scored_by="teletran-gemma26/reviewer")

    assert isinstance(result, ops.ScoreResult)
    assert result.on_watch_list is False
    assert result.brief_version == 1
    assert result.entry.status == POCStatus.SCORED
    stored = load_entry(root, "c1")
    assert stored.score_history[-1].scored_by == "teletran-gemma26/reviewer"


def test_low_relevance_lands_on_the_watch_list(tmp_path: Path) -> None:
    root = _repo(tmp_path, threshold=3)
    approve_minimal_brief(root)
    _pending(root)

    result = _score(root, relevance=2)

    assert result.on_watch_list is True
    assert load_entry(root, "c1").status == POCStatus.WATCHING


@pytest.mark.parametrize(
    ("setup", "call", "expected"),
    [
        ("no-brief", lambda root: _score(root), "no approved Product Brief"),
        ("brief", lambda root: _score(root, relevance=7), "between 1 and 5"),
        ("brief", lambda root: _score(root, product_fit="  "), "product_fit"),
        ("brief", lambda root: _score(root, entry_id="../escape"), "invalid candidate_id"),
        ("brief", lambda root: _score(root, entry_id="missing"), "no ledger entry"),
        ("brief", lambda root: ops.dismiss(root, "c1", ""), "reason is required"),
    ],
)
def test_refusals_raise_ops_error_with_a_usable_message(tmp_path: Path, setup, call, expected) -> None:
    root = _repo(tmp_path)
    if setup == "brief":
        approve_minimal_brief(root)
    _pending(root)

    with pytest.raises(ops.OpsError) as excinfo:
        call(root)

    message = str(excinfo.value)
    assert expected in message
    assert not message.startswith("error:"), "the 'error:' prefix belongs to the MCP adapter"


def test_a_refused_score_writes_nothing(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    approve_minimal_brief(root)
    _pending(root)

    with pytest.raises(ops.OpsError):
        _score(root, impact=0)

    stored = load_entry(root, "c1")
    assert stored.status == POCStatus.PENDING
    assert stored.score_history == []


def test_dismiss_then_rescore_round_trip(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    approve_minimal_brief(root)
    _pending(root)

    dismissed = ops.dismiss(root, "c1", "  no usable description  ")
    assert dismissed.decision_reason == "no usable description"

    with pytest.raises(ops.OpsError, match="only pending candidates"):
        ops.dismiss(root, "c1", "again")

    # A dismissed candidate is still scoreable: dismissal is a triage call, not a veto.
    assert _score(root).entry.status == POCStatus.SCORED


def test_reject_blocks_further_scoring(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    approve_minimal_brief(root)
    _pending(root)

    ops.reject(root, "c1", "not now")

    with pytest.raises(ops.OpsError, match="rejected"):
        _score(root)


def test_views_rank_scored_candidates_best_first(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    approve_minimal_brief(root)
    for entry_id, impact in (("low", 2), ("high", 5)):
        _pending(root, entry_id)
        _score(root, entry_id, impact=impact)

    table = views.ranked_table(root)

    assert [row["id"] for row in table] == ["high", "low"]
    assert all(row["stale"] is False for row in table)
    assert views.pending(root) == []
