"""The same work arriving from several venues should be one candidate, not four.

Since seven sources went live, a paper commonly arrives as an arXiv preprint, an
OpenAlex record, a Semantic Scholar entry and a Europe PMC record. Titles diverge
between venues -- retitled preprints, subtitles, bracketed translations, LaTeX
against Unicode -- so identifiers do the collapsing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from teletran import identifiers, reindex
from teletran.cli import app
from teletran.collector.dedup import find_duplicate_with_reason, normalize_title
from teletran.collector.run import run_collection_cycle
from teletran.config import ProductConfig
from teletran.ledger import list_entries, load_entry, save_entry
from teletran.models import CURRENT_SCHEMA_VERSION, Candidate, LedgerEntry, POCStatus, Provenance

runner = CliRunner()


# --- normalising, which is the whole game ------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "10.1109/ICCV51070.2023.00371",
        "https://doi.org/10.1109/iccv51070.2023.00371",
        "doi:10.1109/ICCV51070.2023.00371",
        "  10.1109/ICCV51070.2023.00371.  ",
    ],
)
def test_every_way_of_writing_a_doi_reduces_to_one(raw: str) -> None:
    assert identifiers.normalise_doi(raw) == "10.1109/iccv51070.2023.00371"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2304.02643", "2304.02643"),
        ("arXiv:2304.02643v3", "2304.02643"),
        ("http://arxiv.org/abs/2304.02643v1", "2304.02643"),
        ("cs.CV/0501001", "cs.cv/0501001"),
    ],
)
def test_arxiv_versions_collapse_to_one_work(raw: str, expected: str) -> None:
    """v1 and v3 of a preprint are the same work; re-triaging every revision is noise."""
    assert identifiers.normalise_arxiv(raw) == expected


def test_nonsense_is_dropped_rather_than_stored() -> None:
    assert identifiers.clean({"doi": "not a doi", "pmid": "abc", "unknown": "x"}) == {}


def test_canonical_prefers_the_most_durable_identifier() -> None:
    assert identifiers.canonical_of({"arxiv": "2304.02643", "doi": "10.1109/iccv.2023.00371"}) == "doi:10.1109/iccv.2023.00371"
    assert identifiers.canonical_of({"arxiv": "2304.02643", "pmid": "123456"}) == "arxiv:2304.02643"
    assert identifiers.canonical_of({}) is None


def test_matching_is_exact_never_similar() -> None:
    assert identifiers.shared_identifier({"doi": "10.1109/iccv.2023.00371"}, {"doi": "10.1109/iccv.2023.00371"}) == "doi:10.1109/iccv.2023.00371"
    assert identifiers.shared_identifier({"doi": "10.1109/iccv.2023.00371"}, {"doi": "10.1038/s41467-024-44824-z"}) is None
    assert identifiers.shared_identifier({"doi": "10.1109/iccv.2023.00371"}, {"pmid": "10.1109/iccv.2023.00371"}) is None


# --- dedup -------------------------------------------------------------------


def _candidate(entry_id: str, title: str, *, ids: dict | None = None, summary: str = "",
               source: str = "https://example.test/x", venue: str = "openalex") -> Candidate:
    now = datetime.now(timezone.utc)
    return Candidate(
        id=entry_id,
        title=title,
        source=source,
        first_seen_at=now,
        last_seen_at=now,
        summary=summary,
        identifiers=ids or {},
        provenance=Provenance(source=venue, query="q", rank=1),
    )


def _entry(entry_id: str, title: str, *, ids: dict | None = None, summary: str = "",
           source: str = "http://arxiv.org/abs/2304.02643") -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title=title,
        normalized_title=normalize_title(title),
        source=source,
        summary=summary,
        identifiers=ids or {},
        first_seen_at=now,
        last_seen_at=now,
        status=POCStatus.PENDING,
    )


def test_a_shared_doi_beats_a_different_title() -> None:
    """The published record is retitled; the DOI is what says they're the same."""
    existing = [_entry("oa--W1", "Segment Anything", ids={"doi": "10.1109/iccv.2023.00371"})]
    arriving = _candidate("s2--abc", "Segment anything in medical images", ids={"doi": "10.1109/iccv.2023.00371"})

    match, reason = find_duplicate_with_reason(arriving, existing)

    assert match is existing[0]
    assert reason == "shared doi:10.1109/iccv.2023.00371"


def test_different_identifiers_are_different_candidates() -> None:
    existing = [_entry("oa--W1", "A paper", ids={"doi": "10.1109/iccv.2023.00371"})]
    arriving = _candidate("s2--abc", "Another paper entirely", ids={"doi": "10.1038/s41467-024-44824-z"})

    match, _ = find_duplicate_with_reason(arriving, existing)

    assert match is None


