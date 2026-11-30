"""The challenge stage (PRD §9.3): Investigator -> Critic rounds, then the Reviewer's
rescore. The real client, tool loop and ops run; the model is a fake server that
answers each agent by its system prompt."""

import json
from pathlib import Path

import httpx
import pytest

from helpers import approve_minimal_brief, config, entry, score
from teletran import references
from teletran.agents.critic import challenge_ranking
from teletran.agents.web_tools import WebTools
from teletran.config import LLMConfig
from teletran.ledger import load_entry
from teletran.llm import LLMClient
from teletran.trace import Tracer

CITE = "Targets the CPU-only constraint named in the brief."


def content(body: dict) -> dict:
    return {"choices": [{"message": {"content": json.dumps(body)}, "finish_reason": "stop"}], "model": "fake"}


def finish_investigating() -> dict:
    call = {"id": "c1", "type": "function", "function": {"name": "submit_findings", "arguments": json.dumps(
        {"claims": [], "already_used": [], "drill_down": [], "notes": "nothing independent found"})}}
    return {"choices": [{"message": {"content": "", "tool_calls": [call]}, "finish_reason": "tool_calls"}], "model": "fake"}


def report(*objections, requests=()) -> dict:
    return content({"overview": "Checked the top.", "objections": list(objections),
                    "evidence_requests": [{"candidate_id": c, "question": q} for c, q in requests]})


def objection(significant=True, candidate="c1") -> dict:
    return {"candidate_id": candidate, "type": "ungrounded", "claim": "the brief names no CPU-only constraint",
            "cites": [CITE], "suggested_change": "lower relevance to 2", "significant": significant}


def rescore(accept=True) -> dict:
    return content({
        "assessment": "The fit was overstated.", "kind": "method", "underlying_methods": [],
        "evidence_level": "self_reported", "evidence_basis": "Own benchmark.", "decision": "score",
        "dismiss_category": "none", "dismiss_reason": "", "relevance": 2, "impact": 3, "feasibility": 3, "time_to_signal": 3,
        "product_fit": "Loosely related to the brief's goals.", "impact_for_product": "Marginal.",
        "references": ["https://example.com/paper"],
        "objection_responses": [{"number": 1, "accept": accept, "reason": "the brief has no such constraint"}],
    })


class Agents:
    """Answers each agent from its own script, and records what each was sent."""

    def __init__(self, critic: list[dict]):
        self.critic, self.sent = list(critic), {"investigator": [], "critic": [], "reviewer": []}

    def __call__(self, request):
        body = json.loads(request.content)
        system, user = body["messages"][0]["content"], body["messages"][1]["content"]
        if "You are the Investigator" in system:
            self.sent["investigator"].append(user)
            return httpx.Response(200, json=finish_investigating())
        if "You are the Critic" in system:
            self.sent["critic"].append(user)
            return httpx.Response(200, json=self.critic.pop(0))
        self.sent["reviewer"].append(body["messages"][-1]["content"])
        return httpx.Response(200, json=rescore())


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(references, "_probe_url", lambda url: references.UNVERIFIED)
    config(tmp_path)
    approve_minimal_brief(tmp_path)
    entry(tmp_path, "c1", source="https://example.com/paper")
    entry(tmp_path, "c2", source="https://example.com/paper")
    score(tmp_path, "c1", relevance=5)
    score(tmp_path, "c2", relevance=4)
    return tmp_path


def run(repo: Path, agents: Agents, rounds: int):
    client = LLMClient(LLMConfig(), None, http=httpx.Client(transport=httpx.MockTransport(agents)), sleep=lambda s: None)
    return challenge_ranking(repo, client, Tracer.disabled(), rounds=rounds, web_factory=lambda: WebTools(
        fetch=lambda url: pytest.fail("no page fetched in these tests"), resolve=lambda h, p: ["93.184.216.34"]))


def test_an_accepted_objection_changes_the_score_and_records_what_it_did(repo: Path) -> None:
    agents = Agents([report(objection(), requests=[("c1", "is it CPU-only?")])])

    result = run(repo, agents, rounds=1)

    assert len(agents.sent["investigator"]) == 2, "each of the top candidates is investigated once"
    assert len(agents.sent["critic"]) == 1, "one round: the request is not served"
    recorded = load_entry(repo, "c1").objections[-1]
    assert (recorded.status, recorded.before, recorded.after) == ("accepted", "scored 17.00", "watching 12.50")
    assert recorded.cites == [CITE]
    assert "The Critic's objections" in agents.sent["reviewer"][0]
    assert [o.candidate_id for o in result.rescored] == ["c1"]


def test_without_a_significant_objection_the_loop_ends_early(repo: Path) -> None:
    agents = Agents([report(objection(significant=False), requests=[("c1", "is it CPU-only?")])])

    result = run(repo, agents, rounds=3)

    assert len(agents.sent["critic"]) == 1
    assert "ended early after round 1" in result.stopped
    assert len(agents.sent["investigator"]) == 2, "the request was not sent back"


def test_a_significant_objection_with_a_request_sends_the_investigator_back(repo: Path) -> None:
    agents = Agents([
        report(objection(), requests=[("c1", "Is there an independent benchmark?")]),
        report(objection(candidate="c2")),
    ])

    result = run(repo, agents, rounds=2)

    assert len(agents.sent["critic"]) == 2
    assert "Is there an independent benchmark?" in agents.sent["investigator"][-1]
    assert result.rounds_run == 2
    assert load_entry(repo, "c1").objections == [], "only the final round's objections stand"
    assert load_entry(repo, "c2").objections[-1].status == "accepted"
