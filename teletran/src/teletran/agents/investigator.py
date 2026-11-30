"""The Investigator (PRD §9.3): checks a scored candidate's claims against sources an
API search doesn't return, and drills down into what an integration builds on.

A read-only tool loop. Its one finishing tool goes through ops, which refuses a
confirmed claim that cites a page it never fetched, and a drill-down URL no tool
returned.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .. import brief as brief_module
from .. import ops
from ..ledger import save_entry
from ..llm import LLMClient
from ..models import LedgerEntry
from ..trace import TRANSITION, Tracer
from .loop import Tool, ToolError, object_schema, run_tool_loop, string_list
from .reviewer import candidate_message
from .web_tools import WebTools

ROLE = "investigator"
PROMPT = Path(__file__).parent / "prompts" / "investigator.md"


@dataclass
class InvestigatorResult:
    candidate_id: str
    finished: bool
    stop_reason: str
    steps: int
    claims: int = 0
    drill_down: list[str] = field(default_factory=list)
    drill_down_skipped: list[str] = field(default_factory=list)


def _score_lines(entry: LedgerEntry) -> str:
    if not entry.score_history:
        return f"Status: {entry.status.value}" + (f"; reason: {entry.decision_reason}" if entry.decision_reason else "")
    score = entry.score_history[-1].score
    lines = [
        f"The Reviewer's score: relevance {score.relevance:g}, impact {score.impact:g}, "
        f"feasibility {score.feasibility:g}, time_to_signal {score.time_to_signal:g} "
        f"(total {score.weighted_total:.2f}); kind {score.kind}; evidence {score.evidence_level}.",
    ]
    if score.assessment:
        lines.append(f"Its assessment: {score.assessment}")
    lines.append(f"Its product fit: {score.product_fit}")
    return "\n".join(lines)


def investigate(
    repo_root: Path,
    client: LLMClient,
    tracer: Tracer,
    entry: LedgerEntry,
    approved: brief_module.ProductBrief,
    *,
    questions: Optional[list[str]] = None,
    round: int = 1,
    web: Optional[WebTools] = None,
) -> InvestigatorResult:
    config = ops.config_for(repo_root)
    settings = config.llm.for_role(ROLE)
    max_steps = settings.max_steps or 12
    tracer = tracer.bind(role=ROLE, candidate_id=entry.id)
    client = client.with_tracer(tracer)
    web = web or WebTools()
    drill_max = config.review.drill_down_per_candidate
    added: list[str] = []
    skipped: list[str] = []

    def submit_findings(args: dict) -> int:
        # A bad drill-down URL is skipped, never a reason to refuse the findings: seen
        # live, that refusal three times running lost a whole investigation.
        drill = [d for d in args.get("drill_down") or [] if isinstance(d, dict)]
        try:
            investigation = ops.record_investigation(
                repo_root, entry.id,
                claims=list(args.get("claims") or []),
                already_used=list(args.get("already_used") or []),
                notes=str(args.get("notes") or ""),
                fetched=web.fetched, round=round, run_id=tracer.run_id or "", questions=questions,
            )
        except ops.OpsError as exc:
            raise ToolError(str(exc)) from exc
        for item in drill[:drill_max]:
            try:
                child = ops.add_drill_down(
                    repo_root, entry.id, name=str(item.get("name") or ""), url=str(item.get("url")).strip(),
                    title=str(item.get("title") or ""), why=str(item.get("why") or ""), seen=web.seen,
                )
                added.append(child.id)
            except ops.OpsError as exc:
                skipped.append(str(exc))  # a duplicate is not the model's mistake to fix
        if added:
            stored = ops.load_candidate(repo_root, entry.id)
            stored.investigations[-1].drill_down = list(added)
            save_entry(repo_root, stored)
        return len(investigation.claims)

    claim_schema = {
        "type": "object",
        "properties": {
            "claim": {"type": "string"},
            "status": {"type": "string", "enum": ["confirmed", "contradicted", "unverifiable"]},
            "source": {"type": "string"},
            "independent": {"type": "boolean"},
        },
        "required": ["claim", "status", "source", "independent"],
    }
    drill_schema = {
        "type": "object",
        "properties": {k: {"type": "string"} for k in ("name", "url", "title", "why")},
        "required": ["name", "url", "title", "why"],
    }
    tools = web.tools() + [Tool(
        "submit_findings",
        "Submit what you checked. Ends your work. Refused, with the reason, if a claim cites a page you didn't fetch.",
        object_schema({
            "claims": {"type": "array", "items": claim_schema},
            "already_used": string_list("Methods it builds on that the product already uses"),
            "drill_down": {"type": "array", "items": drill_schema},
            "notes": {"type": "string"},
        }),
        submit_findings,
        finishes=True,
    )]

    opening = candidate_message(approved, entry) + "\n" + _score_lines(entry)
    if questions:
        opening += ("\n\n# The Critic asks you to check\n"
                    + "\n".join(f"- {q}" for q in questions)
                    + "\nAnswer these first; each is a claim to confirm, contradict or mark unverifiable.")
    system = PROMPT.read_text(encoding="utf-8").format(max_steps=max_steps, drill_down_max=drill_max)
    tracer.event(TRANSITION, stage="investigate_start", round=round, questions=questions or [])
    result = run_tool_loop(
        client, ROLE, [{"role": "system", "content": system}, {"role": "user", "content": opening}],
        tools, max_steps=max_steps, tracer=tracer,
    )
    tracer.event(TRANSITION, stage="investigate_end", finished=result.finished, stop_reason=result.stop_reason,
                 steps=result.steps, drill_down=added, drill_down_skipped=skipped)
    return InvestigatorResult(entry.id, result.finished, result.stop_reason, result.steps,
                              claims=(result.value or 0) if result.finished else 0,
                              drill_down=added, drill_down_skipped=skipped)
