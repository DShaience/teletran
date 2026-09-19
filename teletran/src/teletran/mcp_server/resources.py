"""Read-only resources: state the driving agent reads into its own context to reason
about (PRD §16). Every handler reloads from disk on each call rather than caching --
the filesystem is the single source of truth (PRD §13.1, §15), and a human may edit
poc-mas.yaml or the ledger between calls within the same server session.
"""

from __future__ import annotations

import json
from pathlib import Path

from mcp.server import MCPServer

from ..brief import SECTION_TITLES, current_draft, is_stale, latest_approved, render_markdown
from ..collector.registry import resolve
from ..config import DEFAULT_CONFIG_FILENAME, load_config
from ..ledger import list_entries, load_entry
from ..models import LedgerEntry, POCStatus
from ..repo_profile import build_repo_profile
from ..rubric import SCORE_MAX, SCORE_MIN


def register(server: MCPServer, repo_root: Path) -> None:
    def _config():
        return load_config(repo_root / DEFAULT_CONFIG_FILENAME)

    @server.resource("poc-mas://config")
    def get_config() -> str:
        return _config().model_dump_json(indent=2)

    @server.resource("poc-mas://context-docs")
    def get_context_docs() -> str:
        """All of config.context_docs, read in full -- the narrative half of product
        config the Analyst needs for judgment calls a tag can't carry (PRD §12.1)."""
        docs: dict[str, str] = {}
        for doc_path in _config().context_docs:
            full_path = (repo_root / doc_path).resolve()
            try:
                docs[doc_path] = full_path.read_text(encoding="utf-8")
            except OSError as exc:
                docs[doc_path] = f"<< could not read {doc_path}: {exc} >>"
        return json.dumps(docs, indent=2)

    @server.resource("poc-mas://rubric")
    def get_rubric() -> str:
        config = _config()
        return json.dumps(
            {
                "weights": config.rubric_weights,
                "relevance_threshold": config.relevance_threshold,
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
                "dimensions": {
                    "relevance": "How well this matches the product's domain and known gaps.",
                    "impact": "Expected upside if the hypothesis holds.",
                    "feasibility": "Inverse of complexity -- how tractable a minimal POC is.",
                    "time_to_signal": "How fast a minimal POC could produce signs of oil.",
                },
            },
            indent=2,
        )

    @server.resource("poc-mas://sources")
    def get_sources() -> str:
        """Which venues the Collector searches, and which it can't."""
        config = _config()
        _, statuses = resolve(config)
        return json.dumps(
            {
                "sources": [
                    {"name": s.name, "state": s.state, "detail": s.detail} for s in statuses
                ],
                "states": {
                    "ready": "searched on every Collector run",
                    "disabled": "switched off for this product in poc-mas.yaml",
                    "unconfigured": (
                        "cannot run until a credential is set; detail says what it would add"
                    ),
                },
                "note": (
                    "Where Teletran looks decides what it can find. A product whose field "
                    "publishes in journals will see little from GitHub and Hacker News, and "
                    "vice versa. If a venue that matters is unconfigured or disabled, say so "
                    "when reporting on the candidates rather than scoring what happens to be "
                    "there as though it were the whole field."
                ),
            },
            indent=2,
        )

    @server.resource("poc-mas://candidates/pending")
    def get_pending_candidates() -> str:
        entries = [e for e in list_entries(repo_root) if e.status == POCStatus.PENDING]
        return json.dumps([e.model_dump(mode="json") for e in entries], indent=2)

    @server.resource("poc-mas://ranked-table")
    def get_ranked_table() -> str:
        """Scored candidates above the relevance gate, best first. A score made against an
        older brief keeps its place but is flagged stale, so it can be re-scored (PRD §8.1)."""
        return _scored_view(POCStatus.SCORED)

    @server.resource("poc-mas://watch-list")
    def get_watch_list() -> str:
        """Scored candidates whose relevance fell below the gate (PRD §7, §9): adjacent
        work worth monitoring, not acting on, and kept out of the ranked table."""
        return _scored_view(POCStatus.WATCHING)

    def _provenance_view(entry: LedgerEntry) -> dict:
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

    def _scored_view(status: POCStatus) -> str:
        approved = latest_approved(repo_root)
        current = approved.brief_version if approved else None
        entries = sorted(
            (e for e in list_entries(repo_root) if e.status == status),
            key=_latest_weighted_total,
            reverse=True,
        )
        return json.dumps(
            [
                {
                    **e.model_dump(mode="json"),
                    "provenance": _provenance_view(e),
                    "stale": is_stale(e, current),
                    "scored_against_brief": e.score_history[-1].brief_version if e.score_history else None,
                    "current_brief_version": current,
                }
                for e in entries
            ],
            indent=2,
        )

    @server.resource("poc-mas://repo-profile")
    def get_repo_profile() -> str:
        """A model-free map of the host repo (PRD §12.7): where to look, never file
        contents. The starting point for drafting the Product Brief."""
        approved = latest_approved(repo_root)
        return json.dumps(
            build_repo_profile(
                repo_root,
                _config().context_docs,
                brief_version=approved.brief_version if approved else None,
                brief_commit=approved.derived_from_commit if approved else None,
            ),
            indent=2,
        )

    @server.resource("poc-mas://product-brief")
    def get_product_brief() -> str:
        """The approved Product Brief every score is grounded in, any draft awaiting the
        human's review, and what a brief has to contain (PRD §8.1, §12.6)."""
        approved = latest_approved(repo_root)
        draft = current_draft(repo_root)
        return json.dumps(
            {
                "approved": approved.model_dump(mode="json") if approved else None,
                "draft": draft.model_dump(mode="json") if draft else None,
                "draft_for_review": render_markdown(draft) if draft else None,
                "interview_mode": _config().brief.interview,
                "required": [*SECTION_TITLES, "sources", "domain_tags"],
                "process": (
                    "Scoring is locked until a brief is approved. Read poc-mas://repo-profile "
                    "and the docs it points at; interview the human per interview_mode "
                    "(adaptive: only about what the repo leaves unclear); submit the draft "
                    "with submit_product_brief; show the human draft_for_review; call "
                    "approve_product_brief only once they explicitly approve."
                ),
            },
            indent=2,
        )

    @server.resource("poc-mas://ledger")
    def get_ledger() -> str:
        entries = list_entries(repo_root)
        return json.dumps([e.model_dump(mode="json") for e in entries], indent=2)

    @server.resource("poc-mas://poc/{entry_id}")
    def get_poc(entry_id: str) -> str:
        entry = load_entry(repo_root, entry_id)
        if entry is None:
            return json.dumps({"error": f"no ledger entry with id {entry_id!r}"})
        return entry.model_dump_json(indent=2)


def _latest_weighted_total(entry: LedgerEntry) -> float:
    if not entry.score_history:
        return 0.0
    return entry.score_history[-1].score.weighted_total
