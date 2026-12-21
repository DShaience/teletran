"""What a score must satisfy before Teletran records it (PRD §8.1, §9).

Scores decide what gets built, with no human in between, so every refusal here is a
rule the Reviewer's output is held to.
"""

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from helpers import GROUNDING, approve_minimal_brief, config, entry, score
from teletran import brief, ops, references
from teletran.ledger import load_entry, save_entry
from teletran.models import Evidence, POCStatus, RepoEvidence
from teletran.references import _probe_url as real_probe_url


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # A URL containing "gone" answers 404; anything else can't be checked offline.
    monkeypatch.setattr(references, "_probe_url", lambda url: "" if "gone" in url else references.UNVERIFIED)
    config(tmp_path)
    approve_minimal_brief(tmp_path)
    entry(tmp_path, "c1")
    return tmp_path


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"relevance": 0}, "between 1 and 5"),
        ({"impact": 5.5}, "between 1 and 5"),
        ({"time_to_signal": -1}, "between 1 and 5"),
        ({"product_fit": "  "}, "must be filled in"),
        ({"impact_for_product": ""}, "must be filled in"),
        ({"references": []}, "must be filled in"),
        ({"references": ["  "]}, "must be filled in"),
        ({"references": ["src/does_not_exist.py"]}, "no such file"),
        ({"references": ["../../etc/passwd"]}, "outside this repo"),
        ({"references": ["https://example.test/gone"]}, "does not exist"),
        ({"entry_id": "../escape"}, "invalid candidate_id"),
        ({"entry_id": "missing"}, "no ledger entry"),
    ],
)
def test_a_refused_score_changes_nothing(repo: Path, change: dict, message: str) -> None:
    entry_id = change.pop("entry_id", "c1")

    with pytest.raises(ops.OpsError, match=message):
        score(repo, entry_id, **change)

    stored = load_entry(repo, "c1")
    assert stored.status == POCStatus.PENDING and stored.score_history == []


@pytest.mark.parametrize("status", [POCStatus.GREENLIT, POCStatus.IN_PROGRESS, POCStatus.REJECTED, POCStatus.COMPLETED_PASS])
def test_scoring_stops_once_a_candidate_is_past_selection(repo: Path, status: POCStatus) -> None:
    """Re-scoring would rewrite a decision already acted on; a greenlit POC could even
    be dropped onto the watch list."""
    entry(repo, "c1", status)

    with pytest.raises(ops.OpsError, match=status.value):
        score(repo)


def test_only_an_approved_brief_unlocks_scoring(tmp_path: Path) -> None:
    config(tmp_path)
    entry(tmp_path, "c1")
    with pytest.raises(ops.OpsError, match="no approved Product Brief"):
        score(tmp_path)

    ops.submit_product_brief(tmp_path, what_it_does="x", current_approach="x", direction="x",
                             limitations="x", constraints="x", sources=["README.md"], domain_tags=["x"])
    with pytest.raises(ops.OpsError, match="no approved Product Brief"):
        score(tmp_path)  # a draft alone is not enough


@pytest.mark.parametrize(
    ("threshold", "relevance", "lands_on"),
    [(3, 2, POCStatus.WATCHING), (3, 3, POCStatus.SCORED), (4.5, 4, POCStatus.WATCHING)],
)
def test_relevance_is_a_gate_not_a_term(tmp_path: Path, threshold, relevance, lands_on) -> None:
    config(tmp_path, f"product_name: Widget\nrelevance_threshold: {threshold}\n")
    approve_minimal_brief(tmp_path)
    entry(tmp_path, "c1")

    score(tmp_path, relevance=relevance, impact=5, feasibility=5, time_to_signal=5)

    assert load_entry(tmp_path, "c1").status == lands_on


@pytest.mark.parametrize("start", [POCStatus.WATCHING, POCStatus.DISMISSED])
def test_a_watched_or_dismissed_candidate_can_be_scored_back_in(repo: Path, start: POCStatus) -> None:
    entry(repo, "c1", start)

    score(repo, relevance=4)

    assert load_entry(repo, "c1").status == POCStatus.SCORED


