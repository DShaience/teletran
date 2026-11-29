"""MCP write tools: thin adapters over the operations layer (PRD §16).

Every rule lives in ops.py. These wrappers exist only so revision 1's MCP clients keep
working during the Phase 13 migration: each one calls ops, turns an OpsError into an
"error: ..." reply, and formats a success the way MCP clients have always seen it.
Deleted in Phase 13h. The docstrings stay because MCP shows them to the agent as tool
descriptions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from mcp.server import MCPServer

from .. import ops
from ..models import SelfCheck


def _reply(action: Callable[[], str]) -> str:
    try:
        return action()
    except ops.OpsError as exc:
        return f"error: {exc}"


def register(server: MCPServer, repo_root: Path) -> None:
    def _uncommitted_note() -> str:
        """Appended to every triage reply. The reminder is worth more at the moment a
        decision is written than in a resource the agent may not read again."""
        pending = ops.uncommitted_count(repo_root)
        if pending < 2:
            return ""
        return f" ({pending} ledger file(s) uncommitted -- call commit_ledger when done.)"

    @server.tool()
    def submit_product_brief(
        what_it_does: str,
        current_approach: str,
        direction: str,
        limitations: str,
        constraints: str,
        sources: list[str],
        domain_tags: list[str],
        exclusions: Optional[list[str]] = None,
        known_gaps: Optional[list[str]] = None,
        known_constraints: Optional[list[str]] = None,
        interview_notes: str = "",
    ) -> str:
        """Draft the Product Brief: your explicit understanding of THIS product, which
        every score is grounded in once a human approves it (PRD §8.1).

        Start from poc-mas://repo-profile, read what it points at (README, docs, plans,
        changelogs, issues), and -- per poc-mas://product-brief's interview_mode -- ask
        the human about what the repo can't tell you, recording their answers in
        interview_notes. sources lists what you built the brief from. domain_tags,
        exclusions, known_gaps and known_constraints are proposed config: on approval
        they replace those fields in poc-mas.yaml and drive what the Collector searches
        for, so make domain_tags specific to this product rather than its broad field.

        Submitting again before approval revises the same draft. A draft never unlocks
        scoring on its own.
        """

        def action() -> str:
            draft = ops.submit_product_brief(
                repo_root,
                what_it_does=what_it_does,
                current_approach=current_approach,
                direction=direction,
                limitations=limitations,
                constraints=constraints,
                sources=sources,
                domain_tags=domain_tags,
                exclusions=exclusions,
                known_gaps=known_gaps,
                known_constraints=known_constraints,
                interview_notes=interview_notes,
            )
            return (
                f"drafted Product Brief v{draft.brief_version}. Show the human the draft "
                "(poc-mas://product-brief has it rendered for review), and call "
                "approve_product_brief only once they explicitly approve it."
            )

        return _reply(action)

    @server.tool()
    def approve_product_brief(notes: str = "") -> str:
        """Record the human's approval of the draft Product Brief. Call this only on the
        human's explicit instruction after they've reviewed the draft -- the same rule
        as greenlight.

        Approval unlocks scoring, replaces domain_tags, exclusions, known_gaps and
        known_constraints in poc-mas.yaml (in place, keeping comments), and commits the
        brief together with that config change on the base branch (PRD §13.1).
        """

        def action() -> str:
            result = ops.approve_product_brief(repo_root, notes)
            version = result.brief.brief_version
            changes = "; ".join(
                f"{name}: {values['before']} -> {values['after']}"
                for name, values in result.changes.items()
            )
            restale = (
                f" {len(result.stale_ids)} existing score(s) predate this brief and are now "
                f"flagged stale; re-score them against v{version}."
                if result.stale_ids
                else ""
            )
            return (
                f"approved Product Brief v{version}. poc-mas.yaml changes: "
                f"{changes or 'none'}. Scoring is unlocked.{restale} ({result.commit_status})"
            )

        return _reply(action)

    @server.tool()
    def submit_score(
        candidate_id: str,
        relevance: float,
        impact: float,
        feasibility: float,
        time_to_signal: float,
        product_fit: str,
        impact_for_product: str,
        references: list[str],
        scored_by: str = "",
    ) -> str:
        """Record the driving agent's rubric score for a candidate that hasn't reached
        the human gate yet (pending, dismissed, scored, or watching).

        Scores must be grounded in the approved Product Brief (poc-mas://product-brief):
        product_fit names which goal, gap or constraint of THIS product the candidate
        addresses; impact_for_product says what concretely changes for this product if
        it works; references lists the evidence the score rests on. Scoring is refused
        until a brief has been approved.

        Score every dimension from 1 to 5, where HIGHER IS BETTER on all four --
        including feasibility (5 = most tractable) and time_to_signal (5 = fastest).
        Out-of-range scores are rejected: the ranked table sorts on the weighted
        total, so a session using its own scale would make its entries incomparable
        to the rest of the ledger. See poc-mas://rubric.

        Relevance is a gate, not just a term in the sum: below the configured
        relevance_threshold the candidate goes to the watch list
        (poc-mas://watch-list) instead of the ranked table.

        Every reference is checked before the score is recorded. A URL that returns 404
        or a repo path that doesn't exist REJECTS the score -- cite what you actually
        read. A reference that can't be checked (no network, a server refusing
        unauthenticated requests) is recorded as unverified rather than rejected.

        scored_by is optional and self-reported: name the model or session, so a later
        reader can see that eight scores came from one sitting.
        """

        def action() -> str:
            result = ops.submit_score(
                repo_root,
                candidate_id,
                relevance=relevance,
                impact=impact,
                feasibility=feasibility,
                time_to_signal=time_to_signal,
                product_fit=product_fit,
                impact_for_product=impact_for_product,
                references=references,
                scored_by=scored_by,
            )
            placement = (
                f"watch list (relevance {result.relevance:g} is below the threshold of "
                f"{result.relevance_threshold:g})"
                if result.on_watch_list
                else "ranked table"
            )
            return (
                f"scored {candidate_id} against brief v{result.brief_version}: "
                f"weighted_total={result.weighted_total:.2f} -> {placement}{_uncommitted_note()}"
            )

        return _reply(action)

    @server.tool()
    def greenlight(candidate_id: str, notes: str = "") -> str:
        """Approve a scored candidate: isolates it in its own git worktree/branch (or
        a workspace-copy fallback if git is unavailable -- PRD §13.2), never touching
        whatever's checked out in the main working tree."""

        def action() -> str:
            result = ops.greenlight(repo_root, candidate_id, notes)
            return (
                f"greenlit {candidate_id}: isolation={result.mode} path={result.path}"
                f"{_uncommitted_note()}"
            )

        return _reply(action)

    @server.tool()
    def commit_ledger(note: str = "") -> str:
        """Commit the triage decisions made this session.

        Scoring, dismissing, greenlighting and rejecting all write ledger files but are
        not commit points (PRD §13.1) -- one commit per action would make noisy history
        and would trip the base-branch guard whenever triage runs from a feature branch.
        Nothing is lost meanwhile, since the files are on disk and the next Collector run
        commits them, but without a scheduled Collector a session's decisions can sit
        uncommitted until someone switches branches and wonders what these changes are.
        Call this once at the end of a triage pass.
        """

        def action() -> str:
            result = ops.commit_ledger(repo_root, note)
            if not result.committed_anything:
                return "nothing to commit: no ledger changes since the last commit."
            return f"{result.files} file(s): {result.commit_status}"

        return _reply(action)

    @server.tool()
    def abandon_poc(candidate_id: str, reason: str, discard_uncommitted: bool = False) -> str:
        """Stop work on a greenlit POC: removes its worktree, keeps its branch.

        Abandoning mid-flight is the expected outcome of a cheap experiment, not a
        failure -- but until now the only way back was a manual `git worktree remove`
        outside any tool Teletran exposes.
        """

        def action() -> str:
            result = ops.abandon_poc(repo_root, candidate_id, reason, discard_uncommitted)
            branch_note = f" Branch {result.kept_branch} is kept." if result.kept_branch else ""
            return f"abandoned {candidate_id}: {result.isolation_note}.{branch_note}"

        return _reply(action)

    @server.tool()
    def reject(candidate_id: str, reason: str) -> str:
        """Reject a candidate with a reason. The Analyst checks decision_reason via
        poc-mas://ledger before ever re-suggesting the same idea (PRD §12.4)."""

        def action() -> str:
            ops.reject(repo_root, candidate_id, reason)
            return f"rejected {candidate_id}: {reason}{_uncommitted_note()}"

        return _reply(action)

    @server.tool()
    def dismiss(candidate_id: str, reason: str) -> str:
        """Record that you looked at a pending candidate and judged it not worth
        scoring -- e.g. no usable description, not a tool, clearly off-domain.

        Distinct from reject, which is a human decision on a scored candidate.
        Without it, "reviewed and waved off" and "never looked at" are
        indistinguishable in the ledger (PRD §7). A reason is required.
        """

        def action() -> str:
            entry = ops.dismiss(repo_root, candidate_id, reason)
            return f"dismissed {candidate_id}: {entry.decision_reason}{_uncommitted_note()}"

        return _reply(action)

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

        def action() -> str:
            result = ops.start_build_checkpoint(
                repo_root,
                candidate_id,
                step,
                SelfCheck(
                    on_track=on_track,
                    resource_trend=resource_trend,
                    data_handling_note=data_handling_note,
                    deviation=deviation,
                ),
            )
            flag_text = f" [{', '.join(result.flags)}]" if result.flags else ""
            return f"checkpoint recorded for {candidate_id} at step {step!r}{flag_text}"

        return _reply(action)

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

        def action() -> str:
            result = ops.report_outcome(
                repo_root,
                candidate_id,
                status=status,
                evidence=evidence,
                summary=summary,
                recommendation=recommendation,
            )
            return (
                f"recorded outcome for {candidate_id}: {result.entry.status.value} "
                f"({result.commit_status})"
            )

        return _reply(action)

    @server.tool()
    def run_collector() -> str:
        """Run one Collector cycle ad hoc -- the same model-free scan the scheduled
        job runs (PRD §16)."""
        result = ops.run_collector(repo_root)
        return (
            f"fetched={result.fetched} new={result.new} "
            f"duplicates={result.duplicates} skipped={result.skipped} "
            f"excluded={result.excluded} errors={len(result.errors)}"
        )
