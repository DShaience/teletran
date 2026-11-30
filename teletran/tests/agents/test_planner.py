"""The Planner's failure handling (PRD §15): a refused plan goes back to the model, a
Planner that ends without a plan halts the POC, and an unreachable model does not."""

from pathlib import Path

import pytest

from helpers import approve_minimal_brief, config, entry
from teletran.agents.planner import plan_greenlit
from teletran.ledger import load_entry
from teletran.llm import LLMError
from teletran.models import POCStatus
from teletran.trace import Tracer

from test_profiler import ScriptedModel, calls, prose

GOOD = {
    "hypothesis": "If we use CellViT, F1 rises.", "approach": "Compare on fixtures.",
    "steps": ["Write poc/compare.py"], "kill_criteria": [], "dependencies": [], "budget_minutes": 30,
    "success_criteria": [{"description": "beats baseline", "check": "python poc/compare.py", "expect_output": ""}],
}


class Model(ScriptedModel):
    def with_tracer(self, tracer):
        return self


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    config(tmp_path)
    approve_minimal_brief(tmp_path)
    entry(tmp_path, "c1", POCStatus.GREENLIT)
    return tmp_path


def test_a_refused_plan_is_returned_to_the_model_and_the_fix_is_stored(repo) -> None:
    masked = {**GOOD, "success_criteria": [{**GOOD["success_criteria"][0], "check": "python poc/compare.py || true"}]}
    model = Model(calls(("submit_plan", masked)), calls(("submit_plan", GOOD)))

    [outcome] = plan_greenlit(repo, model, Tracer.for_run(repo, "run-1"))

    assert outcome.planned and load_entry(repo, "c1").status == POCStatus.PLANNED
    assert "turns a failure into a pass" in model.sent[1][-1]["content"]


def test_a_planner_that_ends_without_a_plan_leaves_the_poc_needing_attention(repo) -> None:
    model = Model(*[prose()] * 5)

    [outcome] = plan_greenlit(repo, model, Tracer.for_run(repo, "run-1"))

    stored = load_entry(repo, "c1")
    assert not outcome.planned and stored.status == POCStatus.NEEDS_ATTENTION
    assert "without a plan" in stored.decision_reason


def test_an_unreachable_model_leaves_the_poc_greenlit_for_the_next_run(repo) -> None:
    class Down(Model):
        def chat(self, *args, **kwargs):
            raise LLMError("connection refused")

    [outcome] = plan_greenlit(repo, Down(), Tracer.for_run(repo, "run-1"))

    assert not outcome.planned and load_entry(repo, "c1").status == POCStatus.GREENLIT
