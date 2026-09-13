"""Write tools: Teletran never reasons -- every tool here persists a decision the
driving agent already made after reading the resources in resources.py (PRD §16).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from mcp.server import MCPServer

from .. import git_ops
from ..collector.run import run_collection_cycle
from ..config import DEFAULT_CONFIG_FILENAME, load_config
from ..ledger import load_entry, save_entry
from ..models import POCStatus, ScoreBreakdown, ScoreHistoryEntry, SelfCheck
from ..state import record_checkpoint
from ..util import slugify

TERMINAL_OUTCOME_STATUSES = {
    POCStatus.COMPLETED_PASS,
    POCStatus.COMPLETED_FAIL,
    POCStatus.INCONCLUSIVE,
    POCStatus.KILLED_EARLY,
}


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
        """Approve a scored candidate: isolates it in its own git worktree/branch (or
        a workspace-copy fallback if git is unavailable -- PRD §13.2), never touching
        whatever's checked out in the main working tree."""
        entry = load_entry(repo_root, candidate_id)
        if entry is None:
            return f"error: no ledger entry with id {candidate_id!r}"

        config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
        try:
            mode, branch_name, path = git_ops.isolate_poc(
                repo_root, candidate_id, slugify(entry.title), config.base_branch
            )
        except Exception as exc:  # noqa: BLE001 -- surface as a tool error, don't crash the server.
            return f"error: could not isolate {candidate_id!r}: {exc}"

        entry.status = POCStatus.GREENLIT
        entry.isolation_mode = mode
        entry.isolation_path = str(path)
        entry.branch = branch_name or None
        entry.greenlit_at = datetime.now(timezone.utc)
        if notes:
            entry.decision_reason = notes
        save_entry(repo_root, entry)
        return f"greenlit {candidate_id}: isolation={mode} path={path}"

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
    def start_build_checkpoint(
        candidate_id: str,
        step: str,
        on_track: bool,
        resource_trend: str = "",
        data_handling_note: str = "",
        deviation: Optional[str] = None,
    ) -> str:
        """Checkpoint Builder progress, with the introspection self-check that makes
        drift visible (PRD §14). This is checkpoint-gated and advisory, not enforced:
        Teletran can flag budget/deviation, not stop a runaway session mid-flight."""
        entry = load_entry(repo_root, candidate_id)
        if entry is None:
            return f"error: no ledger entry with id {candidate_id!r}"
        if entry.status not in (POCStatus.GREENLIT, POCStatus.IN_PROGRESS, POCStatus.NEEDS_ATTENTION):
            return f"error: {candidate_id!r} is {entry.status.value}, not greenlit yet"

        config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
        over_budget = False
        if entry.greenlit_at is not None:
            elapsed_minutes = (datetime.now(timezone.utc) - entry.greenlit_at).total_seconds() / 60
            over_budget = elapsed_minutes > config.builder_budget_minutes

        self_check = SelfCheck(
            on_track=on_track,
            resource_trend=resource_trend,
            data_handling_note=data_handling_note,
            deviation=deviation,
        )
        record_checkpoint(repo_root, candidate_id, step, self_check)

        entry.over_budget = entry.over_budget or over_budget
        if not on_track or deviation or over_budget:
            entry.status = POCStatus.NEEDS_ATTENTION
        else:
            entry.status = POCStatus.IN_PROGRESS
        save_entry(repo_root, entry)

        flags = []
        if over_budget:
            flags.append("over-budget")
        if not on_track or deviation:
            flags.append("needs-attention")
        flag_text = f" [{', '.join(flags)}]" if flags else ""
        return f"checkpoint recorded for {candidate_id} at step {step!r}{flag_text}"

    @server.tool()
    def report_outcome(
        candidate_id: str,
        status: str,
        evidence: str,
        summary: str,
        recommendation: str,
    ) -> str:
        """Record the final outcome: writes poc-results/<id>/report.md, updates the
        ledger, and commits both on the base branch (PRD §13.1)."""
        entry = load_entry(repo_root, candidate_id)
        if entry is None:
            return f"error: no ledger entry with id {candidate_id!r}"

        try:
            outcome_status = POCStatus(status)
        except ValueError:
            allowed = ", ".join(s.value for s in TERMINAL_OUTCOME_STATUSES)
            return f"error: status must be one of: {allowed}"
        if outcome_status not in TERMINAL_OUTCOME_STATUSES:
            allowed = ", ".join(s.value for s in TERMINAL_OUTCOME_STATUSES)
            return f"error: status must be one of: {allowed}"

        report_dir = repo_root / "poc-results" / candidate_id
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / "report.md"
        report_path.write_text(
            f"# {entry.title}\n\n"
            f"**Status:** {outcome_status.value}\n\n"
            f"## Summary\n\n{summary}\n\n"
            f"## Evidence\n\n{evidence}\n\n"
            f"## Recommendation\n\n{recommendation}\n",
            encoding="utf-8",
        )

        entry.status = outcome_status
        entry.outcome_summary = summary
        entry.recommendation = recommendation
        save_entry(repo_root, entry)

        git_ops.commit_base_branch(
            repo_root,
            f"Report outcome for {candidate_id}: {outcome_status.value}",
            ["poc-results/ledger", f"poc-results/{candidate_id}"],
        )
        return f"recorded outcome for {candidate_id}: {outcome_status.value}"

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
