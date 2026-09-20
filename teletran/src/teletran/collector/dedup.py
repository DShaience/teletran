"""Mechanical dedup against the ledger: identifiers first, then title.

This is deliberately not semantic -- PRD §6 makes semantic dedup an Analyst
(driving-agent) responsibility, precisely because this pass will have false
negatives on its own.

Identifiers exist here because seven venues now return the same paper several times
over, and titles diverge between them: retitled preprints, subtitles present in one
record and not another, bracketed translations, LaTeX against Unicode. A shared DOI
or PMID settles it where a string comparison can't. Matching is exact equality after
normalisation and never similarity -- a wrong merge is unrecoverable in a way a
missed one is not.
"""

from __future__ import annotations

import re

from ..identifiers import shared_identifier
from ..models import Candidate, LedgerEntry


def normalize_title(title: str) -> str:
    lowered = title.lower()
    stripped = re.sub(r"[^a-z0-9]+", " ", lowered)
    return " ".join(stripped.split())


def find_duplicate(candidate: Candidate, ledger_entries: list[LedgerEntry]) -> LedgerEntry | None:
    match, _ = find_duplicate_with_reason(candidate, ledger_entries)
    return match


def find_duplicate_with_reason(
    candidate: Candidate, ledger_entries: list[LedgerEntry]
) -> tuple[LedgerEntry | None, str]:
    """The matching entry and why it matched, for the collector log."""
    normalized = normalize_title(candidate.title)
    for entry in ledger_entries:
        if entry.id == candidate.id:
            return entry, "same id"
        shared = shared_identifier(candidate.identifiers, entry.identifiers)
        if shared:
            return entry, f"shared {shared}"
        if entry.normalized_title == normalized:
            return entry, "same title"
    return None, ""
