"""The Source protocol every Collector source implements (PRD §5, §17 Phase 1)."""

from __future__ import annotations

from typing import Protocol

from ..config import ProductConfig
from ..models import Candidate


class Source(Protocol):
    name: str

    warnings: list[str]
    """Optional. Messages about a run that degraded without failing -- a partial result
    page, a credential that wasn't configured. run_collection_cycle drains this after
    each fetch; a source that never degrades need not define it."""

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        """Return raw candidates. Must not raise for expected/transient failures the
        caller can't do anything about -- run_collection_cycle treats any exception as
        a per-source failure to log and continue past, not a reason to abort the cycle."""
        ...
