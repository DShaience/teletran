"""The Evaluator's verdict is held to the checks' real results (PRD §6): it may judge
a passing check hollow, never call a failing check a pass."""

import pytest

from teletran import ops
from teletran.models import CheckResult

PASSED = CheckResult(description="F1 rises", check="python poc/eval.py", exit_code=0)
FAILED = CheckResult(description="F1 rises", check="python poc/eval.py", exit_code=1)
TIMED_OUT = CheckResult(description="F1 rises", check="python poc/eval.py", exit_code=124, timed_out=True)
UNMATCHED = CheckResult(description="F1 rises", check="python poc/eval.py", exit_code=0,
                        expect_output="F1 0\\.9", output_matched=False)
KILLS = ["the model needs a GPU"]


def verdict(**changes) -> dict:
    return {"status": "completed-pass", "weakened_checks": [], "kill_criteria": [], "feedback": "",
            "summary": "F1 rose from 0.81 to 0.86.", "recommendation": "promote", **changes}


@pytest.mark.parametrize(("given", "checks", "rounds_left", "refused"), [
    (verdict(), [PASSED], 0, None),
    (verdict(), [FAILED], 0, "check 1 (exit 1)"),
    (verdict(), [TIMED_OUT], 0, "check 1 (timed out)"),
    (verdict(), [UNMATCHED], 0, "didn't match expect_output"),
    (verdict(weakened_checks=[{"check": 1, "why": "threshold lowered"}]), [PASSED], 0, "judged weakened"),
    (verdict(weakened_checks=[{"check": 2, "why": "x"}]), [PASSED], 0, "numbered 1-1"),
    (verdict(status="completed-fail", recommendation="drop"), [FAILED], 0, None),
    (verdict(status="completed-fail"), [FAILED], 0, "only a completed-pass can be recommended"),
    (verdict(status="killed-early", recommendation="drop"), [FAILED], 0, "needs a kill criterion marked hit"),
    (verdict(status="killed-early", recommendation="drop",
             kill_criteria=[{"criterion": 1, "hit": True, "evidence": "CUDA required"}]), [FAILED], 0, None),
    (verdict(status="killed-early", recommendation="drop",
             kill_criteria=[{"criterion": 3, "hit": True, "evidence": "x"}]), [FAILED], 0, "the plan has 1"),
    (verdict(status="retry", feedback="read the fixtures, not data/"), [FAILED], 1, None),
    (verdict(status="retry", feedback="read the fixtures"), [FAILED], 0, "no Builder rounds are left"),
    (verdict(status="retry", feedback=" "), [FAILED], 1, "retry needs feedback"),
    (verdict(summary=""), [PASSED], 0, "summary is empty"),
    (verdict(status="inconclusive", recommendation="drop"), [TIMED_OUT], 0, "can't justify drop"),
    (verdict(status="inconclusive", recommendation="needs-bigger-poc"), [TIMED_OUT], 0, None),
])
def test_a_verdict_is_held_to_the_checks(given, checks, rounds_left, refused) -> None:
    problems = ops.check_verdict(given, checks, KILLS, rounds_left)

    if refused is None:
        assert problems == []
    else:
        assert any(refused in p for p in problems), problems
