"""The evaluation stage, and the build <-> evaluate loop (PRD §6, §14.4).

Every POC the Builder has stopped on is evaluated: its checks run in a fresh
sandbox, the Evaluator judges, and ops records either another Builder round or the
outcome. An unreachable model leaves the POC as it was, to be evaluated next run.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .. import git_ops, ops
from ..agents import evaluator
from ..ledger import list_entries
from ..llm import LLMClient, LLMError
from ..models import LedgerEntry
from ..sandbox.docker import Sandbox, SandboxError
from ..trace import ERROR, TRANSITION, Tracer
from .build import BuildOutcome, advance_pocs


@dataclass
class EvaluationOutcome:
    candidate_id: str
    state: str
    """retry, completed-pass, completed-fail, inconclusive, killed-early, unavailable, needs-attention"""
    detail: str


def evaluate_poc(repo_root: Path, client: LLMClient, tracer: Tracer, entry: LedgerEntry, *,
                 sandbox_factory: Callable[..., Sandbox] = Sandbox) -> EvaluationOutcome:
    config = ops.config_for(repo_root)
    tracer = tracer.bind(role=evaluator.ROLE, candidate_id=entry.id)
    client = client.with_tracer(tracer)
    worktree = Path(entry.isolation_path or "")
    if not entry.isolation_path or not worktree.is_dir():
        ops.mark_needs_attention(repo_root, entry.id, f"the POC's worktree is missing ({entry.isolation_path})")
        return EvaluationOutcome(entry.id, "needs-attention", "worktree missing")
    plan = ops.load_plan(repo_root, entry)
    round_number = entry.eval_round + 1
    rounds_left = config.autonomy.max_eval_rounds - entry.eval_round
    tracer.event(TRANSITION, stage="eval_start", round=round_number, rounds_left=rounds_left)

    sandbox = sandbox_factory(worktree, config.sandbox, name=f"teletran-eval-{entry.id[:36].lower()}-{tracer.run_id[-4:]}"
                              .replace("_", "-").replace(".", "-"))
    try:
        checks, outputs = evaluator.run_checks(sandbox, plan, tracer)
    except SandboxError as exc:
        tracer.event(ERROR, stage="eval_checks", error=repr(exc))
        ops.mark_needs_attention(repo_root, entry.id, f"the sandbox failed while running the checks: {exc}")
        return EvaluationOutcome(entry.id, "needs-attention", f"sandbox: {exc}")
    finally:
        sandbox.stop()

    if entry.isolation_mode == "branch":
        diff = git_ops.poc_diff(repo_root, worktree, config.base_branch, evaluator.files_named(plan, worktree),
                                evaluator.DIFF_CHARS)
    else:
        diff = "(a workspace copy without git: no diff is available; judge the output alone, and say so)"

    passed = sum(c.passed for c in checks)
    try:
        verdict, problems = evaluator.judge(client, tracer, entry, plan, checks, outputs, diff,
                                            rounds_left=rounds_left, output_chars=config.sandbox.output_chars)
    except LLMError as exc:
        tracer.event(TRANSITION, stage="eval_end", error=str(exc))
        return EvaluationOutcome(entry.id, "unavailable", f"{passed}/{len(checks)} check(s) passed; model "
                                                          f"unavailable, evaluated again next run: {exc}")
    if verdict is None:
        ops.mark_needs_attention(repo_root, entry.id, "the Evaluator's verdict was refused twice: "
                                 + "; ".join(problems))
        tracer.event(TRANSITION, stage="eval_end", refused=problems)
        return EvaluationOutcome(entry.id, "needs-attention", "verdict refused twice: " + "; ".join(problems))

    evaluation = evaluator.evaluation_from(verdict, checks, plan, round=round_number, run_id=tracer.run_id)
    tracer.event(TRANSITION, stage="eval_end", round=round_number, status=evaluation.status, passed=passed,
                 weakened=evaluation.weakened, recommendation=evaluation.recommendation)
    if evaluation.status == "retry":
        ops.return_to_builder(repo_root, entry.id, evaluation)
        return EvaluationOutcome(entry.id, "retry", f"{passed}/{len(checks)} check(s) passed; round "
                                                    f"{round_number + 1}: {evaluation.feedback}")
    result = ops.report_outcome(repo_root, entry.id, evaluation)
    return EvaluationOutcome(entry.id, evaluation.status, f"{passed}/{len(checks)} check(s) passed; "
                             f"{evaluation.recommendation}. {result.report_path.relative_to(repo_root).as_posix()}")


def evaluate_built(repo_root: Path, client: LLMClient, tracer: Tracer, *,
                   sandbox_factory: Callable[..., Sandbox] = Sandbox,
                   on_outcome: Optional[Callable[[EvaluationOutcome], None]] = None) -> list[EvaluationOutcome]:
    outcomes = []
    for entry in list_entries(repo_root):
        if not ops.awaiting_evaluation(entry):
            continue
        try:
            outcome = evaluate_poc(repo_root, client, tracer, entry, sandbox_factory=sandbox_factory)
        except Exception as exc:  # noqa: BLE001 -- a hard failure halts this POC, surfaced, never looped
            tracer.event(ERROR, stage="evaluate", candidate_id=entry.id, error=repr(exc))
            ops.mark_needs_attention(repo_root, entry.id, f"the evaluation failed: {type(exc).__name__}: {exc}")
            outcome = EvaluationOutcome(entry.id, "needs-attention", f"{type(exc).__name__}: {exc}")
        outcomes.append(outcome)
        if on_outcome:
            on_outcome(outcome)
    return outcomes


def build_and_evaluate(repo_root: Path, client: LLMClient, tracer: Tracer, *,
                       sandbox_factory: Callable[..., Sandbox] = Sandbox,
                       tools_factory=None,
                       on_build: Optional[Callable[[BuildOutcome], None]] = None,
                       on_evaluation: Optional[Callable[[EvaluationOutcome], None]] = None) -> tuple[list, list]:
    """Build, evaluate, and build again what the Evaluator sent back, until nothing is
    sent back. Each retry spends one of the POC's autonomy.max_eval_rounds, so this ends."""
    built, evaluated = [], []
    extra = {"tools_factory": tools_factory} if tools_factory else {}
    while True:
        built += advance_pocs(repo_root, client, tracer, sandbox_factory=sandbox_factory, on_outcome=on_build,
                              **extra)
        this_round = evaluate_built(repo_root, client, tracer, sandbox_factory=sandbox_factory,
                                    on_outcome=on_evaluation)
        evaluated += this_round
        if not any(o.state == "retry" for o in this_round):
            return built, evaluated
