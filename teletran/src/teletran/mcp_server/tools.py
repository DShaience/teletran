"""Write tools: Teletran never reasons -- every tool here persists a decision the
driving agent already made after reading the resources in resources.py (PRD §16).

start_build_checkpoint and report_outcome are deliberately not implemented yet --
they belong to Phase 4 (branch/build/resume machinery) per ImplementationPlan.prd.
This phase closes the Scan -> Score -> Gate loop only: greenlight/reject here just
update ledger status, with branch creation deferred to Phase 4.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from mcp.server import MCPServer

from ..collector.run import run_collection_cycle
from ..config import DEFAULT_CONFIG_FILENAME, load_config
from ..ledger import load_entry, save_entry
from ..models import POCStatus, ScoreBreakdown, ScoreHistoryEntry


def register(server: MCPServer, repo_root: Path) -> None:
    @server.tool()
    def submit_score(
        candidate_id: str,
        relevance: float,
        impact: float,
        feasibility: float,
        time_to_signal: float,
        rationale: str,
    ) -> str:
        """Record the driving agent's rubric score for a pending candidate, computing
        the weighted total from the product's configured rubric weights."""
        entry = load_entry(repo_root, candidate_id)
        if entry is None:
            return f"error: no ledger entry with id {candidate_id!r}"

        weights = load_config(repo_root / DEFAULT_CONFIG_FILENAME).rubric_weights
        weighted_total = (
            relevance * weights.get("relevance", 1.0)
            + impact * weights.get("impact", 1.0)
            + feasibility * weights.get("feasibility", 1.0)
            + time_to_signal * weights.get("time_to_signal", 1.0)
        )
        score = ScoreBreakdown(
            relevance=relevance,
            impact=impact,
            feasibility=feasibility,
            time_to_signal=time_to_signal,
            weighted_total=weighted_total,
            rationale=rationale,
        )
        entry.score_history.append(
            ScoreHistoryEntry(date=datetime.now(timezone.utc), weights_used=dict(weights), score=score)
        )
        entry.status = POCStatus.SCORED
        save_entry(repo_root, entry)
        return f"scored {candidate_id}: weighted_total={weighted_total:.2f}"

    @server.tool()
    def greenlight(candidate_id: str, notes: str = "") -> str:
        """Approve a scored candidate. Branch creation is added in Phase 4 -- for now
        this only updates ledger status, which is enough to close the Gate loop."""
        entry = load_entry(repo_root, candidate_id)
        if entry is None:
            return f"error: no ledger entry with id {candidate_id!r}"

        entry.status = POCStatus.GREENLIT
        if notes:
            entry.decision_reason = notes
        save_entry(repo_root, entry)
        return f"greenlit {candidate_id}"

    @server.tool()
    def reject(candidate_id: str, reason: str) -> str:
        """Reject a candidate with a reason. The Analyst checks decision_reason via
        poc-mas://ledger before ever re-suggesting the same idea (PRD §12.4)."""
        entry = load_entry(repo_root, candidate_id)
        if entry is None:
            return f"error: no ledger entry with id {candidate_id!r}"

        entry.status = POCStatus.REJECTED
        entry.decision_reason = reason
        save_entry(repo_root, entry)
        return f"rejected {candidate_id}: {reason}"

    @server.tool()
    def run_collector() -> str:
        """Run one Collector cycle ad hoc -- the same model-free scan the scheduled
        job runs (PRD §16)."""
        config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
        result = run_collection_cycle(repo_root, config)
        return (
            f"fetched={result.fetched} new={result.new} "
            f"duplicates={result.duplicates} errors={len(result.errors)}"
        )