def test_title_matching_still_works_for_sources_with_no_identifiers() -> None:
    """GitHub and Hacker News have no DOIs and never will."""
    existing = [_entry("gh--lab--tool", "lab/tool: a thing", ids={})]
    arriving = _candidate("hn--999", "lab/tool: a thing", ids={})

    match, reason = find_duplicate_with_reason(arriving, existing)

    assert match is existing[0]
    assert reason == "same title"


# --- merging -----------------------------------------------------------------


class _Source:
    name = "stub"

    def __init__(self, candidates: list[Candidate]) -> None:
        self._candidates = candidates
        self.warnings: list[str] = []

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        return self._candidates


def _collect(tmp_path: Path, candidates: list[Candidate]):
    config = ProductConfig(product_name="Widget", domain_tags=["vision"])
    return run_collection_cycle(tmp_path, config, sources=[_Source(candidates)])


def test_a_second_venue_folds_into_the_first_entry(tmp_path: Path) -> None:
    first = _candidate("arxiv--2304.02643", "Segment Anything", ids={"arxiv": "2304.02643"},
                       venue="arxiv", source="http://arxiv.org/abs/2304.02643")
    _collect(tmp_path, [first])

    second = _candidate("s2--abc", "Segment Anything", ids={"arxiv": "2304.02643", "doi": "10.1109/iccv.2023.00371"},
                        venue="semantic_scholar", source="https://doi.org/10.1109/iccv.2023.00371")
    result = _collect(tmp_path, [second])

    assert result.duplicates == 1
    entries = list_entries(tmp_path)
    assert len(entries) == 1, "one work, one candidate"
    entry = entries[0]
    assert entry.id == "arxiv--2304.02643", "identity is frozen"
    assert entry.identifiers == {"arxiv": "2304.02643", "doi": "10.1109/iccv.2023.00371"}, "identifiers accumulate"
    assert entry.canonical == "doi:10.1109/iccv.2023.00371", "canonical upgrades to the durable one"
    assert [seen.source for seen in entry.also_seen] == ["semantic_scholar"]


def test_an_empty_summary_is_filled_by_a_later_venue(tmp_path: Path) -> None:
    """An arXiv or GitHub candidate often arrives with nothing to score against."""
    _collect(tmp_path, [_candidate("arxiv--1", "A paper", ids={"arxiv": "2304.02643"}, summary="")])

    _collect(tmp_path, [_candidate("oa--W1", "A paper", ids={"arxiv": "2304.02643"},
                                   summary="A full abstract.")])

    assert load_entry(tmp_path, "arxiv--1").summary == "A full abstract."


def test_a_present_summary_is_never_overwritten(tmp_path: Path) -> None:
    """Otherwise the same entry rewrites differently depending on which venue answered
    first that day."""
    _collect(tmp_path, [_candidate("arxiv--1", "A paper", ids={"arxiv": "2"}, summary="First.")])

    _collect(tmp_path, [_candidate("oa--W1", "A paper", ids={"arxiv": "2"},
                                   summary="A much longer abstract that is not taken.")])

    assert load_entry(tmp_path, "arxiv--1").summary == "First."


def test_the_source_url_upgrades_only_to_a_doi(tmp_path: Path) -> None:
    _collect(tmp_path, [_candidate("arxiv--1", "A paper", ids={"arxiv": "2"},
                                   source="http://arxiv.org/abs/2304.02643")])

    _collect(tmp_path, [_candidate("oa--W1", "A paper", ids={"arxiv": "2"},
                                   source="https://doi.org/10.1109/iccv.2023.00371")])
    assert load_entry(tmp_path, "arxiv--1").source == "https://doi.org/10.1109/iccv.2023.00371"

    _collect(tmp_path, [_candidate("s2--x", "A paper", ids={"arxiv": "2"},
                                   source="https://www.semanticscholar.org/paper/x")])
    assert load_entry(tmp_path, "arxiv--1").source == "https://doi.org/10.1109/iccv.2023.00371", "and only once"


def test_the_title_never_changes(tmp_path: Path) -> None:
    """normalized_title is the dedup key: a mutable title stops an entry matching its
    own duplicates."""
    _collect(tmp_path, [_candidate("arxiv--1", "Original title", ids={"arxiv": "2"})])

    _collect(tmp_path, [_candidate("oa--W1", "[Translated bracketed title]", ids={"arxiv": "2"})])

    assert load_entry(tmp_path, "arxiv--1").title == "Original title"


def test_the_same_venue_twice_is_not_recorded_twice(tmp_path: Path) -> None:
    candidate = _candidate("arxiv--1", "A paper", ids={"arxiv": "2"})
    _collect(tmp_path, [candidate])

    _collect(tmp_path, [_candidate("oa--W1", "A paper", ids={"arxiv": "2"})])
    _collect(tmp_path, [_candidate("oa--W1", "A paper", ids={"arxiv": "2"})])

    assert len(load_entry(tmp_path, "arxiv--1").also_seen) == 1


