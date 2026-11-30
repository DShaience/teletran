"""Sharded ledger storage: one file per entry under poc-results/ledger/ (PRD §12.5, §13.1)."""

from __future__ import annotations

from pathlib import Path

import yaml

from .models import CURRENT_SCHEMA_VERSION, LedgerEntry, ensure_schema_version_supported
from .util import validate_entry_id


def ledger_dir(repo_root: Path) -> Path:
    return repo_root / "poc-results" / "ledger"


def entry_path(repo_root: Path, entry_id: str) -> Path:
    return ledger_dir(repo_root) / f"{validate_entry_id(entry_id)}.yaml"


def load_entry(repo_root: Path, entry_id: str) -> LedgerEntry | None:
    path = entry_path(repo_root, entry_id)
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    ensure_schema_version_supported(data.get("schema_version", CURRENT_SCHEMA_VERSION), str(path))
    return LedgerEntry.model_validate(data)


def save_entry(repo_root: Path, entry: LedgerEntry) -> None:
    path = entry_path(repo_root, entry.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Whatever version it was read as, it is written with this install's fields and
    # statuses, so it must say so: an older install would otherwise load a `planned`
    # entry, drop what it doesn't know and write it back (PRD §12.2).
    entry.schema_version = CURRENT_SCHEMA_VERSION
    path.write_text(
        yaml.safe_dump(entry.model_dump(mode="json"), sort_keys=False),
        encoding="utf-8",
    )


def list_entries(repo_root: Path) -> list[LedgerEntry]:
    directory = ledger_dir(repo_root)
    if not directory.exists():
        return []
    entries = []
    for file in sorted(directory.glob("*.yaml")):
        data = yaml.safe_load(file.read_text(encoding="utf-8"))
        ensure_schema_version_supported(data.get("schema_version", CURRENT_SCHEMA_VERSION), str(file))
        entries.append(LedgerEntry.model_validate(data))
    return entries
