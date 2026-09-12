"""Mechanical (title/id) dedup against the ledger.

This is deliberately not semantic -- PRD §6 makes semantic dedup an Analyst
(driving-agent) responsibility, precisely because this pass will have false
negatives on its own.
"""

from __future__ import annotations

import re

from ..models import Candidate, LedgerEntry


def normalize_title(title: str) -> str:
    lowered = title.lower()
    stripped = re.sub(r"[^a-z0-9]+", " ", lowered)
    return " ".join(stripped.split())


def find_duplicate(candidate: Candidate, ledger_entries: list[LedgerEntry]) -> LedgerEntry | None:
    normalized = normalize_title(candidate.title)
    for entry in ledger_entries:
        if entry.id == candidate.id or entry.normalized_title == normalized:
            return entry
    return None
