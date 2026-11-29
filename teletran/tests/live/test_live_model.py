"""Against the real model at llm.base_url. Skipped by default; run with `pytest -m llm`
after changing a model, a prompt or a llama.cpp build. They check shape, not content:
a model's opinion isn't something a test can assert."""

from pathlib import Path

import pytest

from helpers import approve_minimal_brief, config, entry
from teletran.agents.reviewer import review_pending
from teletran.config import LLMConfig
from teletran.llm import LLMClient
from teletran.trace import Tracer

pytestmark = pytest.mark.llm


@pytest.fixture(scope="module")
def client() -> LLMClient:
    client = LLMClient(LLMConfig())
    try:
        models = client.list_models()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no model server: {exc}")
    if LLMConfig().model not in models:
        pytest.skip(f"{LLMConfig().model} isn't served")
    return client


def test_the_reviewer_produces_a_valid_decision_from_the_real_model(tmp_path: Path, client: LLMClient) -> None:
    config(tmp_path)
    approve_minimal_brief(tmp_path)
    entry(tmp_path, "c1", title="Fast CPU inference for small object detectors",
          summary="A quantised detector that runs at 30 fps on a laptop CPU.", source="https://example.org/x")

    result = review_pending(tmp_path, client, Tracer.for_run(tmp_path))

    assert [o.action for o in result.outcomes][0] in ("scored", "watching", "dismissed")


def test_the_real_model_calls_a_tool_with_valid_arguments(client: LLMClient) -> None:
    tool = {"type": "function", "function": {
        "name": "read_file", "description": "Read a file.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    }}

    reply = client.chat("builder", [{"role": "user", "content": "Read src/app.py."}], tools=[tool])

    assert reply.tool_calls and reply.tool_calls[0].arguments == {"path": "src/app.py"}
