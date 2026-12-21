"""A small client for OpenAI-compatible chat completions (PRD §17).

Deliberately thin. No vendor SDK and no framework wrapper sits between an agent and the
endpoint, so the request recorded in the trace is byte for byte the request sent. What
it adds over a bare POST is only what every agent would otherwise re-implement:

- **Structured output.** `structured()` sends a Pydantic model's JSON schema as
  `response_format`, which llama.cpp compiles into a grammar, then validates the reply
  against the same model. One retry with the validation error appended; a second
  failure raises.
- **Thinking per role.** Sent as `chat_template_kwargs.enable_thinking`. Thinking
  tokens count against `max_tokens`, so a reply cut off with no answer gets an error
  that says so, instead of an empty string.
- **Transient retries.** Connection errors, timeouts, 429/5xx, and the empty body a
  llama.cpp router returns while it is still loading a model.
- **Tracing.** Every request, response and failure is written to the run's trace,
  reasoning included. The API key travels in a header and is never traced.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ..config import LLMConfig, ResolvedRole
from ..trace import LLM_ERROR, LLM_REQUEST, LLM_RESPONSE, Tracer

T = TypeVar("T", bound=BaseModel)

TRANSIENT_STATUS = {408, 425, 429, 500, 502, 503, 504}
# Seconds between attempts. Generous at the start because a router loading a 20 GB
# model from disk took ~15 s on the reference machine, and answers with an empty body
# until it has finished.
RETRY_DELAYS = (3.0, 8.0, 20.0, 30.0)


class LLMError(Exception):
    """The endpoint refused or failed in a way retrying won't fix."""


class LLMUnavailable(LLMError):
    """Transient failures persisted through every retry: the server is down, or still
    loading, or overloaded."""


class LLMOutputError(LLMError):
    """The model answered, but not usably: invalid JSON, a schema violation after the
    retry, or a reply cut off by max_tokens."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Optional[dict[str, Any]]
    """None when the model produced arguments that aren't valid JSON; `raw_arguments`
    then holds what it sent, so the caller can tell the model exactly what was wrong."""
    raw_arguments: str

    def as_message_part(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.raw_arguments},
        }


@dataclass
class LLMReply:
    content: str
    reasoning: str
    tool_calls: list[ToolCall]
    finish_reason: Optional[str]
    model: str
    usage: dict[str, Any] = field(default_factory=dict)
    timings: dict[str, Any] = field(default_factory=dict)
    elapsed_seconds: float = 0.0

    def as_assistant_message(self) -> dict[str, Any]:
        """The reply as the next request's history entry. Reasoning is left out: it is
        the model's scratch work, and feeding it back wastes the context window."""
        message: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            message["tool_calls"] = [call.as_message_part() for call in self.tool_calls]
        return message


