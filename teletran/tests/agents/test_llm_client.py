"""Phase 13b: the LLM client and run traces, against a fake OpenAI-compatible server."""

import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from teletran.config import LLMConfig, RoleConfig
from teletran.llm import LLMClient, LLMError, LLMOutputError, LLMUnavailable
from teletran.trace import LLM_ERROR, LLM_REQUEST, LLM_RESPONSE, Tracer, find_run, read_trace


class Verdict(BaseModel):
    relevance: int
    reason: str


def completion(content="", *, reasoning="", tool_calls=None, finish="stop") -> dict:
    message = {"role": "assistant", "content": content}
    if reasoning:
        message["reasoning_content"] = reasoning
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {
        "choices": [{"message": message, "finish_reason": finish}],
        "model": "teletran-gemma26",
        "usage": {"completion_tokens": 12},
        "timings": {"predicted_per_second": 40.0},
    }


class FakeServer:
    """Replies from a script, one entry per request. An entry is a dict (sent as JSON
    with HTTP 200), an int (an empty body with that status), or an exception."""

    def __init__(self, *script):
        self.script = list(script)
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content) if request.content else {})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, int):
            return httpx.Response(step, content=b"")
        return httpx.Response(200, json=step)


def make_client(server: FakeServer, tracer=None, **config) -> tuple[LLMClient, list[float]]:
    slept: list[float] = []
    client = LLMClient(
        LLMConfig(**config),
        tracer,
        http=httpx.Client(transport=httpx.MockTransport(server.handler)),
        sleep=slept.append,
    )
    return client, slept


def test_structured_output_sends_the_schema_and_parses_the_reply() -> None:
    server = FakeServer(completion('{"relevance": 4, "reason": "close match"}'))
    client, _ = make_client(server)

    parsed, reply = client.structured("reviewer", [{"role": "user", "content": "rate"}], Verdict)

    assert parsed == Verdict(relevance=4, reason="close match")
    sent = server.requests[0]
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["response_format"]["json_schema"]["schema"]["required"] == ["relevance", "reason"]
    assert sent["chat_template_kwargs"] == {"enable_thinking": False}, "reviewer defaults to thinking off"
    assert sent["max_tokens"] == LLMConfig().for_role("reviewer").max_tokens


def test_role_overrides_reach_the_request() -> None:
    server = FakeServer(completion('{"relevance": 1, "reason": "x"}'))
    client, _ = make_client(
        server, roles={"reviewer": RoleConfig(model="bigger", thinking=True, max_tokens=4000, temperature=0.2)}
    )

    client.structured("reviewer", [], Verdict)

    sent = server.requests[0]
    assert (sent["model"], sent["max_tokens"], sent["temperature"]) == ("bigger", 4000, 0.2)
    assert sent["chat_template_kwargs"] == {"enable_thinking": True}


def test_thinking_control_none_sends_no_template_kwargs() -> None:
    server = FakeServer(completion('{"relevance": 1, "reason": "x"}'))
    client, _ = make_client(server, thinking_control="none")

    client.structured("reviewer", [], Verdict)

    assert "chat_template_kwargs" not in server.requests[0]


def test_invalid_output_is_retried_once_with_the_error() -> None:
    server = FakeServer(
        completion('{"relevance": "high"}'),
        completion('{"relevance": 5, "reason": "fixed"}'),
    )
    client, _ = make_client(server)

    parsed, _ = client.structured("reviewer", [{"role": "user", "content": "rate"}], Verdict)

    assert parsed.relevance == 5
    retry_messages = server.requests[1]["messages"]
    assert retry_messages[1] == {"role": "assistant", "content": '{"relevance": "high"}'}
    assert "did not match" in retry_messages[2]["content"]
    assert "relevance" in retry_messages[2]["content"]


def test_invalid_output_twice_raises() -> None:
    server = FakeServer(completion("not json"), completion("still not json"))
    client, _ = make_client(server)

    with pytest.raises(LLMOutputError, match="invalid Verdict output twice"):
        client.structured("reviewer", [], Verdict)


def test_reply_cut_off_by_thinking_says_so() -> None:
    """Measured on the reference model: with max_tokens=400 and thinking on, the
    reasoning used the whole budget and the answer was an empty string."""
    server = FakeServer(completion("", reasoning="* Product: ... " * 50, finish="length"))
    client, _ = make_client(server)

    with pytest.raises(LLMOutputError) as excinfo:
        client.chat("planner", [])

    message = str(excinfo.value)
    assert "max_tokens=6000" in message
    assert "llm.roles.planner.thinking: false" in message


