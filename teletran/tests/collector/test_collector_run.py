import pytest
from datetime import datetime, timezone
from pathlib import Path

from teletran.collector.run import run_collection_cycle
from teletran.config import ProductConfig
from teletran.ledger import list_entries
from teletran.models import Candidate


class _StubSource:
    name = "stub"

    def __init__(self, candidates: list[Candidate]) -> None:
        self._candidates = candidates

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        return self._candidates


class _FailingSource:
    name = "failing"

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        raise RuntimeError("boom")


def _candidate(candidate_id: str, title: str, summary: str = "") -> Candidate:
    now = datetime.now(timezone.utc)
    return Candidate(
        id=candidate_id, title=title, source="https://example.com", summary=summary,
        first_seen_at=now, last_seen_at=now,
    )


def test_new_candidates_become_pending_ledger_entries(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Widget")
    source = _StubSource([_candidate("c1", "First candidate")])

    result = run_collection_cycle(tmp_path, config, sources=[source])

    assert result.fetched == 1
    assert result.new == 1
    assert result.duplicates == 0
    entries = list_entries(tmp_path)
    assert len(entries) == 1
    assert entries[0].id == "c1"


def test_duplicate_candidate_updates_last_seen_instead_of_creating_new_entry(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Widget")
    source = _StubSource([_candidate("c1", "First candidate")])

    run_collection_cycle(tmp_path, config, sources=[source])
    result = run_collection_cycle(tmp_path, config, sources=[source])

    assert result.new == 0
    assert result.duplicates == 1
    entries = list_entries(tmp_path)
    assert len(entries) == 1


def test_failing_source_is_logged_and_does_not_crash_the_cycle(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Widget")

    result = run_collection_cycle(tmp_path, config, sources=[_FailingSource()])

    assert result.fetched == 0
    assert len(result.errors) == 1
    log_path = tmp_path / "poc-results" / "collector.log"
    assert log_path.exists()
    assert "boom" in log_path.read_text(encoding="utf-8")


def test_one_failing_source_does_not_block_other_sources(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Widget")
    good_source = _StubSource([_candidate("c1", "First candidate")])

    result = run_collection_cycle(tmp_path, config, sources=[_FailingSource(), good_source])

    assert result.new == 1
    assert len(result.errors) == 1


def test_the_sources_own_description_reaches_the_ledger(tmp_path: Path) -> None:
    """Regression (first trial): the summary was discarded, so a reviewer saw only a
    title next to the agent's score."""
    source = _StubSource([_candidate("c1", "Some repo", summary="A tool for chromosome imaging")])

    run_collection_cycle(tmp_path, ProductConfig(product_name="Widget"), sources=[source])

    assert list_entries(tmp_path)[0].summary == "A tool for chromosome imaging"


def test_a_candidate_whose_id_could_escape_the_ledger_is_skipped(tmp_path: Path) -> None:
    source = _StubSource([_candidate("../evil", "Bad"), _candidate("good-1", "Fine")])

    result = run_collection_cycle(tmp_path, ProductConfig(product_name="Widget"), sources=[source])

    assert (result.skipped, [e.id for e in list_entries(tmp_path)]) == (1, ["good-1"])


@pytest.mark.parametrize(
    ("exclusion", "summary", "excluded"),
    [
        ("face recognition", "Face Recognition API for kiosks", True),
        ("face recognition", "Interface recognition patterns for UX research", False),  # whole words only
        ("C++", "A C++ vision library", True),  # a term ending in a symbol still matches
    ],
)
def test_exclusions_filter_after_fetching_as_the_guarantee(tmp_path: Path, exclusion, summary, excluded) -> None:
    """Query-level negatives only save result slots; this filter is what guarantees an
    excluded term never reaches the ledger."""
    config = ProductConfig(product_name="Widget", exclusions=[exclusion])
    source = _StubSource([_candidate("c1", "candidate", summary=summary)])

    result = run_collection_cycle(tmp_path, config, sources=[source])

    assert result.excluded == (1 if excluded else 0)
    if excluded:
        log = (tmp_path / "poc-results" / "collector.log").read_text(encoding="utf-8")
        assert f"matched exclusion {exclusion!r}" in log
