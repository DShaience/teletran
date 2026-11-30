"""The bounded tool loop shared by the tool-using agents (Profiler now, Builder later).

The model is offered a small set of tools; each step it calls some, Teletran runs them
and returns the results, until it calls a finishing tool or a limit is hit. The limits
are what make it safe to leave running on a small model:

- a hard cap on steps;
- nudges, not silence, when the model answers in prose instead of calling a tool;
- a warning when the same call repeats three times in a row (a model stuck in a loop);
- a "finish now" instruction when the conversation nears the context window.

Every call and result goes to the trace.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ..llm import LLMClient, LLMOutputError
from ..trace import ERROR, NOTE, TOOL_CALL, TOOL_RESULT, Tracer, truncate

# What the model sees of one tool result. The trace keeps more.
MAX_RESULT_CHARS_FOR_MODEL = 12_000
MAX_PROSE_NUDGES = 2
REPEAT_LIMIT = 3
FINAL_WARNING_STEPS = 3
# Measured: the reference model lost the thread past ~50k of a 64k window, so warn well before.
CONTEXT_WARNING_SHARE = 0.6


class ToolError(Exception):
    """A refusal the model should see and recover from: str(exc) is shown verbatim."""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any]
    """Returns the text shown to the model, or for a finishing tool, the loop's result."""
    finishes: bool = False

    def spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }


@dataclass
class LoopResult:
    finished: bool
    value: Any = None
    steps: int = 0
    stop_reason: str = ""
    messages: list[dict[str, Any]] = field(default_factory=list)


def run_tool_loop(
    client: LLMClient,
    role: str,
    messages: list[dict[str, Any]],
    tools: list[Tool],
    *,
    max_steps: int,
    tracer: Tracer,
    context_window_tokens: int = 65_536,
) -> LoopResult:
    by_name = {tool.name: tool for tool in tools}
    finishers = [tool.name for tool in tools if tool.finishes]
    specs = [tool.spec() for tool in tools]
    history = list(messages)
    prose_nudges = 0
    recent_calls: list[tuple[str, str]] = []
    warned_context = False
    cutoffs = 0

    finisher_specs = [tool.spec() for tool in tools if tool.finishes]
    for step in range(1, max_steps + 1):
        # Seen live: two of five Investigator runs browsed past the final warning and
        # lost everything they had found. On the last call, finishing is the only option.
        offered = finisher_specs if (step == max_steps and finisher_specs) else specs
        try:
            reply = client.chat(role, history, tools=offered)
        except LLMOutputError as exc:
            # Seen live: deep into a long context, the model reasoned through its whole
            # token budget and never answered. One retry with a firm nudge; a second
            # cut-off ends the loop cleanly instead of losing the run to a crash.
            if cutoffs:
                return LoopResult(False, steps=step, stop_reason=f"the model kept running out of tokens: {exc}",
                                  messages=history)
            cutoffs += 1
            _say(history, tracer, (
                "Your last reply ran out of tokens while reasoning, before any answer. Keep "
                f"your reasoning short and call a tool now; if you have enough, call {' or '.join(finishers)}."
            ))
            continue
        history.append(reply.as_assistant_message())
        # Notes to the model wait until every tool result is in: an assistant message
        # with tool calls must be followed directly by their results, or the chat
        # template rejects (or silently mangles) the history.
        notes: list[str] = []

        prompt_tokens = int(reply.usage.get("prompt_tokens") or 0)
        if not warned_context and prompt_tokens > CONTEXT_WARNING_SHARE * context_window_tokens:
            warned_context = True
            notes.append(
                f"The conversation is close to the context limit ({prompt_tokens} tokens). "
                f"Stop exploring and call {' or '.join(finishers)} now with what you have."
            )
        remaining = max_steps - step
        if remaining == FINAL_WARNING_STEPS:
            notes.append(
                f"You have {remaining} tool calls left. Call {' or '.join(finishers)} now; "
                "anything after the limit is lost."
            )
        if remaining == 1 and finishers:
            notes.append(f"This is your last call. Only {' or '.join(finishers)} is available: submit what you have.")

        if not reply.tool_calls:
            prose_nudges += 1
            if prose_nudges > MAX_PROSE_NUDGES:
                return LoopResult(False, steps=step, stop_reason="the model stopped calling tools", messages=history)
            notes.append(
                "Reply by calling a tool, not with prose. When you have enough, call "
                f"{' or '.join(finishers)}."
            )

        for call in reply.tool_calls:
            tracer.event(TOOL_CALL, role=role, step=step, tool=call.name, arguments=call.arguments,
                         raw_arguments=None if call.arguments is not None else call.raw_arguments)
            tool = by_name.get(call.name)
            finished_value: Any = None
            finished = False
            if tool is None:
                text = f"error: there is no tool named {call.name!r}. Available: {', '.join(by_name)}."
            elif call.arguments is None:
                text = f"error: the arguments were not valid JSON: {call.raw_arguments[:300]}"
            else:
                try:
                    result = tool.handler(call.arguments)
                    if tool.finishes:
                        finished, finished_value = True, result
                        text = "accepted."
                    else:
                        text = str(result)
                except ToolError as exc:
                    text = f"error: {exc}"
                except Exception as exc:  # noqa: BLE001 -- a tool bug is reported, not fatal to the loop.
                    tracer.event(ERROR, role=role, step=step, tool=call.name, error=repr(exc))
                    text = f"error: the tool failed internally: {type(exc).__name__}: {exc}"

            tracer.event(TOOL_RESULT, role=role, step=step, tool=call.name, result=truncate(text))
            history.append({"role": "tool", "tool_call_id": call.id, "content": _clip(text)})

            if finished:
                return LoopResult(True, value=finished_value, steps=step, stop_reason="finished", messages=history)

            recent_calls.append((call.name, call.raw_arguments))
            if len(recent_calls) >= REPEAT_LIMIT and len(set(recent_calls[-REPEAT_LIMIT:])) == 1:
                notes.append(
                    f"You have made the same {call.name} call {REPEAT_LIMIT} times in a row. "
                    "It will return the same result. Do something different, or finish."
                )
                recent_calls.clear()

        if notes:
            _say(history, tracer, "\n\n".join(notes))

    return LoopResult(False, steps=max_steps, stop_reason=f"reached max_steps={max_steps}", messages=history)


def _say(history: list[dict[str, Any]], tracer: Tracer, text: str) -> None:
    tracer.event(NOTE, text=text, to="model")
    history.append({"role": "user", "content": text})


def _clip(text: str) -> str:
    if len(text) <= MAX_RESULT_CHARS_FOR_MODEL:
        return text
    return text[:MAX_RESULT_CHARS_FOR_MODEL] + f"\n[... truncated, {len(text)} characters in total]"


def object_schema(properties: dict[str, Any], required: Optional[list[str]] = None) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required or list(properties)}


def string_list(description: str) -> dict[str, Any]:
    return {"type": "array", "items": {"type": "string"}, "description": description}


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1)
