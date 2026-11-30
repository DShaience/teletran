"""The plan contract (PRD §12.3). The Evaluator trusts a check's exit code
mechanically, so ops refuses any check whose exit code can't mean what it says."""

from pathlib import Path

import pytest
import yaml

from helpers import config, entry
from teletran import ops
from teletran.ledger import entry_path, load_entry
from teletran.models import POCStatus


def plan(**overrides) -> dict:
    return {
        "hypothesis": "If we swap Cellpose for CellViT, nuclei F1 rises on the lab's fixtures.",
        "approach": "Run both on tests/fixtures and compare F1 against the ground-truth masks.",
        "steps": ["Install CellViT", "Write poc/compare.py", "Run it on tests/fixtures"],
        "success_criteria": [{"description": "CellViT beats the baseline",
                              "check": "python poc/compare.py --min-gain 0.02", "expect_output": ""}],
        "kill_criteria": ["Weights need a licence request"],
        "dependencies": ["torch>=2.2", "cellvit"],
        "budget_minutes": 45,
        **overrides,
    }


def with_check(command: str) -> dict:
    return plan(success_criteria=[{"description": "it works", "check": command, "expect_output": ""}])


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    config(tmp_path, "product_name: Widget\nbuilder_budget_minutes: 60\n")
    entry(tmp_path, "c1", POCStatus.GREENLIT)
    return tmp_path


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("python poc/compare.py || true", "turns a failure into a pass"),
        ("python poc/compare.py; echo done", "only the last one's exit code"),
        ("python poc/compare.py | tee log.txt", "set expect_output instead"),
        ("python poc/compare.py &", "background"),
        ("echo PASS", "can't fail"),
        ("cd poc && true", "can't fail"),
        ("", "is empty"),
        ("python 'poc/compare.py", "doesn't parse"),
        ("python poc/a.py\npython poc/b.py", "several lines"),
    ],
)
def test_a_check_that_cannot_mean_what_it_says_is_refused(repo, command, message) -> None:
    with pytest.raises(ops.OpsError, match=message):
        ops.submit_plan(repo, "c1", with_check(command))
    assert load_entry(repo, "c1").status == POCStatus.GREENLIT


@pytest.mark.parametrize("command", [
    "python -m pytest tests/poc_cellvit -q",
    "cd poc && PYTHONPATH=../src python compare.py --min-gain 0.02 2>&1",
    "test -f results/f1.json && python -c 'import json,sys; sys.exit(json.load(open(\"results/f1.json\"))[\"f1\"] < 0.8)'",
])
def test_a_real_check_is_accepted(repo, command) -> None:
    assert ops.submit_plan(repo, "c1", with_check(command)).entry.status == POCStatus.PLANNED


def test_every_problem_is_listed_at_once(repo) -> None:
    """The Planner fixes them in one pass rather than one refusal at a time."""
    bad = plan(success_criteria=[], dependencies=["git+https://github.com/x/y"], budget_minutes=90, steps=[])

    with pytest.raises(ops.OpsError) as refused:
        ops.submit_plan(repo, "c1", bad)

    for expected in ("no success criterion", "isn't a PyPI name", "builder_budget_minutes (60)", "steps is empty"):
        assert expected in str(refused.value)


def test_a_plan_is_stored_and_never_overwritten(repo) -> None:
    first = ops.submit_plan(repo, "c1", plan(), run_id="run-1")

    assert first.entry.plan_path == "poc-results/c1/plan.yaml"
    assert yaml.safe_load(first.path.read_text(encoding="utf-8"))["success_criteria"][0]["check"] == \
        "python poc/compare.py --min-gain 0.02"
    with pytest.raises(ops.OpsError, match="needs a reason"):
        ops.submit_plan(repo, "c1", plan(budget_minutes=30))

    second = ops.submit_plan(repo, "c1", plan(budget_minutes=30), revision_reason="the fixtures are smaller")

    assert second.entry.plan_path == "poc-results/c1/plan.v2.yaml"
    assert yaml.safe_load(first.path.read_text(encoding="utf-8"))["budget_minutes"] == 45


@pytest.mark.parametrize("status", [POCStatus.SCORED, POCStatus.IN_PROGRESS])
def test_only_a_greenlit_poc_is_planned(tmp_path, status) -> None:
    """Before greenlight nothing is chosen; once the build starts the plan is fixed."""
    config(tmp_path)
    entry(tmp_path, "c1", status)

    with pytest.raises(ops.OpsError, match="only a greenlit POC"):
        ops.submit_plan(tmp_path, "c1", plan())


def test_an_older_entry_is_written_back_as_the_current_schema(tmp_path) -> None:
    """Otherwise a version-4 entry moved to `planned` still says 4, and an older
    install loads it instead of refusing (PRD §12.2)."""
    config(tmp_path)
    entry(tmp_path, "c1", POCStatus.GREENLIT, schema_version=4)

    ops.submit_plan(tmp_path, "c1", plan())

    assert yaml.safe_load(entry_path(tmp_path, "c1").read_text(encoding="utf-8"))["schema_version"] == 5
