"""Read-side views (PRD §16): the state agents' prompts are built from, and what the CLI
prints. Plain functions returning plain data -- JSON-serialisable dicts and lists -- so
a caller decides how to render them.

Every view reloads from disk rather than caching: the filesystem is the single source
of truth, and a human may edit poc-mas.yaml or the ledger between calls.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from .brief import SECTION_TITLES, current_draft, is_stale, latest_approved, render_markdown
from .collector.registry import resolve
from .config import DEFAULT_CONFIG_FILENAME, load_config
from .ledger import list_entries, load_entry
from .models import LedgerEntry, POCStatus
from .repo_profile import build_repo_profile
from .rubric import SCORE_MAX, SCORE_MIN


def _config(repo_root: Path):
    return load_config(repo_root / DEFAULT_CONFIG_FILENAME)


def config(repo_root: Path) -> dict[str, Any]:
    return _config(repo_root).model_dump(mode="json")


def context_docs(repo_root: Path) -> dict[str, str]:
    """All of config.context_docs, read in full: the narrative half of product config,
    for judgment calls a tag can't carry (PRD §12.1)."""
    docs: dict[str, str] = {}
    for doc_path in _config(repo_root).context_docs:
        full_path = (repo_root / doc_path).resolve()
        try:
            docs[doc_path] = full_path.read_text(encoding="utf-8")
        except OSError as exc:
            docs[doc_path] = f"<< could not read {doc_path}: {exc} >>"
    return docs


DIMENSIONS = {
    "relevance": "How well this matches the product's domain and known gaps.",
    "impact": "Expected upside if the hypothesis holds.",
    "feasibility": "Inverse of complexity -- how tractable a minimal POC is.",
    "time_to_signal": "How fast a minimal POC could produce signs of oil.",
}


def rubric(repo_root: Path) -> dict[str, Any]:
    cfg = _config(repo_root)
    return {
        "weights": cfg.rubric_weights,
        "relevance_threshold": cfg.relevance_threshold,
        "grounding": (
            "Every score must be grounded in the approved Product Brief "
            "(poc-mas://product-brief): product_fit, impact_for_product and "
            "references are required."
        ),
        "relevance_gate": (
            "Relevance gates entry to the ranked table. A candidate scored below "
            "relevance_threshold goes to poc-mas://watch-list instead: a weighted "
            "sum alone would let high feasibility carry an irrelevant candidate "
            "up the table."
        ),
        "provenance": (
            "Each candidate carries how the Collector found it: source, the exact "
            "query, its rank, and the source's own numbers, kept raw. These are "
            "NOT comparable across sources -- a star count and a cosine similarity "
            "measure different things -- and they do not affect ranking. They are "
            "there so a human can see what was mechanically found separately from "
            "what you inferred."
        ),
        "references_are_checked": (
            "Every reference you cite is verified before the score is recorded. A "
            "URL returning 404, or a repo path that doesn't exist, rejects the "
            "score outright. Cite what you actually read."
        ),
        "scale": {
            "min": SCORE_MIN,
            "max": SCORE_MAX,
            "direction": (
                "Higher is better on EVERY dimension, including feasibility "
                "(5 = most tractable) and time_to_signal (5 = fastest)."
            ),
            "note": (
                "Scores outside this range are rejected. The ranked table sorts "
                "on the weighted total, so a session that invented its own scale "
                "would silently make its entries incomparable to every other "
                "entry in the ledger."
            ),
        },
        "dimensions": DIMENSIONS,
    }


def sources(repo_root: Path) -> dict[str, Any]:
    """Which venues the Collector searches, and which it can't."""
    _, statuses = resolve(_config(repo_root))
    return {
        "sources": [{"name": s.name, "state": s.state, "detail": s.detail} for s in statuses],
        "states": {
            "ready": "searched on every Collector run",
            "disabled": "switched off for this product in poc-mas.yaml",
            "unconfigured": "cannot run until a credential is set; detail says what it would add",
        },
        "note": (
            "Where Teletran looks decides what it can find. A product whose field "
            "publishes in journals will see little from GitHub and Hacker News, and "
            "vice versa. If a venue that matters is unconfigured or disabled, say so "
            "when reporting on the candidates rather than scoring what happens to be "
            "there as though it were the whole field."
        ),
    }


def entries_with_status(repo_root: Path, status: POCStatus) -> list[LedgerEntry]:
    return [e for e in list_entries(repo_root) if e.status == status]


def pending(repo_root: Path) -> list[dict[str, Any]]:
    return [e.model_dump(mode="json") for e in entries_with_status(repo_root, POCStatus.PENDING)]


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
    entries = sorted(entries_with_status(repo_root, status), key=latest_weighted_total, reverse=True)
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
        _config(repo_root).context_docs,
        brief_version=approved.brief_version if approved else None,
        brief_commit=approved.derived_from_commit if approved else None,
    )


def product_brief(repo_root: Path) -> dict[str, Any]:
    """The approved brief, any draft awaiting review, and what a brief must contain."""
    approved = latest_approved(repo_root)
    draft = current_draft(repo_root)
    return {
        "approved": approved.model_dump(mode="json") if approved else None,
        "draft": draft.model_dump(mode="json") if draft else None,
        "draft_for_review": render_markdown(draft) if draft else None,
        "interview_mode": _config(repo_root).brief.interview,
        "required": [*SECTION_TITLES, "sources", "domain_tags"],
        "process": (
            "Scoring is locked until a brief is approved. Read poc-mas://repo-profile "
            "and the docs it points at; interview the human per interview_mode "
            "(adaptive: only about what the repo leaves unclear); submit the draft "
            "with submit_product_brief; show the human draft_for_review; call "
            "approve_product_brief only once they explicitly approve."
        ),
    }


def ledger(repo_root: Path) -> list[dict[str, Any]]:
    return [e.model_dump(mode="json") for e in list_entries(repo_root)]


def poc(repo_root: Path, entry_id: str) -> Optional[dict[str, Any]]:
    entry = load_entry(repo_root, entry_id)
    return entry.model_dump(mode="json") if entry else None
