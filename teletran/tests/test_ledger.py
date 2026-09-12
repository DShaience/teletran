from datetime import datetime, timezone
from pathlib import Path

from teletran.ledger import list_entries, load_entry, save_entry
from teletran.models import LedgerEntry, POCStatus


def _make_entry(entry_id: str) -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title="Example candidate",
        normalized_title="example candidate",
        first_seen_at=now,
        last_seen_at=now,
        status=POCStatus.PENDING,
    )


def test_save_and_load_entry(tmp_path: Path) -> None:
    entry = _make_entry("POC-2026W37-01")
    save_entry(tmp_path, entry)

    loaded = load_entry(tmp_path, entry.id)

    assert loaded is not None
    assert loaded.title == entry.title
    assert loaded.status == POCStatus.PENDING


def test_entries_are_sharded_one_file_each(tmp_path: Path) -> None:
    save_entry(tmp_path, _make_entry("POC-1"))
    save_entry(tmp_path, _make_entry("POC-2"))

    ledger_files = sorted((tmp_path / "poc-results" / "ledger").glob("*.yaml"))

    assert [f.stem for f in ledger_files] == ["POC-1", "POC-2"]


def test_list_entries(tmp_path: Path) -> None:
    save_entry(tmp_path, _make_entry("POC-1"))
    save_entry(tmp_path, _make_entry("POC-2"))

    entries = list_entries(tmp_path)

    assert {entry.id for entry in entries} == {"POC-1", "POC-2"}


def test_load_missing_entry_returns_none(tmp_path: Path) -> None:
    assert load_entry(tmp_path, "missing") is None


def test_list_entries_empty_when_no_ledger_dir(tmp_path: Path) -> None:
    assert list_entries(tmp_path) == []
