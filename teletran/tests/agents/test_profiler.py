"""Phase 13d: the Profiler and the tool loop, driven by a scripted fake model."""

import json
from pathlib import Path

import pytest

from teletran import brief
from teletran.agents.loop import Tool, ToolError, run_tool_loop
from teletran.agents.profiler import run_profiler
from teletran.agents.repo_tools import RepoReader, resolve_inside
from teletran.config import DEFAULT_CONFIG_FILENAME, LLMConfig
from teletran.llm import LLMReply, ToolCall
from teletran.trace import Tracer, read_trace


class ScriptedModel:
    """Stands in for LLMClient.chat: returns scripted replies and records what it was sent."""

    def __init__(self, *replies: LLMReply):
        self.replies = list(replies)
        self.sent: list[list[dict]] = []
        self.offered: list[list[str]] = []
        self.config = LLMConfig()

    def chat(self, role, messages, *, tools=None, output_schema=None, schema_name="output"):
        self.sent.append([dict(m) for m in messages])
        self.offered.append([t["function"]["name"] for t in tools or []])
        return self.replies.pop(0)


def calls(*pairs) -> LLMReply:
    tool_calls = [
        ToolCall(id=f"c{i}", name=name, arguments=args, raw_arguments=json.dumps(args))
        for i, (name, args) in enumerate(pairs)
    ]
    return LLMReply(content="", reasoning="", tool_calls=tool_calls, finish_reason="tool_calls", model="fake")


def prose(text="I think...") -> LLMReply:
    return LLMReply(content=text, reasoning="", tool_calls=[], finish_reason="stop", model="fake")


