from datetime import datetime, timezone

from teletran.collector.dedup import find_duplicate, normalize_title
from teletran.models import Candidate, LedgerEntry, POCStatus


def _entry(entry_id: str, title: str) -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title=title,
        normalized_title=normalize_title(title),
        first_seen_at=now,
        last_seen_at=now,
        status=POCStatus.PENDING,
    )


def _candidate(candidate_id: str, title: str) -> Candidate:
    now = datetime.now(timezone.utc)
    return Candidate(
        id=candidate_id, title=title, source="https://example.com", first_seen_at=now, last_seen_at=now
    )


def test_normalize_title_strips_punctuation_and_case() -> None:
    assert normalize_title("Hello, World!") == "hello world"


def test_find_duplicate_matches_by_id() -> None:
    entries = [_entry("gh--a--b", "A/B: something")]
    candidate = _candidate("gh--a--b", "A completely different title now")

    assert find_duplicate(candidate, entries) is entries[0]


def test_find_duplicate_matches_by_normalized_title() -> None:
    entries = [_entry("old-id", "Hello, World!")]
    candidate = _candidate("new-id", "hello world")

    assert find_duplicate(candidate, entries) is entries[0]


def test_find_duplicate_returns_none_when_no_match() -> None:
    entries = [_entry("old-id", "Something else entirely")]
    candidate = _candidate("new-id", "Totally unrelated")

    assert find_duplicate(candidate, entries) is None
