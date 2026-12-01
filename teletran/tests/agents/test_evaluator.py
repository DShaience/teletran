"""The Evaluator stage (PRD §6, §14.4, §14.5): the plan's checks run as written, the
verdict sees their real output and the diff, a retry goes back to the Builder with
the feedback, and the outcome is recorded."""

import json
from pathlib import Path

import pytest

from helpers import config, entry, git, git_repo
from teletran import ops
from teletran.ledger import load_entry
from teletran.llm import LLMClient, LLMError
from teletran.llm.client import LLMReply
from teletran.models import POCStatus
from teletran.orchestrator.evaluate import build_and_evaluate, evaluate_built
from teletran.sandbox.docker import CommandResult
from teletran.trace import Tracer

from test_build_graph import fake_tools
from test_profiler import ScriptedModel, calls

CHECK = "python poc/filter.py --data tests/fixtures"
PLAN = {
    "hypothesis": "If we add a filter, F1 rises.", "approach": "Try it on the fixtures.",
    "steps": ["Write poc/filter.py", "Run it"], "kill_criteria": ["the filter needs a GPU"], "dependencies": [],
    "budget_minutes": 30,
    "success_criteria": [{"description": "F1 at least 0.9", "check": CHECK, "expect_output": "F1 0\\.9"}],
}


class Model(ScriptedModel):
    """Tool calls for the Builder, JSON for the Evaluator, through the real
    LLMClient.structured (its parsing and its one retry)."""

    tracer = Tracer.disabled()
    structured = LLMClient.structured

    def with_tracer(self, tracer):
        return self


def verdict(**fields) -> LLMReply:
    body = {"analysis": "Read the output and the diff.", "weakened_checks": [], "kill_criteria": [],
            "status": "completed-pass", "feedback": "", "summary": "F1 rose to 0.93.", "recommendation": "promote",
            **fields}
    return LLMReply(content=json.dumps(body), reasoning="", tool_calls=[], finish_reason="stop", model="fake")


class Sandbox:
    """Answers check commands from a queue, in order; everything else succeeds."""

    answers: list[CommandResult] = []
    commands: list[str] = []

    def __init__(self, worktree, config, name=None):
        pass

    def run(self, command, timeout=None):
        Sandbox.commands.append(command)
        return Sandbox.answers.pop(0) if command == CHECK and Sandbox.answers else CommandResult(0, "ok")

    def stop(self):
        pass


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git_repo(tmp_path)
    config(tmp_path, "product_name: Widget\nbase_branch: main\n")
    entry(tmp_path, "c1", POCStatus.SCORED, title="A filter")
    ops.greenlight(tmp_path, "c1")
    ops.submit_plan(tmp_path, "c1", PLAN)
    Sandbox.answers, Sandbox.commands = [], []
    return tmp_path


def run(repo, model):
    return build_and_evaluate(repo, model, Tracer.for_run(repo, "run-1"), sandbox_factory=Sandbox,
                              tools_factory=fake_tools)


def test_a_poc_sent_back_once_is_rebuilt_on_the_feedback_and_reported(repo) -> None:
    Sandbox.answers = [CommandResult(1, "FileNotFoundError: data/frames.tif"), CommandResult(0, "F1 0.93")]
    model = Model(
        calls(("write_file", {"path": "poc/filter.py", "content": "print('F1 0.93')  # the filter\n"})),
        calls(("finish", {"summary": "built it"})),
        verdict(status="retry", feedback="Read the frames from tests/fixtures, not data/."),
        calls(("finish", {"summary": "now reads tests/fixtures"})),
        verdict(),
    )

    built, evaluated = run(repo, model)

    assert [o.state for o in evaluated] == ["retry", "completed-pass"]
    assert Sandbox.commands.count(CHECK) == 2  # the plan's check, exactly as written
    first_verdict_request = model.sent[2][-1]["content"]
    assert "FileNotFoundError" in first_verdict_request and "mechanical result: FAIL" in first_verdict_request
    assert "+print('F1 0.93')  # the filter" in first_verdict_request  # the diff of the file the check runs
    second_round_opening = model.sent[3][1]["content"]
    assert "Read the frames from tests/fixtures, not data/." in second_round_opening
    assert len(model.sent[3]) == 2  # a fresh context, not round one's conversation

    stored = load_entry(repo, "c1")
    report = (repo / stored.report_path).read_text(encoding="utf-8")
    assert stored.status == POCStatus.COMPLETED_PASS and stored.eval_round == 2
    assert f"`{CHECK}`: exit 0, output matched" in report
    assert "Round 1: 0/1 check(s) passed; sent back: Read the frames" in report
    assert "poc/filter.py" in git(repo, "ls-tree", "-r", "--name-only", stored.branch)