def schema_for(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema.pop("title", None)
    return schema


class LLMClient:
    def __init__(
        self,
        config: LLMConfig,
        tracer: Optional[Tracer] = None,
        *,
        http: Optional[httpx.Client] = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.tracer = tracer or Tracer.disabled()
        self._http = http or httpx.Client(timeout=config.timeout_seconds)
        self._sleep = sleep
        self._headers = {"Content-Type": "application/json"}
        if config.api_key_env:
            key = os.environ.get(config.api_key_env, "").strip()
            if key:
                self._headers["Authorization"] = f"Bearer {key}"

    # ------------------------------------------------------------------ public

    def with_tracer(self, tracer: Tracer) -> "LLMClient":
        """The same client and connection, tracing with extra context (a candidate id),
        so `teletran trace --candidate` finds the model calls made about it."""
        clone = object.__new__(LLMClient)
        clone.__dict__.update(self.__dict__)
        clone.tracer = tracer
        return clone

    def list_models(self, base_url: Optional[str] = None) -> list[str]:
        url = f"{(base_url or self.config.base_url).rstrip('/')}/models"
        response = self._send(lambda: self._http.get(url, headers=self._headers), what="list models")
        return [item.get("id", "") for item in response.get("data", [])]

    def chat(
        self,
        role: str,
        messages: list[dict[str, Any]],
        *,
        tools: Optional[list[dict[str, Any]]] = None,
        output_schema: Optional[dict[str, Any]] = None,
        schema_name: str = "output",
    ) -> LLMReply:
        settings = self.config.for_role(role)
        body: dict[str, Any] = {
            "model": settings.model,
            "messages": messages,
            "max_tokens": settings.max_tokens,
        }
        if settings.temperature is not None:
            body["temperature"] = settings.temperature
        if self.config.thinking_control == "chat_template_kwargs":
            body["chat_template_kwargs"] = {"enable_thinking": settings.thinking}
        if tools:
            body["tools"] = tools
        if output_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": output_schema},
            }

        self.tracer.event(
            LLM_REQUEST,
            role=role,
            model=settings.model,
            base_url=settings.base_url,
            thinking=settings.thinking,
            max_tokens=settings.max_tokens,
            messages=messages,
            tools=[t.get("function", {}).get("name") for t in tools] if tools else None,
            schema_name=schema_name if output_schema is not None else None,
        )

        started = time.monotonic()
        url = f"{settings.base_url}/chat/completions"
        try:
            raw = self._send(
                lambda: self._http.post(url, headers=self._headers, json=body), what=f"{role} chat"
            )
        except LLMError as exc:
            self.tracer.event(LLM_ERROR, role=role, error=str(exc), error_type=type(exc).__name__)
            raise
        reply = self._parse_reply(raw, settings, time.monotonic() - started)

        self.tracer.event(
            LLM_RESPONSE,
            role=role,
            model=reply.model,
            content=reply.content,
            reasoning=reply.reasoning,
            tool_calls=[
                {"id": c.id, "name": c.name, "arguments": c.arguments, "raw_arguments": c.raw_arguments}
                for c in reply.tool_calls
            ],
            finish_reason=reply.finish_reason,
            usage=reply.usage,
            timings=reply.timings,
            elapsed_seconds=round(reply.elapsed_seconds, 3),
        )

        if reply.finish_reason == "length" and not reply.content.strip() and not reply.tool_calls:
            error = LLMOutputError(
                f"the {role} reply was cut off at max_tokens={settings.max_tokens} before any "
                f"answer (reasoning used {len(reply.reasoning)} characters). Raise "
                f"llm.roles.{role}.max_tokens, or set llm.roles.{role}.thinking: false."
            )
            self.tracer.event(LLM_ERROR, role=role, error=str(error), error_type="LLMOutputError")
            raise error
        return reply

    def structured(
        self,
        role: str,
        messages: list[dict[str, Any]],
        output_model: type[T],
    ) -> tuple[T, LLMReply]:
        """A schema-constrained call, parsed and validated. One retry with the error."""
        schema = schema_for(output_model)
        name = output_model.__name__
        history = list(messages)
        last_error = ""
        for attempt in (1, 2):
            reply = self.chat(role, history, output_schema=schema, schema_name=name)
            try:
                return output_model.model_validate_json(reply.content), reply
            except ValidationError as exc:
                last_error = _describe_validation_error(exc)
            if attempt == 1:
                self.tracer.event(LLM_ERROR, role=role, error=last_error, error_type="invalid_output", retrying=True)
                history = history + [
                    reply.as_assistant_message(),
                    {
                        "role": "user",
                        "content": (
                            f"That reply did not match the required {name} format: {last_error}. "
                            "Reply again with only the corrected JSON object."
                        ),
                    },
                ]
        error = LLMOutputError(f"the {role} returned invalid {name} output twice: {last_error}")
        self.tracer.event(LLM_ERROR, role=role, error=str(error), error_type="LLMOutputError")
        raise error

    # ------------------------------------------------------------------ internals

    def _send(self, request: Callable[[], httpx.Response], what: str) -> dict[str, Any]:
        problems: list[str] = []
        for attempt in range(len(RETRY_DELAYS) + 1):
            if attempt:
                self._sleep(RETRY_DELAYS[attempt - 1])
            try:
                response = request()
            except httpx.TransportError as exc:
                problems.append(f"{type(exc).__name__}: {exc}")
                continue
            if response.status_code in TRANSIENT_STATUS:
                problems.append(f"HTTP {response.status_code}")
                continue
            if response.status_code >= 400:
                raise LLMError(
                    f"{what} failed: HTTP {response.status_code}: {response.text[:500]}"
                )
            if not response.content.strip():
                problems.append("empty response (a llama.cpp router answers this way while loading a model)")
                continue
            try:
                return response.json()
            except json.JSONDecodeError:
                problems.append(f"non-JSON response: {response.text[:200]!r}")
                continue
        raise LLMUnavailable(
            f"{what} failed after {len(problems)} attempt(s): " + "; ".join(problems[-3:])
        )

    @staticmethod
    def _parse_reply(raw: dict[str, Any], settings: ResolvedRole, elapsed: float) -> LLMReply:
        try:
            choice = raw["choices"][0]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"malformed completion, no choices: {str(raw)[:300]}") from exc
        message = choice.get("message") or {}
        calls = []
        for index, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function") or {}
            raw_arguments = function.get("arguments") or "{}"
            if isinstance(raw_arguments, dict):  # some servers send an object
                arguments: Optional[dict[str, Any]] = raw_arguments
                raw_arguments = json.dumps(raw_arguments)
            else:
                try:
                    parsed = json.loads(raw_arguments)
                    arguments = parsed if isinstance(parsed, dict) else None
                except json.JSONDecodeError:
                    arguments = None
            calls.append(
                ToolCall(
                    id=call.get("id") or f"call_{index}",
                    name=function.get("name", ""),
                    arguments=arguments,
                    raw_arguments=raw_arguments,
                )
            )
        return LLMReply(
            content=message.get("content") or "",
            reasoning=message.get("reasoning_content") or "",
            tool_calls=calls,
            finish_reason=choice.get("finish_reason"),
            model=raw.get("model", settings.model),
            usage=raw.get("usage") or {},
            timings=raw.get("timings") or {},
            elapsed_seconds=elapsed,
        )


def _describe_validation_error(exc: ValidationError) -> str:
    parts = []
    for error in exc.errors()[:5]:
        location = ".".join(str(item) for item in error.get("loc", ())) or "(root)"
        parts.append(f"{location}: {error.get('msg')}")
    return "; ".join(parts)
