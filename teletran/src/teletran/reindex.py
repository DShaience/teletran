"""Filling in identifiers for entries collected before Teletran recorded them.

Entries upgrade lazily -- a version-3 entry becomes version 4 whenever something
rewrites it -- so nothing here runs on read. This is the explicit way to fill the
gap, and it is explicit precisely because it rewrites many ledger files at once:
that belongs in one reviewable commit rather than smeared into a collection run.

Offline only. Every source encodes an identifier in the id it mints, and a stored
source URL is frequently the DOI itself, so most of an old ledger can be joined
without a single request. Looking DOIs up over the network is deferred: it costs a
request per entry to enrich candidates that in most cases will never be scored again.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .identifiers import canonical_of, derive_offline
from .ledger import list_entries, save_entry
from .models import LedgerEntry


@dataclass(frozen=True)
class ReindexChange:
    entry_id: str
    gained: dict[str, str]

    def line(self) -> str:
        gained = ", ".join(f"{kind}:{value}" for kind, value in sorted(self.gained.items()))
        return f"  {self.entry_id}: {gained}"


def plan(repo_root: Path) -> list[ReindexChange]:
    """What an offline reindex would add, without touching anything.

    Entries that can't gain anything -- GitHub repos and Hacker News stories, which
    will never have a DOI -- are absent rather than listed as unchanged, so a ledger
    full of them reports nothing to do instead of nagging forever.
    """
    changes = []
    for entry in list_entries(repo_root):
        gained = _missing_identifiers(entry)
        if gained:
            changes.append(ReindexChange(entry_id=entry.id, gained=gained))
    return changes


def apply(repo_root: Path) -> list[ReindexChange]:
    """Fill in what plan() found, and return what was actually written."""
    written = []
    for entry in list_entries(repo_root):
        gained = _missing_identifiers(entry)
        if not gained:
            continue
        entry.identifiers = {**entry.identifiers, **gained}
        entry.canonical = canonical_of(entry.identifiers) or entry.canonical
        save_entry(repo_root, entry)
        written.append(ReindexChange(entry_id=entry.id, gained=gained))
    return written


def existing_collisions(repo_root: Path) -> list[tuple[str, str, str]]:
    """Entries already in the ledger that share an identifier with another.

    Reported, never merged. Collapsing two entries that already exist means deleting
    one, and with it any score history, decision or POC branch attached to it --
    destructive in a way that suppressing a duplicate at collection time is not. The
    count tells a human the ledger has older duplicates; what to do about them is
    their call.
    """
    seen: dict[str, str] = {}
    collisions = []
    for entry in list_entries(repo_root):
        for kind, value in (entry.identifiers or {}).items():
            key = f"{kind}:{value}"
            if key in seen and seen[key] != entry.id:
                collisions.append((seen[key], entry.id, key))
            else:
                seen.setdefault(key, entry.id)
    return collisions


def _missing_identifiers(entry: LedgerEntry) -> dict[str, str]:
    derived = derive_offline(entry.id, entry.source or "")
    return {kind: value for kind, value in derived.items() if kind not in entry.identifiers}