def test_a_recorded_score_carries_its_grounding_weights_and_brief(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(references, "_probe_url", lambda url: references.UNVERIFIED)
    config(tmp_path, "product_name: Widget\nrubric_weights: {relevance: 1, impact: 2, feasibility: 1, time_to_signal: 1}\n")
    approve_minimal_brief(tmp_path)
    entry(tmp_path, "c1")
    (tmp_path / "pipeline.py").write_text("# real\n", encoding="utf-8")

    result = score(tmp_path, relevance=3, impact=4, feasibility=2, time_to_signal=1,
                   references=["pipeline.py", "https://example.test/paper"], scored_by="gemma/reviewer")

    assert result.weighted_total == 14  # 3 + 4*2 + 2 + 1
    record = load_entry(tmp_path, "c1").score_history[-1]
    assert record.brief_version == 1
    assert record.scored_by == "gemma/reviewer"
    assert record.score.product_fit == GROUNDING["product_fit"]
    # A file that exists is verified; a URL that can't be checked offline is recorded,
    # not refused: being offline must not teach the Reviewer to cite nothing.
    assert record.reference_check == {"pipeline.py": references.OK, "https://example.test/paper": references.UNVERIFIED}


def test_a_score_uses_the_approved_brief_not_a_newer_draft(repo: Path) -> None:
    entry(repo, "c2")
    ops.submit_product_brief(repo, what_it_does="x", current_approach="x", direction="Pivot.",
                             limitations="x", constraints="x", sources=["README.md"], domain_tags=["x"])

    score(repo, "c1")
    ops.approve_product_brief(repo)
    score(repo, "c2")

    assert load_entry(repo, "c1").score_history[-1].brief_version == 1
    assert load_entry(repo, "c2").score_history[-1].brief_version == 2


@pytest.mark.parametrize(
    ("status_code", "verdict"),
    [(200, references.OK), (301, references.OK), (403, references.UNVERIFIED),
     (404, ""), (410, ""), (500, references.UNVERIFIED)],
)
def test_only_a_definite_absence_counts_against_a_citation(monkeypatch, status_code, verdict) -> None:
    response = type("R", (), {"status_code": status_code})()
    monkeypatch.setattr(httpx, "head", lambda *a, **k: response)
    monkeypatch.setattr(httpx, "get", lambda *a, **k: response)

    assert real_probe_url("https://example.test/x") == verdict


def test_a_network_failure_is_not_evidence_against_a_citation(monkeypatch) -> None:
    def unreachable(*args, **kwargs):
        raise httpx.ConnectError("no route to host")

    monkeypatch.setattr(httpx, "head", unreachable)

    assert real_probe_url("https://example.test/x") == references.UNVERIFIED


# ------------------------------------------------------------------ evidence caps (PRD §9.2)
# The first live run's top three were zero-star repos ranked on what they claimed.
# These caps are what Teletran believes without corroboration.

NOW = datetime.now(timezone.utc)
RECENT = NOW.isoformat()


def _evidence(stars=0, forks=0, cited_by=None, notebook_share=0.0, pushed_at=RECENT, archived=False):
    return Evidence(gathered_at=NOW, cited_by=cited_by, repo=RepoEvidence(
        url="https://github.com/a/b", stars=stars, forks=forks, notebook_share=notebook_share,
        pushed_at=pushed_at, archived=archived))


@pytest.mark.parametrize(
    ("kind", "level", "evidence", "expected", "accepted_level"),
    [
        ("method", "none", None, {"impact": 2}, "none"),
        ("method", "self_reported", None, {"impact": 3}, "self_reported"),
        ("method", "corroborated", _evidence(stars=3), {"impact": 3}, "self_reported"),
        ("method", "corroborated", _evidence(stars=150), {"impact": 5}, "corroborated"),
        ("method", "corroborated", _evidence(cited_by=40), {"impact": 5}, "corroborated"),
        ("integration", "corroborated", _evidence(stars=150), {"impact": 2}, "corroborated"),
        ("archive", "self_reported", None, {"impact": 2, "feasibility": 2}, "self_reported"),
        ("method", "corroborated", _evidence(stars=150, archived=True), {"feasibility": 2}, "corroborated"),
        ("method", "corroborated", _evidence(stars=150, notebook_share=0.8), {"feasibility": 3}, "corroborated"),
        ("method", "corroborated", _evidence(stars=150, pushed_at="2023-01-01T00:00:00Z"), {"feasibility": 3}, "corroborated"),
    ],
)
def test_evidence_caps_what_claims_alone_cannot_support(repo, kind, level, evidence, expected, accepted_level) -> None:
    if evidence is not None:
        stored = load_entry(repo, "c1")
        stored.evidence = evidence
        save_entry(repo, stored)

    result = score(repo, impact=5, feasibility=5, kind=kind, evidence_level=level)

    recorded = load_entry(repo, "c1").score_history[-1].score
    for name, value in expected.items():
        assert getattr(recorded, name) == value
    assert recorded.evidence_level == accepted_level
    assert bool(recorded.caps) == (expected != {"impact": 5}), "every change is recorded"
    assert result.weighted_total == recorded.weighted_total


def test_an_unknown_kind_or_evidence_level_is_refused(repo: Path) -> None:
    with pytest.raises(ops.OpsError, match="kind must be one of"):
        score(repo, kind="vibes", evidence_level="none")
    with pytest.raises(ops.OpsError, match="evidence_level must be one of"):
        score(repo, kind="method", evidence_level="trust me")
