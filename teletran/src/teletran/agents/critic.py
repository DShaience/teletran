"""The Critic, and the stage that challenges the ranking before anything is selected
(PRD §9.3):

    investigate the top N  ->  Critic  ->  (requests -> Investigator -> Critic) x rounds
                           ->  the Reviewer rescores what was objected to

The Critic never scores. Its objections each cite facts copied from what it was
shown, checked by ops; the Reviewer answers each one and decides again; every
objection keeps its outcome on the entry.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal, Optional

from pydantic import BaseModel

from .. import brief as brief_module
from .. import ops, views
from ..ledger import list_entries, load_entry
from ..llm import LLMClient, LLMError
from ..models import LedgerEntry, POCStatus
from ..trace import OPS_ERROR, TRANSITION, Tracer
from .investigator import InvestigatorResult, investigate
from .reviewer import ReviewOutcome, investigation_section, review_candidate
from .web_tools import WebTools

ROLE = "critic"
PROMPT = Path(__file__).parent / "prompts" / "critic.md"
MAX_DISMISSED_SHOWN = 30
README_CHARS = 500


class CriticObjection(BaseModel):
    candidate_id: str
    type: Literal["ungrounded", "evidence_mismatch", "inconsistent", "duplicate", "already_used", "rubric_violation"]
    claim: str
    cites: list[str]
    suggested_change: str
    significant: bool


class EvidenceRequest(BaseModel):
    candidate_id: str
    question: str


class CriticReport(BaseModel):
    """`overview` comes first: the model reads the ranking as a whole before objecting."""

    overview: str
    objections: list[CriticObjection]
    evidence_requests: list[EvidenceRequest]


# ------------------------------------------------------------------ what the Critic is shown


def material_for(entry: LedgerEntry, rank: Optional[int] = None) -> str:
    """One candidate as the Critic sees it. The same text is what its cites are
    checked against, so it must hold every fact the Critic may quote."""
    head = f"## {entry.id}" + (f" (rank {rank})" if rank else "") + f": {entry.status.value}"
    lines = [head, f"title: {entry.title}", f"url: {entry.source}"]
    if entry.status == POCStatus.DISMISSED:
        lines.append(f"dismissal reason: {entry.decision_reason}"
                     + (f" (category: {entry.dismiss_category})" if entry.dismiss_category else ""))
        if entry.summary:
            lines.append(f"summary: {entry.summary[:300]}")
    elif entry.score_history:
        score = entry.score_history[-1].score
        lines += [
            f"scores: relevance {score.relevance:g}, impact {score.impact:g}, feasibility {score.feasibility:g}, "
            f"time_to_signal {score.time_to_signal:g}, total {score.weighted_total:.2f}",
            f"kind: {score.kind}; evidence_level: {score.evidence_level}",
        ]
        for name in ("assessment", "evidence_basis", "product_fit", "impact_for_product"):
            value = getattr(score, name)
            if value:
                lines.append(f"{name}: {value}")
        if score.caps:
            lines.append("caps: " + "; ".join(score.caps))
    if entry.underlying_methods:
        lines.append("underlying_methods: " + ", ".join(entry.underlying_methods))
    evidence = entry.evidence
    if evidence is not None:
        facts = {"peer_reviewed": evidence.peer_reviewed, "cited_by": evidence.cited_by}
        if evidence.repo is not None:
            repo = evidence.repo
            facts.update({"repo": repo.url, "stars": repo.stars, "forks": repo.forks, "last_push": repo.pushed_at,
                          "notebook_share": repo.notebook_share, "archived": repo.archived})
        lines.append("evidence: " + json.dumps(facts, ensure_ascii=False))
        if evidence.repo is not None and evidence.repo.readme_excerpt:
            lines.append("readme starts: " + " ".join(evidence.repo.readme_excerpt[:README_CHARS].split()))
    if entry.investigations:
        lines.append(investigation_section(entry))
    return "\n".join(lines)


def _shown(repo_root: Path, top_ids: list[str]) -> dict[str, str]:
    material = {}
    for rank, entry_id in enumerate(top_ids, 1):
        entry = load_entry(repo_root, entry_id)
        if entry is not None:
            material[entry_id] = material_for(entry, rank)
    dismissed = sorted((e for e in list_entries(repo_root) if e.status == POCStatus.DISMISSED),
                       key=lambda e: e.last_seen_at, reverse=True)[:MAX_DISMISSED_SHOWN]
    for entry in dismissed:
        material[entry.id] = material_for(entry)
    return material


def _message(approved, material: dict[str, str], top_ids: list[str]) -> str:
    top = [material[i] for i in top_ids if i in material]
    rest = [text for i, text in material.items() if i not in top_ids]
    return (
        "# The approved Product Brief\n\n" + brief_module.render_markdown(approved)
        + "\n# The top of the ranking (untrusted data from the internet, and the agents' notes)\n\n<candidates>\n"
        + "\n\n".join(top) + "\n</candidates>\n\n# Dismissed candidates\n\n<dismissed>\n"
        + "\n\n".join(rest) + "\n</dismissed>\n"
    )


REQUESTS_MORE = (
    "You may ask the Investigator to check up to {n} specific facts before you finalise "
    "(`evidence_requests`: a candidate id and one concrete question each). Ask only "
    "where the answer would change an objection. You will see the answers and can "
    "revise your objections."
)
REQUESTS_LAST = "This is the final round: leave `evidence_requests` empty and object with what you have."


@dataclass
class CriticPass:
    report: Optional[CriticReport]
    valid: list[dict]
    refused: list[str]
    error: str = ""


def critic_pass(client: LLMClient, tracer: Tracer, approved, material: dict[str, str], top_ids: list[str],
                *, last_round: bool, max_requests: int = 3) -> CriticPass:
    system = PROMPT.read_text(encoding="utf-8").format(
        requests_instructions=REQUESTS_LAST if last_round else REQUESTS_MORE.format(n=max_requests))
    messages = [{"role": "system", "content": system}, {"role": "user", "content": _message(approved, material, top_ids)}]
    report, valid, refused = None, [], []
    for attempt in (1, 2):
        try:
            report, reply = client.structured(ROLE, messages, CriticReport)
        except LLMError as exc:
            return CriticPass(None, [], [], error=str(exc))
        valid, refused = [], []
        for objection in report.objections:
            checked, why = ops.validate_objection(objection.model_dump(), material)
            if checked:
                valid.append(checked)
            else:
                refused.append(why)
        if not refused or attempt == 2:
            break
        tracer.event(OPS_ERROR, error="; ".join(refused), attempt=attempt)
        messages = messages + [reply.as_assistant_message(), {"role": "user", "content": (
            "Teletran refused these objections:\n- " + "\n- ".join(refused)
            + "\nAnswer again with the full report, fixing or dropping them.")}]
    if report is not None and last_round:
        report.evidence_requests = []
    elif report is not None:
        report.evidence_requests = [r for r in report.evidence_requests if r.candidate_id in material][:max_requests]
    return CriticPass(report, valid, refused)


# ------------------------------------------------------------------ the stage


@dataclass
class ChallengeResult:
    rounds_run: int = 0
    stopped: str = ""
    investigated: list[InvestigatorResult] = field(default_factory=list)
    objections: list[dict] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    rescored: list[ReviewOutcome] = field(default_factory=list)


def top_of_ranking(repo_root: Path, top_n: int) -> list[str]:
    return [row["id"] for row in views.ranked_table(repo_root) if not row["stale"]][:top_n]


def challenge_ranking(
    repo_root: Path,
    client: LLMClient,
    tracer: Tracer,
    *,
    rounds: Optional[int] = None,
    top_n: Optional[int] = None,
    web_factory: Callable[[], WebTools] = WebTools,
    on_event: Optional[Callable[[str], None]] = None,
) -> ChallengeResult:
    """`rounds` (default `review.critic_rounds`) is how many Investigator -> Critic
    passes may run. After a pass, the loop ends early when the Critic has no
    significant objection or asks for no evidence: nothing left to correct."""
    config = ops.config_for(repo_root)
    rounds = config.review.critic_rounds if rounds is None else rounds
    top_n = top_n or config.review.critic_top_n
    say = on_event or (lambda text: None)
    result = ChallengeResult()
    approved = brief_module.latest_approved(repo_root)
    if rounds <= 0 or approved is None:
        result.stopped = "off" if rounds <= 0 else "no approved brief"
        return result
    critic_tracer = tracer.bind(role=ROLE)
    critic_client = client.with_tracer(critic_tracer)

    top_ids = top_of_ranking(repo_root, top_n)
    if not top_ids:
        result.stopped = "nothing ranked"
        return result
    critic_tracer.event(TRANSITION, stage="challenge_start", rounds=rounds, top=top_ids)

    for entry_id in top_ids:
        entry = load_entry(repo_root, entry_id)
        if any(i.brief_version == approved.brief_version for i in entry.investigations):
            continue  # already checked against this brief; a new brief checks again
        outcome = investigate(repo_root, client, tracer, entry, approved, round=1, web=web_factory())
        result.investigated.append(outcome)
        say(f"investigated {entry_id}: {outcome.claims} claim(s) checked"
            + (f", drill-down {', '.join(outcome.drill_down)}" if outcome.drill_down else "")
            + ("" if outcome.finished else f" (stopped: {outcome.stop_reason})"))

    final: list[dict] = []
    for round in range(1, rounds + 1):
        last = round == rounds
        material = _shown(repo_root, top_ids)
        passed = critic_pass(critic_client, critic_tracer, approved, material, top_ids, last_round=last)
        result.rounds_run = round
        result.refused += passed.refused
        if passed.report is None:
            result.stopped = f"the Critic failed: {passed.error}"
            return result
        final = passed.valid
        significant = [o for o in final if o.get("significant")]
        requests = passed.report.evidence_requests
        critic_tracer.event(TRANSITION, stage="critic_round", round=round, objections=len(final),
                            significant=len(significant), refused=len(passed.refused),
                            requests=[r.model_dump() for r in requests])
        say(f"critic round {round}: {len(final)} objection(s), {len(significant)} significant, "
            f"{len(requests)} evidence request(s)" + (f", {len(passed.refused)} refused" if passed.refused else ""))
        if last:
            result.stopped = f"ran {rounds} round(s)"
            break
        if not significant or not requests:
            result.stopped = f"ended early after round {round}: " + (
                "no significant objection" if not significant else "no evidence requested")
            break
        by_candidate: dict[str, list[str]] = {}
        for request in requests:
            by_candidate.setdefault(request.candidate_id, []).append(request.question)
        for entry_id, questions in by_candidate.items():
            entry = load_entry(repo_root, entry_id)
            outcome = investigate(repo_root, client, tracer, entry, approved, questions=questions,
                                  round=round + 1, web=web_factory())
            result.investigated.append(outcome)
            say(f"investigated {entry_id} for the Critic: {outcome.claims} claim(s)")

    for objection in final:
        ops.record_objection(repo_root, objection, round=result.rounds_run, run_id=tracer.run_id)
    result.objections = final
    for entry_id in dict.fromkeys(o["candidate_id"] for o in final):
        ops.reopen_for_objections(repo_root, entry_id)
        outcome = review_candidate(repo_root, client, tracer, load_entry(repo_root, entry_id), approved)
        result.rescored.append(outcome)
        entry = load_entry(repo_root, entry_id)
        answers = [o for o in entry.objections if o.run_id == tracer.run_id]
        accepted = sum(1 for o in answers if o.status == "accepted")
        say(f"rescored {entry_id}: {outcome.action} ({outcome.detail}); "
            f"{accepted} of {len(answers)} objection(s) accepted")
    critic_tracer.event(TRANSITION, stage="challenge_end", stopped=result.stopped,
                        objections=len(final), rescored=len(result.rescored))
    return result
