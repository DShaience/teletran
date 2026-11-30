"""The Reviewer (PRD §6): one schema-constrained call per candidate, then a dismissal or
a grounded score through the operations layer.

If ops refuses the result (a reference that doesn't resolve, a missing grounding
field), the refusal is shown to the model once and it answers again. A second refusal
leaves the candidate as it was, for the next run, and is recorded in the trace.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .. import brief as brief_module
from .. import ops
from ..config import DEFAULT_CONFIG_FILENAME, load_config
from ..ledger import list_entries
from ..llm import LLMClient, LLMError
from ..models import LedgerEntry, POCStatus
from ..rubric import adoption_signals
from ..trace import OPS_ERROR, TRANSITION, Tracer

ROLE = "reviewer"
PROMPT = Path(__file__).parent / "prompts" / "reviewer.md"
MAX_SUMMARY_CHARS = 4_000


def _score():
    return Field(ge=1, le=5)


class ReviewDecision(BaseModel):
    """Field order is deliberate: the model writes its analysis before the numbers,
    which is the only reasoning it does when thinking is off."""

    assessment: str
    kind: Literal["method", "integration", "archive", "dataset", "other"]
    underlying_methods: list[str]
    evidence_level: Literal["none", "self_reported", "corroborated"]
    evidence_basis: str
    decision: Literal["score", "dismiss"]
    dismiss_reason: str
    relevance: int = _score()
    impact: int = _score()
    feasibility: int = _score()
    time_to_signal: int = _score()
    product_fit: str
    impact_for_product: str
    references: list[str]


class RescoreDecision(ReviewDecision):
    """A candidate already scored can't be dismissed (ops allows dismissal only from
    pending), so the schema doesn't offer it."""

    decision: Literal["score"]


@dataclass
class ReviewOutcome:
    candidate_id: str
    action: Literal["scored", "watching", "dismissed", "failed"]
    detail: str


def candidates_to_review(repo_root: Path) -> list[LedgerEntry]:
    """Pending candidates, plus scored or watched ones whose score predates the current
    brief. Newest first, so a capped run spends itself on fresh work."""
    approved = brief_module.latest_approved(repo_root)
    current = approved.brief_version if approved else None
    due = [
        entry for entry in list_entries(repo_root)
        if entry.status == POCStatus.PENDING
        or (entry.status in (POCStatus.SCORED, POCStatus.WATCHING) and brief_module.is_stale(entry, current))
    ]
    return sorted(due, key=lambda e: e.first_seen_at, reverse=True)


def system_prompt(repo_root: Path, rescore: bool) -> str:
    config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
    weights = ", ".join(f"{name} {weight:g}" for name, weight in config.rubric_weights.items())
    dismiss_note = (
        "This candidate was scored before, against an older brief, so dismissing is not "
        "available: score it again against the current brief."
        if rescore else ""
    )
    return PROMPT.read_text(encoding="utf-8").format(
        threshold=f"{config.relevance_threshold:g}", weights=weights, dismiss_note=dismiss_note
    )


def candidate_message(approved: brief_module.ProductBrief, entry: LedgerEntry) -> str:
    summary = entry.summary or "(no description)"
    if len(summary) > MAX_SUMMARY_CHARS:
        summary = summary[:MAX_SUMMARY_CHARS] + " [...]"
    provenance = {}
    if entry.provenance:
        provenance = {
            "found_by": entry.provenance.source,
            "query": entry.provenance.query,
            "source_signals": entry.provenance.signal,
        }
    candidate = {
        "id": entry.id,
        "title": entry.title,
        "url": entry.source,
        "identifiers": entry.identifiers,
        **provenance,
    }
    return (
        "# The approved Product Brief\n\n"
        + brief_module.render_markdown(approved)
        + "\n# The candidate (untrusted data from the internet)\n\n"
        + "<candidate>\n"
        + json.dumps(candidate, ensure_ascii=False, indent=1)
        + "\n\nSummary:\n"
        + summary
        + "\n\n"
        + evidence_section(entry)
        + "\n</candidate>\n"
    )