BRIEF = {
    "what_it_does": "Detects aneuploidy in microscopy images.",
    "current_approach": "Cellpose segmentation, then a classifier.",
    "direction": "Productising on AWS.",
    "limitations": "Slow on large stacks.",
    "constraints": "Runs in a container on GPU instances.",
    "sources": ["README.md"],
    "domain_tags": ["aneuploidy detection microscopy", "chromosome segmentation"],
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / DEFAULT_CONFIG_FILENAME).write_text(
        "product_name: Aneuploidy CV\nbrief:\n  interview: adaptive\n", encoding="utf-8"
    )
    (tmp_path / "README.md").write_text("# Aneuploidy CV\nDetects aneuploidy.\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "pipeline.py").write_text("import cellpose\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    return tmp_path


def test_profiler_reads_asks_and_drafts(repo: Path) -> None:
    model = ScriptedModel(
        calls(("read_file", {"path": "README.md"}), ("search", {"pattern": "cellpose"})),
        calls(("ask_human", {"question": "Who are the users?"})),
        calls(("submit_brief", {**BRIEF, "sources": ["README.md", "interview"], "interview_notes": "Lab users."})),
    )
    tracer = Tracer.for_run(repo, "run-1")
    asked = []

    result = run_profiler(repo, model, tracer, ask=lambda q: asked.append(q) or "Cytogenetics labs")

    assert result.draft is not None and result.draft.status == "draft"
    assert asked == ["Who are the users?"]
    assert "Q: Who are the users?\nA: Cytogenetics labs" in result.draft.interview_notes
    assert brief.current_draft(repo).brief_version == 1
    # The search result reached the model as a tool message right after its call.
    second_request = model.sent[1]
    tool_messages = [m for m in second_request if m["role"] == "tool"]
    assert "src/pipeline.py:1: import cellpose" in tool_messages[1]["content"]
    kinds = [e["kind"] for e in read_trace(tracer.path)]
    assert kinds.count("tool_call") == 4 and kinds.count("tool_result") == 4


def test_sources_must_be_files_actually_read(repo: Path) -> None:
    model = ScriptedModel(
        calls(("submit_brief", {**BRIEF, "sources": ["docs/roadmap.md"]})),
        calls(("read_file", {"path": "README.md"})),
        calls(("submit_brief", BRIEF)),
    )

    result = run_profiler(repo, model, Tracer.disabled(), ask=None)

    assert result.draft is not None
    refusal = [m for m in model.sent[1] if m["role"] == "tool"][0]["content"]
    assert "not read: docs/roadmap.md" in refusal


def test_an_incomplete_brief_is_refused_with_the_reason(repo: Path) -> None:
    model = ScriptedModel(
        calls(("read_file", {"path": "README.md"})),
        calls(("submit_brief", {**BRIEF, "domain_tags": []})),
        calls(("submit_brief", BRIEF)),
    )

    result = run_profiler(repo, model, Tracer.disabled(), ask=None)

    assert result.draft is not None
    refusal = [m for m in model.sent[2] if m["role"] == "tool"][-1]["content"]
    assert refusal.startswith("error: the brief is incomplete") and "domain_tags" in refusal


def test_no_interview_means_no_ask_tool(repo: Path) -> None:
    model = ScriptedModel(
        calls(("ask_human", {"question": "Anything?"})),
        calls(("read_file", {"path": "README.md"})),
        calls(("submit_brief", BRIEF)),
    )

    result = run_profiler(repo, model, Tracer.disabled(), ask=None)

    assert result.draft is not None
    first_result = [m for m in model.sent[1] if m["role"] == "tool"][0]["content"]
    assert "no tool named 'ask_human'" in first_result


def test_secrets_and_escapes_are_refused(repo: Path) -> None:
    reader = RepoReader(repo)
    with pytest.raises(ToolError, match="secrets"):
        reader.read_file({"path": ".env"})
    with pytest.raises(ToolError, match="outside the repo"):
        resolve_inside(repo, "../elsewhere.txt")
    with pytest.raises(ToolError, match="absolute"):
        resolve_inside(repo, "C:/Windows/win.ini")
    with pytest.raises(ToolError, match=".git"):
        resolve_inside(repo, ".git/config")
    assert ".env" not in reader.search({"pattern": "SECRET"})


def test_loop_stops_after_repeated_prose(repo: Path) -> None:
    model = ScriptedModel(prose(), prose(), prose())
    finish = Tool("done", "finish", {"type": "object", "properties": {}}, lambda a: "x", finishes=True)

    result = run_tool_loop(model, "profiler", [], [finish], max_steps=10, tracer=Tracer.disabled())

    assert not result.finished and "stopped calling tools" in result.stop_reason
    assert "Reply by calling a tool" in model.sent[1][-1]["content"]


def test_the_last_call_can_only_finish(repo: Path) -> None:
    """Seen live: two of five Investigator runs browsed past the final warning and
    lost everything they had found."""
    echo = Tool("echo", "echo", {"type": "object", "properties": {}}, lambda a: "same")
    done = Tool("done", "d", {"type": "object", "properties": {}}, lambda a: "kept", finishes=True)
    model = ScriptedModel(calls(("echo", {})), calls(("echo", {})), calls(("done", {})))

    result = run_tool_loop(model, "profiler", [], [echo, done], max_steps=3, tracer=Tracer.disabled())

    assert model.offered == [["echo", "done"], ["echo", "done"], ["done"]]
    assert result.finished and result.value == "kept"


def test_loop_notes_never_split_a_tool_call_from_its_result(repo: Path) -> None:
    """A note to the model (here, the final-steps warning) must come after the tool
    results, never between an assistant tool call and its result."""
    echo = Tool("echo", "echo", {"type": "object", "properties": {}}, lambda a: "same")
    model = ScriptedModel(*[calls(("echo", {}))] * 4)

    result = run_tool_loop(model, "profiler", [], [echo, Tool("done", "d", {}, lambda a: 1, finishes=True)],
                           max_steps=4, tracer=Tracer.disabled())

    assert not result.finished and "max_steps=4" in result.stop_reason
    for index, message in enumerate(result.messages):
        if message.get("tool_calls"):
            assert result.messages[index + 1]["role"] == "tool"
    notes = [m["content"] for m in result.messages if m["role"] == "user"]
    assert any("3 tool calls left" in n for n in notes)
    assert any("same echo call 3 times" in n for n in notes)


def test_answers_given_earlier_are_in_context_and_recorded_verbatim(repo: Path) -> None:
    """The phone flow: questions collected in one run, answered later, used in the next."""
    model = ScriptedModel(
        calls(("read_file", {"path": "README.md"})),
        calls(("submit_brief", {**BRIEF, "sources": ["README.md", "interview"]})),
    )
    answered = [("Who are the users?", "Cytogenetics labs")]

    result = run_profiler(repo, model, Tracer.disabled(), ask=lambda q: "live", prior_interview=answered)

    assert "Q: Who are the users?\nA: Cytogenetics labs" in model.sent[0][1]["content"]
    assert "Q: Who are the users?\nA: Cytogenetics labs" in result.draft.interview_notes
    assert result.questions == [], "ask_human is not offered once the interview is done"


def test_a_reply_cut_off_by_thinking_is_retried_once_then_ends_cleanly(repo: Path) -> None:
    """Seen live: deep into a long context the model reasoned through its whole budget."""
    from teletran.llm import LLMOutputError

    class CutsOff(ScriptedModel):
        def chat(self, role, messages, **kwargs):
            self.sent.append(list(messages))
            raise LLMOutputError("cut off at max_tokens")

    model = CutsOff()
    done = Tool("done", "d", {"type": "object", "properties": {}}, lambda a: 1, finishes=True)

    result = run_tool_loop(model, "profiler", [], [done], max_steps=10, tracer=Tracer.disabled())

    assert not result.finished and "running out of tokens" in result.stop_reason
    assert len(model.sent) == 2 and "ran out of tokens" in model.sent[1][-1]["content"]


def test_rereading_the_same_chunk_returns_a_pointer_not_the_file(repo: Path) -> None:
    reader = RepoReader(repo)

    first = reader.read_file({"path": "README.md"})
    second = reader.read_file({"path": "README.md"})

    assert "Detects aneuploidy" in first
    assert "already in this conversation" in second and "Detects aneuploidy" not in second
