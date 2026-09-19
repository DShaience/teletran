"""Write tools: Teletran never reasons -- every tool here persists a decision the
driving agent already made after reading the resources in resources.py (PRD §16).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from mcp.server import MCPServer

from .. import brief, git_ops
from ..collector.run import run_collection_cycle
from ..config import DEFAULT_CONFIG_FILENAME, apply_brief_fields, load_config
from ..references import verify_references
from ..ledger import list_entries, load_entry, save_entry
from ..models import POCStatus, ScoreBreakdown, ScoreHistoryEntry, SelfCheck
from ..rubric import SCORE_MAX, SCORE_MIN, out_of_range, passes_relevance_gate, weighted_total
from ..state import record_checkpoint
from ..util import is_valid_entry_id, slugify

TERMINAL_OUTCOME_STATUSES = {
    POCStatus.COMPLETED_PASS,
    POCStatus.COMPLETED_FAIL,
    POCStatus.INCONCLUSIVE,
    POCStatus.KILLED_EARLY,
}

# Scoring happens before the human gate, never after it: re-scoring a greenlit,
# rejected or finished POC would silently rewrite a human decision.
SCOREABLE_STATUSES = {
    POCStatus.PENDING,
    POCStatus.DISMISSED,
    POCStatus.SCORED,
    POCStatus.WATCHING,
}


def register(server: MCPServer, repo_root: Path) -> None:
    def _load(candidate_id: str):
        """Returns (entry, error_message). Validates the id before it reaches any
        path-building code -- candidate_id is external input (PRD §18)."""
        if not is_valid_entry_id(candidate_id):
            return None, (
                f"error: invalid candidate_id {candidate_id!r} -- ids become filesystem "
                "paths, so only letters, digits, '.', '_' and '-' are accepted"
            )
        entry = load_entry(repo_root, candidate_id)
        if entry is None:
            return None, f"error: no ledger entry with id {candidate_id!r}"
        return entry, None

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
        try:
            draft = brief.save_draft(
                repo_root,
                what_it_does=what_it_does,
                current_approach=current_approach,
                direction=direction,
                limitations=limitations,
                constraints=constraints,
                interview_notes=interview_notes,
                sources=sources,
                proposed_config=brief.ProposedConfig(
                    domain_tags=domain_tags,
                    exclusions=exclusions or [],
                    known_gaps=known_gaps or [],
                    known_constraints=known_constraints or [],
                ),
            )
        except brief.BriefValidationError as exc:
            return "error: the brief is incomplete: " + "; ".join(exc.problems)
        return (
            f"drafted Product Brief v{draft.brief_version}. Show the human the draft "
            "(poc-mas://product-brief has it rendered for review), and call "
            "approve_product_brief only once they explicitly approve it."
        )

    @server.tool()
    def approve_product_brief(notes: str = "") -> str:
        """Record the human's approval of the draft Product Brief. Call this only on the
        human's explicit instruction after they've reviewed the draft -- the same rule
        as greenlight.

        Approval unlocks scoring, replaces domain_tags, exclusions, known_gaps and
        known_constraints in poc-mas.yaml (in place, keeping comments), and commits the
        brief together with that config change on the base branch (PRD §13.1).
        """
        draft = brief.current_draft(repo_root)
        if draft is None:
            return "error: there is no draft Product Brief to approve -- submit one first"
        try:
            import ruamel.yaml  # noqa: F401 -- checked before anything is written
        except ModuleNotFoundError:
            return (
                "error: approving needs the ruamel.yaml package, which this install is "
                "missing -- reinstall Teletran (pip install -e <teletran checkout>) and "
                "reconnect the MCP server"
            )

        config_path = repo_root / DEFAULT_CONFIG_FILENAME
        derived_from = git_ops.head_commit(repo_root)
        diff = apply_brief_fields(config_path, draft.proposed_config.model_dump())
        approved_brief = brief.approve(repo_root, notes=notes, derived_from_commit=derived_from)
        config = load_config(config_path)
        commit_status = git_ops.commit_base_branch(
            repo_root,
            f"Approve Product Brief v{approved_brief.brief_version}",
            [brief.BRIEFS_DIR.as_posix(), brief.RENDERED_BRIEF.as_posix(), DEFAULT_CONFIG_FILENAME],
            config.base_branch,
        )
        changes = "; ".join(
            f"{field}: {values['before']} -> {values['after']}"
            for field, values in diff.items()
            if values["before"] != values["after"]
        )
        stale = [
            entry.id
            for entry in list_entries(repo_root)
            if entry.status in (POCStatus.SCORED, POCStatus.WATCHING)
            and brief.is_stale(entry, approved_brief.brief_version)
        ]
        restale = (
            f" {len(stale)} existing score(s) predate this brief and are now flagged stale; "
            f"re-score them against v{approved_brief.brief_version}."
            if stale
            else ""
        )
        return (
            f"approved Product Brief v{approved_brief.brief_version}. poc-mas.yaml changes: "
            f"{changes or 'none'}. Scoring is unlocked.{restale} ({commit_status})"
        )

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
        entry, error = _load(candidate_id)
        if error:
            return error

        approved_brief = brief.latest_approved(repo_root)
        if approved_brief is None:
            return (
                "error: there is no approved Product Brief yet, and every score must be "
                "grounded in one (PRD §8.1). Draft it with submit_product_brief, starting "
                "from poc-mas://repo-profile, and have the human approve it with "
                "approve_product_brief."
            )

        if entry.status not in SCOREABLE_STATUSES:
            return (
                f"error: {candidate_id!r} is {entry.status.value}; scores can only be "
                "submitted before the human gate (pending, dismissed, scored, watching)"
            )

        cited = [reference.strip() for reference in references if reference.strip()]
        missing = [
            name
            for name, present in (
                ("product_fit", product_fit.strip()),
                ("impact_for_product", impact_for_product.strip()),
                ("references", cited),
            )
            if not present
        ]
        if missing:
            return (
                f"error: {', '.join(missing)} must be filled in -- a score has to say how "
                "it is grounded in this product's approved brief, not just give numbers"
            )

        scores = {
            "relevance": relevance,
            "impact": impact,
            "feasibility": feasibility,
            "time_to_signal": time_to_signal,
        }
        invalid = out_of_range(scores)
        if invalid:
            return (
                f"error: every score must be between {SCORE_MIN:g} and {SCORE_MAX:g} "
                f"(higher is better on every dimension); out of range: {invalid}"
            )

        config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
        weights = config.rubric_weights
        total = weighted_total(scores, weights)
        score = ScoreBreakdown(
            **scores,
            weighted_total=total,
            product_fit=product_fit.strip(),
            impact_for_product=impact_for_product.strip(),
            references=cited,
        )
        statuses, failures = verify_references(repo_root, cited)
        if failures:
            # A fabricated citation is the exact failure the accountability finding is
            # about, and it is checkable without a model -- so it stops the score rather
            # than annotating it.
            listed = "; ".join(failures)
            return (
                f"error: {len(failures)} reference(s) could not be found: {listed}. "
                "Cite what you actually read: a URL that resolves, or a path in this repo."
            )

        entry.score_history.append(
            ScoreHistoryEntry(
                date=datetime.now(timezone.utc),
                weights_used=dict(weights),
                brief_version=approved_brief.brief_version,
                scored_by=scored_by.strip() or None,
                reference_check=statuses,
                score=score,
            )
        )
        if passes_relevance_gate(relevance, config.relevance_threshold):
            entry.status = POCStatus.SCORED
            placement = "ranked table"
        else:
            entry.status = POCStatus.WATCHING
            placement = (
                f"watch list (relevance {relevance:g} is below the threshold of "
                f"{config.relevance_threshold:g})"
            )
        save_entry(repo_root, entry)
        return (
            f"scored {candidate_id} against brief v{approved_brief.brief_version}: "
            f"weighted_total={total:.2f} -> {placement}{_uncommitted_note()}"
        )

    @server.tool()
    def greenlight(candidate_id: str, notes: str = "") -> str:
        """Approve a scored candidate: isolates it in its own git worktree/branch (or
        a workspace-copy fallback if git is unavailable -- PRD §13.2), never touching
        whatever's checked out in the main working tree."""
        entry, error = _load(candidate_id)
        if error:
            return error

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
        return f"greenlit {candidate_id}: isolation={mode} path={path}{_uncommitted_note()}"

    def _uncommitted_note() -> str:
        """Appended to every triage reply. The reminder is worth more at the moment a
        decision is written than in a resource the agent may not read again."""
        pending = len(git_ops.uncommitted_teletran_paths(repo_root))
        if pending < 2:
            return ""
        return f" ({pending} ledger file(s) uncommitted -- call commit_ledger when done.)"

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
        pending = git_ops.uncommitted_teletran_paths(repo_root)
        if not pending:
            return "nothing to commit: no ledger changes since the last commit."

        config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
        summary = f"Triage: {len(pending)} ledger file(s) updated"
        if note.strip():
            summary += f" -- {note.strip()}"
        commit_status = git_ops.commit_base_branch(
            repo_root, summary, ["poc-results", DEFAULT_CONFIG_FILENAME], config.base_branch
        )
        return f"{len(pending)} file(s): {commit_status}"

    @server.tool()
    def abandon_poc(candidate_id: str, reason: str, discard_uncommitted: bool = False) -> str:
        """Stop work on a greenlit POC: removes its worktree, keeps its branch.

        Abandoning mid-flight is the expected outcome of a cheap experiment, not a
        failure -- but until now the only way back was a manual `git worktree remove`
        outside any tool Teletran exposes.
        """
        entry, error = _load(candidate_id)
        if error:
            return error

        live = (POCStatus.GREENLIT, POCStatus.IN_PROGRESS, POCStatus.NEEDS_ATTENTION)
        if entry.status not in live:
            return (
                f"error: {candidate_id} is {entry.status.value}, and only a POC that is "
                f"{', '.join(status.value for status in live)} can be abandoned."
            )
        if not reason.strip():
            return "error: a reason is required -- it is what a later reader has to go on."

        note = "no isolation recorded"
        if entry.isolation_path:
            try:
                note = git_ops.remove_poc_isolation(
                    repo_root,
                    entry.isolation_mode or "branch",
                    Path(entry.isolation_path),
                    discard_uncommitted=discard_uncommitted,
                )
            except ValueError as exc:
                # Refusing is the point: uncommitted work exists nowhere else.
                return f"error: {exc}"
            except Exception as exc:  # noqa: BLE001 -- surface as a tool error, don't crash.
                return f"error: could not remove isolation for {candidate_id!r}: {exc}"

        kept = entry.branch
        entry.status = POCStatus.KILLED_EARLY
        entry.decision_reason = reason
        entry.isolation_path = None
        entry.isolation_mode = None
        save_entry(repo_root, entry)

        branch_note = f" Branch {kept} is kept." if kept else ""
        return f"abandoned {candidate_id}: {note}.{branch_note}"

    @server.tool()
    def reject(candidate_id: str, reason: str) -> str:
        """Reject a candidate with a reason. The Analyst checks decision_reason via
        poc-mas://ledger before ever re-suggesting the same idea (PRD §12.4)."""
        entry, error = _load(candidate_id)
        if error:
            return error

        entry.status = POCStatus.REJECTED
        entry.decision_reason = reason
        save_entry(repo_root, entry)
        return f"rejected {candidate_id}: {reason}{_uncommitted_note()}"

    @server.tool()
    def dismiss(candidate_id: str, reason: str) -> str:
        """Record that you looked at a pending candidate and judged it not worth
        scoring -- e.g. no usable description, not a tool, clearly off-domain.

        Distinct from reject, which is a human decision on a scored candidate.
        Without it, "reviewed and waved off" and "never looked at" are
        indistinguishable in the ledger (PRD §7). A reason is required.
        """
        entry, error = _load(candidate_id)
        if error:
            return error
        if entry.status != POCStatus.PENDING:
            return (
                f"error: only pending candidates can be dismissed; "
                f"{candidate_id!r} is {entry.status.value}"
            )
        if not reason.strip():
            return "error: a reason is required when dismissing a candidate"

        entry.status = POCStatus.DISMISSED
        entry.decision_reason = reason.strip()
        save_entry(repo_root, entry)
        return f"dismissed {candidate_id}: {reason.strip()}{_uncommitted_note()}"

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
        entry, error = _load(candidate_id)
        if error:
            return error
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
        entry, error = _load(candidate_id)
        if error:
            return error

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

        config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
        commit_status = git_ops.commit_base_branch(
            repo_root,
            f"Report outcome for {candidate_id}: {outcome_status.value}",
            ["poc-results/ledger", f"poc-results/{candidate_id}"],
            config.base_branch,
        )
        return f"recorded outcome for {candidate_id}: {outcome_status.value} ({commit_status})"

    @server.tool()
    def run_collector() -> str:
        """Run one Collector cycle ad hoc -- the same model-free scan the scheduled
        job runs (PRD §16)."""
        config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
        result = run_collection_cycle(repo_root, config)
        return (
            f"fetched={result.fetched} new={result.new} "
            f"duplicates={result.duplicates} skipped={result.skipped} "
            f"excluded={result.excluded} errors={len(result.errors)}"
        )