def test_transient_failures_are_retried_then_succeed() -> None:
    server = FakeServer(
        httpx.ConnectError("refused"),
        200,  # an empty body: a llama.cpp router loading the model
        503,
        completion("ok"),
    )
    client, slept = make_client(server)

    reply = client.chat("reviewer", [])

    assert reply.content == "ok"
    assert len(slept) == 3


def test_transient_failures_give_up_with_what_happened() -> None:
    server = FakeServer(*([503] * 5))
    client, slept = make_client(server)

    with pytest.raises(LLMUnavailable, match="HTTP 503"):
        client.chat("reviewer", [])
    assert len(slept) == 4


def test_a_client_error_is_not_retried() -> None:
    def handler(request):
        return httpx.Response(400, text='{"error": "model not found"}')

    client = LLMClient(LLMConfig(), http=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)

    with pytest.raises(LLMError, match="model not found"):
        client.chat("reviewer", [])


def test_tool_calls_are_parsed_including_bad_arguments() -> None:
    server = FakeServer(
        completion(
            tool_calls=[
                {"id": "a", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "x.py"}'}},
                {"id": "b", "type": "function", "function": {"name": "write_file", "arguments": "{broken"}},
            ],
            finish="tool_calls",
        )
    )
    client, _ = make_client(server)

    reply = client.chat("builder", [], tools=[{"type": "function", "function": {"name": "read_file"}}])

    good, bad = reply.tool_calls
    assert (good.name, good.arguments) == ("read_file", {"path": "x.py"})
    assert bad.arguments is None and bad.raw_arguments == "{broken"
    assert reply.as_assistant_message()["tool_calls"][0]["function"]["arguments"] == '{"path": "x.py"}'


def test_the_api_key_is_sent_but_never_traced(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TELETRAN_TEST_LLM_KEY", "sk-very-secret")
    seen_headers = {}

    def handler(request):
        seen_headers.update(request.headers)
        return httpx.Response(200, json=completion("ok"))

    tracer = Tracer.for_run(tmp_path, "run-1")
    client = LLMClient(
        LLMConfig(api_key_env="TELETRAN_TEST_LLM_KEY"),
        tracer,
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    client.chat("reviewer", [{"role": "user", "content": "hi"}])

    assert seen_headers["authorization"] == "Bearer sk-very-secret"
    assert "sk-very-secret" not in tracer.path.read_text(encoding="utf-8")


def test_trace_records_request_reasoning_and_errors(tmp_path: Path) -> None:
    server = FakeServer(
        completion('{"relevance": 9', reasoning="thinking hard"),
        completion('{"relevance": 3, "reason": "ok"}', reasoning="second try"),
    )
    tracer = Tracer.for_run(tmp_path, "20261129T120000Z-abcd").bind(candidate_id="c1")
    client, _ = make_client(server, tracer)

    client.structured("reviewer", [{"role": "user", "content": "rate c1"}], Verdict)

    events = list(read_trace(tracer.path))
    kinds = [e["kind"] for e in events]
    assert kinds == [LLM_REQUEST, LLM_RESPONSE, LLM_ERROR, LLM_REQUEST, LLM_RESPONSE]
    assert all(e["candidate_id"] == "c1" and e["role"] == "reviewer" for e in events)
    assert events[0]["messages"] == [{"role": "user", "content": "rate c1"}]
    assert events[1]["reasoning"] == "thinking hard"
    assert events[2]["retrying"] is True


def test_traces_are_gitignored_and_findable(tmp_path: Path) -> None:
    first = Tracer.for_run(tmp_path, "20261129T120000Z-aaaa")
    second = Tracer.for_run(tmp_path, "20261129T130000Z-bbbb")
    first.event("note", text="one")
    second.event("note", text="two")

    ignore = (tmp_path / "poc-results" / "traces" / ".gitignore").read_text(encoding="utf-8")
    assert "*" in ignore.splitlines()
    assert find_run(tmp_path, "last") == second.path
    assert find_run(tmp_path, "20261129T12") == first.path
    assert find_run(tmp_path, "20261129T") is None, "an ambiguous prefix finds nothing"


def test_existing_configs_without_an_llm_section_still_load(tmp_path: Path) -> None:
    from teletran.config import load_config

    path = tmp_path / "poc-mas.yaml"
    path.write_text("product_name: Widget\n", encoding="utf-8")

    config = load_config(path)

    assert config.llm.base_url == "http://localhost:8080/v1"
    assert config.llm.for_role("builder").max_steps == 40
