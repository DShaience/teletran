"""The Planner (PRD §6, §12.3): turns a greenlit candidate into a plan whose success
criteria are commands, before the Builder writes a line.

A read-only tool loop over the POC's checkout, so the checks it writes name the
product's real tests, data and entry points rather than guesses. Its one finishing
tool goes through ops, which refuses a check whose exit code can't mean what it says.
A Planner that ends without a plan leaves the POC needs-attention; an unreachable
model leaves it greenlit, to be planned on the next run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .. import brief as brief_module
from .. import ops, views
from ..ledger import list_entries
from ..llm import LLMClient, LLMError
from ..models import LedgerEntry, POCStatus
from ..trace import TRANSITION, Tracer
from .investigator import score_lines
from .loop import Tool, ToolError, object_schema, run_tool_loop, string_list
from .repo_tools import RepoReader
from .reviewer import candidate_message

ROLE = "planner"
PROMPT = Path(__file__).parent / "prompts" / "planner.md"
MAX_PROFILE_CHARS = 12_000


@dataclass
class PlannerResult:
    candidate_id: str
    planned: bool
    detail: str
    steps: int = 0
    plan_path: Optional[str] = None


def _opening(repo_root: Path, entry: LedgerEntry, approved) -> str:
    profile = json.dumps(views.repo_profile(repo_root), ensure_ascii=False, indent=1)
    if len(profile) > MAX_PROFILE_CHARS:
        profile = profile[:MAX_PROFILE_CHARS] + "\n[... repo map truncated]"
    return (candidate_message(approved, entry) + "\n" + score_lines(entry)
            + "\n\n# The product's repo (a map; open files with the tools)\n\n" + profile)


def plan_candidate(repo_root: Path, client: LLMClient, tracer: Tracer, entry: LedgerEntry,
                   approved: brief_module.ProductBrief, *, revision_reason: Optional[str] = None) -> PlannerResult:
    """`revision_reason` re-plans a POC that is planned but not yet building: the new
    plan is plan.v<n>.yaml, and the earlier one stays (PRD §12.3)."""
    config = ops.config_for(repo_root)
    max_steps = config.llm.for_role(ROLE).max_steps or 10
    tracer = tracer.bind(role=ROLE, candidate_id=entry.id)
    client = client.with_tracer(tracer)
    # The checkout the Builder will work in, when there is one: the plan's paths are its paths.
    checkout = Path(entry.isolation_path) if entry.isolation_path and Path(entry.isolation_path).is_dir() else repo_root
    reader = RepoReader(checkout)

    def submit(args: dict) -> str:
        try:
            result = ops.submit_plan(repo_root, entry.id, args, run_id=tracer.run_id or "",
                                     revision_reason=revision_reason)
        except ops.OpsError as exc:
            raise ToolError(str(exc)) from exc
        return result.entry.plan_path or ""

    check = {
        "type": "object",
        "properties": {
            "description": {"type": "string", "description": "What passing shows"},
            "check": {"type": "string", "description": "One shell command line; exit code 0 = pass"},
            "expect_output": {"type": "string", "description": "Optional regex its output must match; empty for none"},
        },
        "required": ["description", "check", "expect_output"],
    }
    tools = reader.tools() + [Tool(
        "submit_plan",
        "Submit the POC plan. Ends your work. Refused, listing every problem, if a check can't fail "
        "or the plan is incomplete.",
        object_schema({
            "hypothesis": {"type": "string", "description": "If we do X, we expect Y"},
            "approach": {"type": "string"},
            "steps": string_list("Ordered steps, each a handful of Builder tool calls"),
            "success_criteria": {"type": "array", "items": check},
            "kill_criteria": string_list("Conditions under which the attempt should stop early"),
            "dependencies": string_list("PyPI packages the repo doesn't already install"),
            "budget_minutes": {"type": "integer"},
        }),
        submit,
        finishes=True,
    )]
    system = PROMPT.read_text(encoding="utf-8").format(
        budget=config.builder_budget_minutes, max_steps=max_steps, cpus=config.sandbox.cpus,
        memory=config.sandbox.memory, command_timeout=config.sandbox.command_timeout_seconds)
    tracer.event(TRANSITION, stage="plan_start", revision_reason=revision_reason)
    try:
        result = run_tool_loop(
            client, ROLE,
            [{"role": "system", "content": system}, {"role": "user", "content": _opening(repo_root, entry, approved)}],
            tools, max_steps=max_steps, tracer=tracer,
        )
    except LLMError as exc:
        # The model wasn't reachable: nothing is wrong with this POC. It stays greenlit.
        tracer.event(TRANSITION, stage="plan_end", planned=False, error=str(exc))
        return PlannerResult(entry.id, False, f"model unavailable, will retry next run: {exc}")
    tracer.event(TRANSITION, stage="plan_end", planned=result.finished, stop_reason=result.stop_reason,
                 steps=result.steps)
    if result.finished:
        return PlannerResult(entry.id, True, result.value, steps=result.steps, plan_path=result.value)
    if revision_reason:
        return PlannerResult(entry.id, False, f"no revised plan ({result.stop_reason}); the earlier plan stands",
                             steps=result.steps)
    ops.mark_needs_attention(repo_root, entry.id, f"the Planner ended without a plan: {result.stop_reason}")
    return PlannerResult(entry.id, False, f"needs attention: {result.stop_reason}", steps=result.steps)


def plan_greenlit(repo_root: Path, client: LLMClient, tracer: Tracer, on_outcome=None) -> list[PlannerResult]:
    """Plans every greenlit POC: the Selector's choices this run, a person's
    `teletran greenlight`, and any left greenlit when the model was unreachable."""
    approved = brief_module.latest_approved(repo_root)
    if approved is None:
        return []
    outcomes = []
    for entry in list_entries(repo_root):
        if entry.status != POCStatus.GREENLIT:
            continue
        outcome = plan_candidate(repo_root, client, tracer, entry, approved)
        outcomes.append(outcome)
        if on_outcome:
            on_outcome(outcome)
    return outcomes
