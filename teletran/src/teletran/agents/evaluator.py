"""The Evaluator (PRD §6, §14.4, §14.5): code runs the plan's checks, then one
schema-constrained verdict, held to the checks' real results by ops.

    run each check in the sandbox -> diff of what the Builder changed -> verdict
        -> retry: back to the Builder with feedback (up to autonomy.max_eval_rounds)
        -> otherwise: report_outcome, report.md, the worktree reclaimed
"""

from __future__ import annotations

import re
import shlex
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel

from .. import ops
from ..llm import LLMClient
from ..models import CheckResult, Evaluation, KillJudgement, LedgerEntry, POCPlan
from ..sandbox.docker import clip
from ..trace import OPS_ERROR, TRANSITION, Tracer

ROLE = "evaluator"
PROMPT = Path(__file__).parent / "prompts" / "evaluator.md"
STORED_EXCERPT_CHARS = 2500
DIFF_CHARS = 24_000


class WeakenedCheck(BaseModel):
    check: int
    why: str


class KillCall(BaseModel):
    criterion: int
    hit: bool
    evidence: str


class Verdict(BaseModel):
    """`analysis` comes first: the model reads the evidence before it decides."""

    analysis: str
    weakened_checks: list[WeakenedCheck]
    kill_criteria: list[KillCall]
    status: Literal["completed-pass", "completed-fail", "inconclusive", "killed-early", "retry"]
    feedback: str
    summary: str
    recommendation: Literal["promote", "revisit-later", "drop", "needs-bigger-poc"]


def run_checks(sandbox, plan: POCPlan, tracer: Tracer) -> tuple[list[CheckResult], list[str]]:
    """Each check exactly as the plan wrote it; the full outputs come back too, for the verdict."""
    results, outputs = [], []
    for number, criterion in enumerate(plan.success_criteria, 1):
        started = time.monotonic()
        ran = sandbox.run(criterion.check)
        seconds = time.monotonic() - started
        matched = None
        if criterion.expect_output:
            matched = re.search(criterion.expect_output, ran.output, re.MULTILINE) is not None
        result = CheckResult(description=criterion.description, check=criterion.check, exit_code=ran.exit_code,
                             timed_out=ran.timed_out, expect_output=criterion.expect_output or None,
                             output_matched=matched, excerpt=clip(ran.output.strip(), STORED_EXCERPT_CHARS),
                             seconds=round(seconds, 1))
        tracer.event(TRANSITION, stage="check", number=number, check=criterion.check, exit_code=ran.exit_code,
                     timed_out=ran.timed_out, output_matched=matched, seconds=result.seconds, passed=result.passed)
        results.append(result)
        outputs.append(ran.output)
    return results, outputs


def files_named(plan: POCPlan, worktree: Path) -> list[str]:
    """Files the checks name, relative to the worktree: the ones whose diff matters most."""
    named = []
    for criterion in plan.success_criteria:
        try:
            words = shlex.split(criterion.check)
        except ValueError:
            words = criterion.check.split()
        for word in words:
            candidate = word.split("::")[0].removeprefix("/work/")
            while candidate.startswith("./"):
                candidate = candidate[2:]
            if not candidate or candidate.startswith(("-", "/")) or ".." in Path(candidate).parts:
                continue
            if (worktree / candidate).is_file() and candidate not in named:
                named.append(Path(candidate).as_posix())
    return named