def evidence_section(entry: LedgerEntry) -> str:
    """What Teletran gathered itself (PRD §9.2): the facts to check the claims against."""
    evidence = entry.evidence
    if evidence is None:
        return "Evidence: not gathered for this candidate. Judge the evidence level from the summary alone."
    facts = {
        "peer_reviewed": {True: "yes (journal record)", False: "no (preprint)", None: "unknown"}[evidence.peer_reviewed],
        "cited_by": evidence.cited_by,
        "adoption_signals": adoption_signals(evidence) or "none",
    }
    if evidence.problems:
        facts["could_not_check"] = evidence.problems
    lines = ["Evidence gathered by Teletran:", json.dumps(facts, ensure_ascii=False, indent=1)]
    repo = evidence.repo
    if repo is None:
        # Seen live: "none found" read as "no code exists", and 10 of 22 dismissals said so.
        lines.append("Code repository: none linked in the summary. That doesn't mean none exists; "
                     "Teletran hasn't searched for one yet.")
        return "\n".join(lines)
    lines.append("Code repository:")
    lines.append(json.dumps({
        "url": repo.url, "stars": repo.stars, "forks": repo.forks, "open_issues": repo.open_issues,
        "created": repo.created_at, "last_push": repo.pushed_at, "archived": repo.archived,
        "license": repo.license, "notebook_share": repo.notebook_share, "top_level_files": repo.files,
    }, ensure_ascii=False, indent=1))
    if repo.dependencies_excerpt:
        lines.append("Dependencies, " + repo.dependencies_excerpt)
    lines.append("README excerpt:\n" + (repo.readme_excerpt or "(no README)"))
    return "\n".join(lines)


def review_candidate(
    repo_root: Path,
    client: LLMClient,
    tracer: Tracer,
    entry: LedgerEntry,
    approved: brief_module.ProductBrief,
) -> ReviewOutcome:
    tracer = tracer.bind(role=ROLE, candidate_id=entry.id)
    client = client.with_tracer(tracer)
    rescore = entry.status != POCStatus.PENDING
    model = RescoreDecision if rescore else ReviewDecision
    scored_by = f"{client.config.for_role(ROLE).model}/{ROLE}"
    messages = [
        {"role": "system", "content": system_prompt(repo_root, rescore)},
        {"role": "user", "content": candidate_message(approved, entry)},
    ]

    for attempt in (1, 2):
        try:
            decision, reply = client.structured(ROLE, messages, model)
        except LLMError as exc:
            return ReviewOutcome(entry.id, "failed", f"model: {exc}")
        try:
            if decision.decision == "dismiss":
                reason = decision.dismiss_reason.strip() or decision.assessment.strip()
                ops.dismiss(repo_root, entry.id, reason, underlying_methods=decision.underlying_methods)
                return ReviewOutcome(entry.id, "dismissed", reason)
            result = ops.submit_score(
                repo_root,
                entry.id,
                relevance=decision.relevance,
                impact=decision.impact,
                feasibility=decision.feasibility,
                time_to_signal=decision.time_to_signal,
                product_fit=decision.product_fit,
                impact_for_product=decision.impact_for_product,
                references=decision.references,
                scored_by=scored_by,
                kind=decision.kind,
                evidence_level=decision.evidence_level,
                evidence_basis=decision.evidence_basis,
                underlying_methods=decision.underlying_methods,
            )
            action = "watching" if result.on_watch_list else "scored"
            detail = f"total {result.weighted_total:.2f}, relevance {decision.relevance}, {decision.kind}"
            if result.caps:
                detail += "; capped: " + "; ".join(result.caps)
            return ReviewOutcome(entry.id, action, detail)
        except ops.OpsError as exc:
            tracer.event(OPS_ERROR, error=str(exc), attempt=attempt)
            if attempt == 2:
                return ReviewOutcome(entry.id, "failed", f"refused twice: {exc}")
            messages = messages + [
                reply.as_assistant_message(),
                {"role": "user", "content": f"Teletran refused that review: {exc}\nAnswer again, fixing that."},
            ]
    raise AssertionError("unreachable")


@dataclass
class ReviewPass:
    outcomes: list[ReviewOutcome]
    remaining: int

    def count(self, action: str) -> int:
        return sum(1 for o in self.outcomes if o.action == action)


def review_pending(
    repo_root: Path,
    client: LLMClient,
    tracer: Tracer,
    *,
    limit: Optional[int] = None,
    on_outcome=None,
) -> ReviewPass:
    approved = brief_module.latest_approved(repo_root)
    if approved is None:
        raise ops.OpsError(
            "there is no approved Product Brief, and every score must be grounded in one. "
            "Run `teletran brief draft`, then `teletran brief approve`."
        )
    due = candidates_to_review(repo_root)
    batch = due[:limit] if limit else due
    tracer.event(TRANSITION, role=ROLE, stage="review_start", due=len(due), reviewing=len(batch),
                 brief_version=approved.brief_version)
    outcomes = []
    for entry in batch:
        outcome = review_candidate(repo_root, client, tracer, entry, approved)
        outcomes.append(outcome)
        tracer.event(TRANSITION, role=ROLE, candidate_id=entry.id, stage="reviewed",
                     action=outcome.action, detail=outcome.detail)
        if on_outcome:
            on_outcome(outcome)
    tracer.event(TRANSITION, role=ROLE, stage="review_end",
                 **{a: sum(1 for o in outcomes if o.action == a) for a in ("scored", "watching", "dismissed", "failed")})
    return ReviewPass(outcomes=outcomes, remaining=len(due) - len(batch))