def test_a_merged_sighting_is_logged(tmp_path: Path) -> None:
    """A duplicate used to vanish into a counter; a wrong merge must be detectable."""
    _collect(tmp_path, [_candidate("arxiv--1", "A paper", ids={"arxiv": "2"})])
    _collect(tmp_path, [_candidate("oa--W1", "Quite a different title", ids={"arxiv": "2"})])

    log = (tmp_path / "poc-results" / "collector.log").read_text(encoding="utf-8")
    assert "merged into arxiv--1" in log
    assert "shared arxiv:2" in log


# --- reindex -----------------------------------------------------------------


def test_identifiers_are_derived_from_an_entry_id_offline() -> None:
    assert identifiers.derive_from_entry_id("arxiv--2304.02643") == {"arxiv": "2304.02643"}
    # A Europe PMC MED record's id IS the PMID (verified against the API, 2026-09-20).
    assert identifiers.derive_from_entry_id("epmc--MED-42531392") == {"pmid": "42531392"}
    assert identifiers.derive_from_entry_id("gh--lab--tool") == {}


def test_identifiers_are_derived_from_a_stored_url_offline() -> None:
    assert identifiers.derive_from_url("https://doi.org/10.1109/ICCV.2023.00371") == {"doi": "10.1109/iccv.2023.00371"}
    assert identifiers.derive_from_url("http://arxiv.org/abs/2304.02643v2") == {"arxiv": "2304.02643"}
    assert identifiers.derive_from_url("https://github.com/lab/tool") == {}


def test_reindex_fills_an_old_entry(tmp_path: Path) -> None:
    save_entry(tmp_path, _entry("arxiv--2304.02643", "An old candidate", ids={}))

    changes = reindex.apply(tmp_path)

    assert [change.entry_id for change in changes] == ["arxiv--2304.02643"]
    entry = load_entry(tmp_path, "arxiv--2304.02643")
    assert entry.identifiers == {"arxiv": "2304.02643"}
    assert entry.canonical == "arxiv:2304.02643"
    assert entry.schema_version == CURRENT_SCHEMA_VERSION


def test_reindex_is_idempotent(tmp_path: Path) -> None:
    save_entry(tmp_path, _entry("arxiv--2304.02643", "An old candidate", ids={}))
    reindex.apply(tmp_path)

    assert reindex.plan(tmp_path) == []
    assert reindex.apply(tmp_path) == []


def test_reindex_says_nothing_about_entries_it_cannot_help(tmp_path: Path) -> None:
    """A ledger of GitHub and Hacker News entries must not nag forever."""
    save_entry(tmp_path, _entry("gh--lab--tool", "A repo", source="https://github.com/lab/tool"))
    save_entry(tmp_path, _entry("hn--999", "A story", source="https://news.ycombinator.com/item?id=999"))

    assert reindex.plan(tmp_path) == []


def test_reindex_reports_existing_duplicates_without_merging_them(tmp_path: Path) -> None:
    """Collapsing two entries that already exist would delete one, and with it any
    score history or POC attached to it."""
    save_entry(tmp_path, _entry("arxiv--2304.02643", "A paper"))
    save_entry(tmp_path, _entry("oa--W1", "The same paper, retitled",
                                source="https://doi.org/10.1109/iccv.2023.00371"))
    save_entry(tmp_path, _entry("s2--abc", "Same again", source="https://doi.org/10.1109/iccv.2023.00371"))
    reindex.apply(tmp_path)

    collisions = reindex.existing_collisions(tmp_path)

    assert len(collisions) == 1
    assert {collisions[0][0], collisions[0][1]} == {"oa--W1", "s2--abc"}
    assert len(list_entries(tmp_path)) == 3, "nothing is deleted"


def test_reindex_dry_run_changes_nothing(tmp_path: Path) -> None:
    save_entry(tmp_path, _entry("arxiv--2304.02643", "An old candidate", ids={}))

    result = runner.invoke(app, ["reindex", "--path", str(tmp_path), "--dry-run"])

    assert result.exit_code == 0
    assert "would gain identifiers" in result.stdout
    assert load_entry(tmp_path, "arxiv--2304.02643").identifiers == {}


def test_reindex_command_writes_when_told_to(tmp_path: Path) -> None:
    save_entry(tmp_path, _entry("arxiv--2304.02643", "An old candidate", ids={}))

    result = runner.invoke(app, ["reindex", "--path", str(tmp_path)])

    assert "Updated 1 entry(s)" in result.stdout
    assert load_entry(tmp_path, "arxiv--2304.02643").identifiers == {"arxiv": "2304.02643"}


def test_reindex_command_on_a_ledger_with_nothing_to_do(tmp_path: Path) -> None:
    save_entry(tmp_path, _entry("gh--lab--tool", "A repo", source="https://github.com/lab/tool"))

    result = runner.invoke(app, ["reindex", "--path", str(tmp_path)])

    assert "Nothing to do" in result.stdout