def _message(entry: LedgerEntry, plan: POCPlan, checks: list[CheckResult], outputs: list[str],
             diff: str, output_chars: int) -> str:
    plan_text = yaml.safe_dump(plan.model_dump(mode="json", include={
        "hypothesis", "approach", "steps", "success_criteria", "kill_criteria", "budget_minutes"}),
        sort_keys=False, allow_unicode=True)
    kills = "\n".join(f"{i}. {k}" for i, k in enumerate(plan.kill_criteria, 1)) or "(none)"
    per_check = max(1500, output_chars // max(1, len(checks)))
    shown = []
    for i, (check, output) in enumerate(zip(checks, outputs), 1):
        head = (f"## Check {i}: {check.description}\n\ncommand: {check.check}\nexit code: {check.exit_code}"
                + (" (timed out)" if check.timed_out else "") + f"\nseconds: {check.seconds:.0f}")
        if check.expect_output:
            head += f"\nexpect_output {check.expect_output!r}: {'matched' if check.output_matched else 'NOT matched'}"
        head += f"\nmechanical result: {'pass' if check.passed else 'FAIL'}"
        shown.append(head + "\n\n<output>\n" + clip(output.strip(), per_check) + "\n</output>")
    rounds = f"This is evaluation round {entry.eval_round + 1}."
    if entry.evaluations:
        rounds += " Earlier rounds sent it back with:\n" + "\n".join(
            f"- round {e.round}: {' '.join(e.feedback.split())}" for e in entry.evaluations)
    return (
        f"# The POC: {entry.title}\n\nSource: {entry.source}\n\n# The plan\n\n{plan_text}\n"
        f"Kill criteria, numbered:\n{kills}\n\n# The Builder's account\n\n"
        f"Stopped because: {entry.build_stop_reason}\nSteps so far: {entry.build_steps}; minutes so far: "
        f"{entry.build_minutes:g}\n\n<builder_summary>\n{entry.build_summary or '(none)'}\n</builder_summary>\n\n"
        f"{rounds}\n\n# The checks, as Teletran just ran them\n\n" + "\n\n".join(shown)
        + f"\n\n# What the Builder changed (diff against the base branch)\n\n<diff>\n{diff}\n</diff>\n"
    )


RETRY_LEFT = "The Builder has {n} more round(s) available."
RETRY_NONE = "No rounds are left: `retry` will be refused, so choose a final status."


def judge(client: LLMClient, tracer: Tracer, entry: LedgerEntry, plan: POCPlan, checks: list[CheckResult],
          outputs: list[str], diff: str, *, rounds_left: int, output_chars: int) -> tuple[Optional[Verdict], list[str]]:
    """The verdict, or (None, problems) if ops refused it twice. LLMError propagates."""
    system = PROMPT.read_text(encoding="utf-8").format(
        retry_rule=RETRY_LEFT.format(n=rounds_left) if rounds_left > 0 else RETRY_NONE)
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": _message(entry, plan, checks, outputs, diff, output_chars)}]
    problems: list[str] = []
    for attempt in (1, 2):
        verdict, reply = client.structured(ROLE, messages, Verdict)
        problems = ops.check_verdict(verdict.model_dump(), checks, plan.kill_criteria, rounds_left)
        if not problems:
            return verdict, []
        tracer.event(OPS_ERROR, error="; ".join(problems), attempt=attempt)
        messages = messages + [reply.as_assistant_message(), {"role": "user", "content": (
            "Teletran refused this verdict:\n- " + "\n- ".join(problems)
            + "\nAnswer again with the full verdict, fixing every problem.")}]
    return None, problems


def evaluation_from(verdict: Verdict, checks: list[CheckResult], plan: POCPlan, *, round: int,
                    run_id: str) -> Evaluation:
    return Evaluation(
        round=round, at=datetime.now(timezone.utc), run_id=run_id, checks=checks,
        analysis=verdict.analysis.strip(),
        weakened={str(w.check): w.why.strip() for w in verdict.weakened_checks},
        kill_criteria=[KillJudgement(criterion=plan.kill_criteria[k.criterion - 1], hit=k.hit,
                                     evidence=k.evidence.strip()) for k in verdict.kill_criteria],
        status=verdict.status, feedback=verdict.feedback.strip() if verdict.status == "retry" else "",
        summary=verdict.summary.strip(),
        recommendation=None if verdict.status == "retry" else verdict.recommendation,
    )