def test_a_pass_over_a_failing_check_is_refused_and_the_correction_recorded(repo) -> None:
    Sandbox.answers = [CommandResult(0, "F1 0.71")]  # exit 0, but expect_output doesn't match
    model = Model(calls(("finish", {"summary": "done; it works"})),
                  verdict(),
                  verdict(status="completed-fail", recommendation="drop", summary="F1 0.71, below 0.9."))

    _, [evaluated] = run(repo, model)

    assert evaluated.state == "completed-fail"
    assert "completed-pass needs every check to pass" in model.sent[-1][-1]["content"]


def test_a_check_judged_weakened_is_named_in_the_report(repo) -> None:
    Sandbox.answers = [CommandResult(0, "F1 0.93")]
    model = Model(calls(("finish", {"summary": "done"})),
                  verdict(status="inconclusive", recommendation="revisit-later", summary="The check prints a constant.",
                          weakened_checks=[{"check": 1, "why": "poc/filter.py prints F1 0.93 without filtering"}]))

    run(repo, model)

    report = (repo / load_entry(repo, "c1").report_path).read_text(encoding="utf-8")
    assert "judged weakened by the Evaluator: poc/filter.py prints F1 0.93 without filtering" in report


def test_an_unreachable_model_leaves_the_poc_to_evaluate_next_run(repo) -> None:
    Sandbox.answers = [CommandResult(0, "F1 0.93") for _ in range(3)]
    run(repo, Model(calls(("finish", {"summary": "done"})), verdict()))  # built and reported; start again
    entry(repo, "c2", POCStatus.SCORED, title="Another")
    ops.greenlight(repo, "c2")
    ops.submit_plan(repo, "c2", PLAN)

    class Down(Model):
        def chat(self, role, *args, **kwargs):
            if role == "evaluator":
                raise LLMError("the server went away")
            return super().chat(role, *args, **kwargs)

    _, [evaluated] = run(repo, Down(calls(("finish", {"summary": "done"}))))

    stored = load_entry(repo, "c2")
    assert evaluated.state == "unavailable"
    assert stored.status == POCStatus.IN_PROGRESS and ops.awaiting_evaluation(stored)
    assert evaluate_built(repo, Model(verdict()), Tracer.disabled(), sandbox_factory=Sandbox)[0].state == \
        "completed-pass"


def test_a_revisited_poc_is_built_again_fresh_and_its_earlier_attempt_kept(repo) -> None:
    """The Evaluator recommends revisit-later; a person sends it back for another go."""
    Sandbox.answers = [CommandResult(1, "ModuleNotFoundError: embedseg"), CommandResult(0, "F1 0.93")]
    model = Model(calls(("write_file", {"path": "poc/stub.py", "content": "x\n"})),
                  calls(("finish", {"summary": "the package is broken"})),
                  verdict(status="inconclusive", recommendation="revisit-later", summary="The package didn't import."),
                  calls(("write_file", {"path": "poc/filter.py", "content": "print('F1 0.93')\n"})),
                  calls(("finish", {"summary": "built it"})),
                  verdict())
    run(repo, model)
    first = load_entry(repo, "c1")
    with pytest.raises(ops.OpsError, match="a note is required"):
        ops.revisit_poc(repo, "c1", " ")

    ops.revisit_poc(repo, "c1", "a Teletran bug broke the last attempt")
    run(repo, model)

    stored = load_entry(repo, "c1")
    assert stored.status == POCStatus.COMPLETED_PASS and stored.branch != first.branch
    [earlier] = stored.earlier_attempts
    assert (earlier.status, earlier.branch) == ("inconclusive", first.branch)
    assert "The package didn't import." in (repo / earlier.report_path).read_text(encoding="utf-8")
    opening = model.sent[3][1]["content"]
    assert "Attempt 2" in opening and "a Teletran bug broke the last attempt" in opening
    tracked = git(repo, "ls-tree", "-r", "--name-only", stored.branch)
    assert "poc/filter.py" in tracked and "poc/stub.py" not in tracked  # fresh from the base branch
    assert "Attempt 1: inconclusive" in (repo / stored.report_path).read_text(encoding="utf-8")
    with pytest.raises(ops.OpsError, match="only a POC that ended"):
        ops.revisit_poc(repo, "c1", "again")
