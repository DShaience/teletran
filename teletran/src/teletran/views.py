"""Read-side views (PRD §16): the state agents' prompts are built from, and what the CLI
prints. Plain functions returning plain data -- JSON-serialisable dicts and lists -- so
a caller decides how to render them.

Every view reloads from disk rather than caching: the filesystem is the single source
of truth, and a human may edit poc-mas.yaml or the ledger between calls.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .brief import is_stale, latest_approved
from .config import DEFAULT_CONFIG_FILENAME, load_config
from .ledger import list_entries
from .models import LedgerEntry, POCStatus
from .repo_profile import build_repo_profile


def provenance_view(entry: LedgerEntry) -> dict[str, Any]:
    """How this candidate was found, or an honest admission that we no longer know."""
    if entry.provenance is None:
        return {
            "status": "unknown",
            "note": (
                "collected before Teletran recorded provenance; the query that found "
                "it is gone and can't be reconstructed"
            ),
        }
    return {"status": "recorded", **entry.provenance.model_dump(mode="json")}


def latest_weighted_total(entry: LedgerEntry) -> float:
    if not entry.score_history:
        return 0.0
    return entry.score_history[-1].score.weighted_total


def _scored(repo_root: Path, status: POCStatus) -> list[dict[str, Any]]:
    approved = latest_approved(repo_root)
    current = approved.brief_version if approved else None
    entries = sorted((e for e in list_entries(repo_root) if e.status == status),
                     key=latest_weighted_total, reverse=True)
    return [
        {
            **e.model_dump(mode="json"),
            "provenance": provenance_view(e),
            "stale": is_stale(e, current),
            "scored_against_brief": e.score_history[-1].brief_version if e.score_history else None,
            "current_brief_version": current,
        }
        for e in entries
    ]


def ranked_table(repo_root: Path) -> list[dict[str, Any]]:
    """Scored candidates above the relevance gate, best first. A score made against an
    older brief keeps its place but is flagged stale, so it can be re-scored (PRD §8.1)."""
    return _scored(repo_root, POCStatus.SCORED)


def watch_list(repo_root: Path) -> list[dict[str, Any]]:
    """Scored candidates whose relevance fell below the gate (PRD §7, §9)."""
    return _scored(repo_root, POCStatus.WATCHING)


def repo_profile(repo_root: Path) -> dict[str, Any]:
    """A model-free map of the host repo (PRD §12.7): where to look, never file
    contents."""
    approved = latest_approved(repo_root)
    return build_repo_profile(
        repo_root,
        load_config(repo_root / DEFAULT_CONFIG_FILENAME).context_docs,
        brief_version=approved.brief_version if approved else None,
        brief_commit=approved.derived_from_commit if approved else None,
    )
