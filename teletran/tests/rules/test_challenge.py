"""What the Investigator and the Critic must satisfy before Teletran records their
work (PRD §9.3). Both can change what gets built, so each rule is a refusal here."""

from pathlib import Path

import pytest

from helpers import GROUNDING, approve_minimal_brief, config, entry, score
from teletran import ops, references
from teletran.ledger import load_entry
from teletran.models import Objection, POCStatus, Provenance

FETCHED = ["https://celltracking.example/board"]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(references, "_probe_url", lambda url: references.UNVERIFIED)
    config(tmp_path)
    approve_minimal_brief(tmp_path)
    entry(tmp_path, "c1", source="https://github.com/lab/wrapper")
    return tmp_path


def investigate(repo, claims, fetched=FETCHED):
    return ops.record_investigation(repo, "c1", claims=claims, already_used=[], notes="", fetched=fetched)


def test_a_confirmed_claim_must_cite_a_page_that_was_fetched(repo: Path) -> None:
    with pytest.raises(ops.OpsError, match="didn't fetch"):
        investigate(repo, [{"claim": "tops the leaderboard", "status": "confirmed",
                            "source": "https://elsewhere.example/", "independent": True}])
    assert load_entry(repo, "c1").investigations == []

    investigate(repo, [{"claim": "used by a lab", "status": "unverifiable", "source": "", "independent": False}])
    assert len(load_entry(repo, "c1").investigations) == 1


def test_a_candidate_never_corroborates_itself(repo: Path) -> None:
    """Seen live: a repo's own README marked as an independent source."""
    own = "https://github.com/lab/wrapper/blob/HEAD/README.md"

    investigate(repo, [{"claim": "six model families", "status": "confirmed", "source": own, "independent": True}],
                fetched=[own])

    assert load_entry(repo, "c1").investigations[-1].claims[0].independent is False


def test_an_independent_confirmation_counts_as_corroboration(repo: Path) -> None:
    """Without one, a zero-star candidate's "corroborated" is downgraded (PRD §9.2)."""
    investigate(repo, [{"claim": "0.98 on the official board", "status": "confirmed",
                        "source": FETCHED[0], "independent": True}])

    score(repo, impact=5, kind="method", evidence_level="corroborated")

    recorded = load_entry(repo, "c1").score_history[-1].score
    assert recorded.evidence_level == "corroborated" and recorded.impact == 5


@pytest.mark.parametrize(
    ("setup", "url", "message"),
    [
        ("none", "https://github.com/lab/never-shown", "wasn't returned by any of your tools"),
        ("child", "https://github.com/lab/solver", "one level deep"),
        ("full", "https://github.com/lab/solver", "the limit"),
        ("known", "https://github.com/lab/solver", "already in the ledger"),
        # Seen live: a paper's own repo added as what it "builds on".
        ("own", "https://github.com/lab/wrapper", "own code or page"),
    ],
)
def test_drill_down_is_bounded(repo: Path, setup: str, url: str, message: str) -> None:
    parent = "c1"
    if setup == "child":
        entry(repo, "c2", provenance=Provenance(source="drill-down", origin="drill-down", note="from c1"))
        parent = "c2"
    if setup == "full":
        for n in range(3):
            entry(repo, f"k{n}", provenance=Provenance(source="drill-down", origin="drill-down", note="from c1"))
    if setup == "known":
        entry(repo, "c3", source="https://github.com/lab/solver")
    seen = ["https://github.com/lab/solver", "https://github.com/lab/wrapper"]

    with pytest.raises(ops.OpsError, match=message):
        ops.add_drill_down(repo, parent, name="ILP solver", url=url, title="lab/solver", why="the tracker underneath", seen=seen)


def test_a_drill_down_candidate_is_pending_and_says_where_it_came_from(repo: Path) -> None:
    child = ops.add_drill_down(repo, "c1", name="ILP solver", url="https://github.com/lab/solver.",
                               title="lab/solver", why="the tracker underneath", seen=["https://github.com/lab/solver."])

    assert child.id == "gh--lab--solver" and child.status == POCStatus.PENDING
    assert (child.provenance.origin, child.provenance.note) == ("drill-down", "from c1")


MATERIAL = {"c1": 'evidence: {"stars": 0, "notebook_share": 1.0}\nassessment: A robust, widely used tracker.'}


@pytest.mark.parametrize(
    ("objection", "message"),
    [
        ({"candidate_id": "c9"}, "wasn't among the candidates shown"),
        ({"type": "vibes"}, "type must be one of"),
        ({"cites": ["stars: 500"]}, "cites nothing that appears"),
        ({"cites": []}, "cites nothing that appears"),
    ],
)
def test_an_objection_must_cite_what_the_critic_was_shown(objection: dict, message: str) -> None:
    raw = {"candidate_id": "c1", "type": "evidence_mismatch", "claim": "calls a 0-star repo widely used",
           "cites": ['"stars": 0'], **objection}

    checked, why = ops.validate_objection(raw, MATERIAL)

    assert checked is None and message in why


def test_cites_match_verbatim_ignoring_case_and_quotes_and_unmatched_ones_are_dropped() -> None:
    raw = {"candidate_id": "c1", "type": "evidence_mismatch", "claim": "x",
           "cites": ["Stars: 0", "A robust, WIDELY used tracker", "used by 40 labs"]}

    checked, _ = ops.validate_objection(raw, MATERIAL)

    assert checked["cites"] == ["Stars: 0", "A robust, WIDELY used tracker"]


def test_only_an_open_objection_reopens_a_decision(repo: Path) -> None:
    score(repo)
    with pytest.raises(ops.OpsError, match="no open objection"):
        ops.reopen_for_objections(repo, "c1")

    ops.record_objection(repo, {"candidate_id": "c1", "type": "ungrounded", "claim": "x", "cites": ["y"]})
    ops.reopen_for_objections(repo, "c1")
    assert load_entry(repo, "c1").status == POCStatus.PENDING
