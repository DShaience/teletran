"""The POC build graph (PRD §14, §15).

    prepare -> model <-> tools -> (approval -> tools | model) -> close

One model call is one node, and the tool calls it asked for are the next, so every
Builder step is a checkpoint: a crash or a restart resumes at the last step, not at
the start. A tool that needs a person sends the build to `approval`, which stores
the request and suspends the thread with interrupt(); `teletran approve` decides,
and the next run resumes it with the decision as that tool's result.

Thread ids are poc:<id>:<build start>, so a POC built again after an abandon starts
clean rather than inheriting the old conversation.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, TypedDict

import yaml
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .. import git_ops, ops, views
from ..agents.builder_tools import BuilderTools, NeedsApproval
from ..agents.loop import ToolError
from ..ledger import list_entries, load_entry
from ..llm import LLMClient, LLMError
from ..llm.client import LLMOutputError
from ..models import LedgerEntry, POCPlan, POCStatus
from ..sandbox.docker import Sandbox, SandboxError, clip
from ..trace import ERROR, NOTE, TOOL_CALL, TOOL_RESULT, TRANSITION, Tracer, truncate

ROLE = "builder"
PROMPT = Path(__file__).parent.parent / "agents" / "prompts" / "builder.md"
STATE_DIR = Path("poc-results") / ".state"
REPEAT_LIMIT = 3
FINAL_WARNING_STEPS = 3
MAX_PROSE_NUDGES = 2
CONTEXT_STOP_SHARE = 0.85
CONTEXT_WINDOW = 65_536
URL = re.compile(r"https?://[^\s<>\"'`]+")
KEEP_FULL_RESULTS = 10
"""Tool results older than the last N are shortened before each call: the build's
early exploration matters less than its context window."""


class BuildState(TypedDict, total=False):
    messages: list[dict]
    step: int
    seconds: float
    pending: list[dict]
    approval: Optional[dict]
    recent: list[str]
    prose: int
    cutoffs: int
    stop: Optional[dict]


def open_checkpointer(repo_root: Path) -> SqliteSaver:
    directory = repo_root / STATE_DIR
    directory.mkdir(parents=True, exist_ok=True)
    ignore = directory / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# LangGraph checkpoints: local execution state, never committed\n*\n", encoding="utf-8")
    return SqliteSaver(sqlite3.connect(str(directory / "checkpoints.sqlite"), check_same_thread=False))


def _first_url(text: str) -> Optional[str]:
    match = URL.search(text or "")
    return match.group(0).rstrip(".,;)") if match else None


def thread_id(entry: LedgerEntry) -> str:
    """One thread per Builder round: a round sent back by the Evaluator starts with a
    fresh context holding the feedback, not the last round's 40 steps."""
    started = entry.build_started_at.strftime("%Y%m%dT%H%M%S") if entry.build_started_at else "unstarted"
    return f"poc:{entry.id}:{started}" + (f":r{entry.eval_round + 1}" if entry.eval_round else "")


def _compact(messages: list[dict]) -> list[dict]:
    tool_indexes = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    old = set(tool_indexes[:-KEEP_FULL_RESULTS])
    return [{**m, "content": clip(m["content"], 400) + "\n[older output shortened]"}
            if i in old and len(m.get("content", "")) > 600 else m for i, m in enumerate(messages)]


def _opening(repo_root: Path, entry: LedgerEntry, plan: POCPlan, prepared: str) -> str:
    profile = json.dumps(views.repo_profile(repo_root), ensure_ascii=False, indent=1)
    plan_text = yaml.safe_dump(plan.model_dump(mode="json", include={
        "hypothesis", "approach", "steps", "success_criteria", "kill_criteria", "dependencies", "budget_minutes"}),
        sort_keys=False, allow_unicode=True)
    opening = (f"# The POC: {entry.title}\n\nSource: {entry.source}\n\n# The plan (fixed; you implement it)\n\n"
               f"{plan_text}\n# Environment\n\n{prepared}\n\n# The repo (a map)\n\n{clip(profile, 8000)}")
    if entry.earlier_attempts and entry.eval_round == 0:
        last = entry.earlier_attempts[-1]
        opening += (f"\n\n# Attempt {last.attempt + 1}: this plan was built before\n\n"
                    f"Attempt {last.attempt} ended {last.status} after {last.rounds} round(s). Its summary:\n"
                    f"<summary>\n{last.summary}\n</summary>\n\nThis attempt starts fresh from the base branch; "
                    f"nothing of the earlier code is here. A person sent it back with this note:\n"
                    f"<note>\n{last.note}\n</note>")
    if entry.rebuild_note:
        opening += (f"\n\n# Round {entry.eval_round + 1}: a person sent the POC back\n\n"
                    f"The last round stopped on a failure outside your control. Your earlier rounds' files "
                    f"are in the worktree. Their note:\n<note>\n{entry.rebuild_note}\n</note>")
    if entry.builder_feedback and entry.evaluations:
        last = entry.evaluations[-1]
        checks = "\n".join(f"- {c.check}: " + ("timed out" if c.timed_out else f"exit {c.exit_code}")
                           + (", expect_output not matched" if c.output_matched is False else "")
                           + f"\n  output ends: {' '.join(c.excerpt[-400:].split())}" for c in last.checks)
        heading = ("## The Evaluator's last judgement" if entry.rebuild_note
                   else f"# Round {entry.eval_round + 1}: the Evaluator sent the POC back")
        opening += (f"\n\n{heading}\n\n"
                    f"Your earlier round's files are in the worktree, committed. The checks, as the Evaluator "
                    f"ran them:\n{checks}\n\nThe Evaluator's feedback:\n<feedback>\n{entry.builder_feedback}\n"
                    f"</feedback>\n\nStart from what is there; don't rebuild it.")
    return opening


@dataclass
class Build:
    """Everything a build's nodes close over. Rebuilt on every run; only the graph
    state is checkpointed."""

    repo_root: Path
    entry_id: str
    worktree: Path
    plan: POCPlan
    client: LLMClient
    tracer: Tracer
    tools: BuilderTools
    max_steps: int
    budget_seconds: float
    commits: bool = True
    """False for a workspace copy (no git): there is no branch to commit to."""
    by_name: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.tool_list = self.tools.tools(lambda args: str(args.get("summary") or ""))
        self.by_name = {tool.name: tool for tool in self.tool_list}

    # ------------------------------------------------------------------ nodes

    def prepare(self, state: BuildState) -> dict:
        if state.get("messages"):
            return {}
        lines = []
        entry = load_entry(self.repo_root, self.entry_id)
        if entry.eval_round and self.commits:
            removed = git_ops.clear_leftovers(self.repo_root, self.worktree)
            if removed:
                lines.append("Removed what the last round left uncommitted (symlinks, or files a crash kept out): "
                             + ", ".join(removed[:20]) + (" ..." if len(removed) > 20 else ""))
        if self.plan.dependencies:
            try:
                lines.append("Plan dependencies: " + self.tools.install(list(self.plan.dependencies)))
            except (ToolError, NeedsApproval) as exc:
                lines.append(f"The plan's dependencies did NOT install: {exc}. Install what you need with "
                             "install_packages, or judge it against the kill criteria.")
        else:
            lines.append("The plan lists no dependencies.")
        lines.append("Python 3.12; installed packages are on PATH from /deps/venv. No GPU, no network.")
        prepared = "\n".join(lines)
        self.tracer.event(TRANSITION, stage="build_prepared", detail=prepared)
        system = PROMPT.read_text(encoding="utf-8").format(
            max_steps=self.max_steps, budget=self.plan.budget_minutes,
            command_timeout=self.tools.config.command_timeout_seconds)
        return {"messages": [{"role": "system", "content": system},
                             {"role": "user", "content": _opening(self.repo_root, entry, self.plan, prepared)}],
                "step": 0, "seconds": 0.0, "pending": [], "approval": None, "recent": [], "prose": 0,
                "cutoffs": 0, "stop": None}

    def model(self, state: BuildState) -> dict:
        step, seconds = state["step"], state["seconds"]
        if step >= self.max_steps:
            return {"stop": {"reason": f"reached max_steps={self.max_steps}", "summary": ""}}
        if seconds >= self.budget_seconds:
            return {"stop": {"reason": f"used the plan's budget of {self.plan.budget_minutes} minutes", "summary": ""}}
        last = step + 1 == self.max_steps
        offered = [self.by_name["finish"].spec()] if last else [t.spec() for t in self.tool_list]
        started = time.monotonic()
        try:
            reply = self.client.chat(ROLE, _compact(state["messages"]), tools=offered)
        except LLMOutputError as exc:
            if state.get("cutoffs"):
                return {"stop": {"reason": f"the model kept running out of tokens: {exc}", "summary": ""}}
            return {"cutoffs": 1, "seconds": seconds + time.monotonic() - started,
                    "messages": state["messages"] + [self._note(
                        "Your last reply ran out of tokens while reasoning. Keep reasoning short and call a tool.")]}
        elapsed = seconds + time.monotonic() - started
        messages = state["messages"] + [reply.as_assistant_message()]
        prompt_tokens = int(reply.usage.get("prompt_tokens") or 0)
        if prompt_tokens > CONTEXT_STOP_SHARE * CONTEXT_WINDOW and not reply.tool_calls:
            return {"messages": messages, "step": step + 1, "seconds": elapsed,
                    "stop": {"reason": f"the context is full ({prompt_tokens} tokens)", "summary": reply.content or ""}}
        if not reply.tool_calls:
            prose = state.get("prose", 0) + 1
            if prose > MAX_PROSE_NUDGES:
                return {"messages": messages, "step": step + 1, "seconds": elapsed,
                        "stop": {"reason": "the model stopped calling tools", "summary": reply.content or ""}}
            return {"messages": messages + [self._note("Reply by calling a tool. When you are done, call finish.")],
                    "step": step + 1, "seconds": elapsed, "prose": prose}
        pending = [{"id": c.id, "name": c.name, "arguments": c.arguments, "raw": c.raw_arguments}
                   for c in reply.tool_calls]
        return {"messages": messages, "step": step + 1, "seconds": elapsed, "pending": pending}

    def tools_node(self, state: BuildState) -> dict:
        started = time.monotonic()
        pending = list(state.get("pending") or [])
        messages = list(state["messages"])
        recent = list(state.get("recent") or [])
        step = state["step"]
        update: dict[str, Any] = {"approval": None, "stop": None}
        used = []
        while pending:
            call = pending.pop(0)
            used.append(call["name"])
            self.tracer.event(TOOL_CALL, role=ROLE, step=step, tool=call["name"], arguments=call["arguments"],
                              raw_arguments=None if call["arguments"] is not None else call["raw"])
            tool = self.by_name.get(call["name"])
            text = ""
            try:
                if tool is None:
                    text = f"error: there is no tool named {call['name']!r}. Available: {', '.join(self.by_name)}."
                elif call["arguments"] is None:
                    text = f"error: the arguments were not valid JSON: {str(call['raw'])[:300]}"
                elif tool.finishes:
                    update["stop"] = {"reason": "finished", "summary": str(tool.handler(call["arguments"]))}
                    text = "accepted."
                else:
                    text = str(tool.handler(call["arguments"]))
            except NeedsApproval as request:
                update["approval"] = {"call": call, "kind": request.kind, "detail": request.detail, "why": request.why}
                break
            except ToolError as exc:
                text = f"error: {exc}"
            except SandboxError:
                raise  # the machinery, not the Builder: needs-attention
            except Exception as exc:  # noqa: BLE001 -- a tool bug is reported to the model, not fatal
                self.tracer.event(ERROR, role=ROLE, step=step, tool=call["name"], error=repr(exc))
                text = f"error: the tool failed internally: {type(exc).__name__}: {exc}"
            self.tracer.event(TOOL_RESULT, role=ROLE, step=step, tool=call["name"], result=truncate(text))
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": clip(text, 12000)})
            if update["stop"]:
                pending = []
                break
            recent = (recent + [call["name"] + ":" + str(call["raw"])])[-REPEAT_LIMIT:]
            if len(recent) == REPEAT_LIMIT and len(set(recent)) == 1:
                update["stop"] = {"reason": f"made the same {call['name']} call {REPEAT_LIMIT} times in a row",
                                  "summary": ""}
                pending = []
                break
        self._commit(step, used)
        if not pending and not update["approval"] and not update["stop"]:
            remaining = self.max_steps - step
            if remaining == FINAL_WARNING_STEPS:
                messages.append(self._note(f"You have {remaining} model calls left. Run the plan's checks and "
                                           "call finish; anything after the limit is lost."))
            elif remaining == 1:
                messages.append(self._note("This is your last call. Only finish is available: say what you have."))
        update.update(messages=messages, pending=pending, recent=recent,
                      seconds=state["seconds"] + time.monotonic() - started)
        return update

    def approval_node(self, state: BuildState) -> dict:
        asked = state["approval"]
        call = asked["call"]
        # Runs again from the top on resume: the request is found by its call id, not made twice.
        request = ops.request_external_action(self.repo_root, self.entry_id, kind=asked["kind"],
                                              detail=asked["detail"], why=asked["why"], call_id=call["id"],
                                              run_id=self.tracer.run_id)
        decision = interrupt({"approval_id": request.id, "kind": request.kind, "detail": request.detail})
        ops.resume_after_approval(self.repo_root, self.entry_id)
        started = time.monotonic()
        if decision.get("approved"):
            try:
                url = _first_url(request.detail)
                if ("download" in request.kind or "fetch" in request.kind) and url:
                    # Seen live: the Builder asked by hand, as "download_file" with the URL in prose.
                    filename = (call["arguments"] or {}).get("filename") if call["name"] == "fetch" else None
                    text = self.tools.fetch({"url": url, "filename": filename}, approved=True)
                elif request.kind == "install":
                    text = self.tools.install(list(call["arguments"].get("names") or []), approved=True)
                else:
                    text = (f"approved ({decision.get('reason') or 'no note'}). Teletran can't yet give the code "
                            "network access while it runs, so plan as if it is unavailable.")
            except ToolError as exc:
                text = f"approved, but it failed: {exc}"
        else:
            text = f"denied: {decision.get('reason')}. Work without it, or judge it against the kill criteria."
        self.tracer.event(TRANSITION, stage="approval_resumed", approval_id=request.id,
                          approved=bool(decision.get("approved")))
        self.tracer.event(TOOL_RESULT, role=ROLE, step=state["step"], tool=call["name"], result=truncate(text))
        self._commit(state["step"], [call["name"]])
        return {"approval": None, "seconds": state["seconds"] + time.monotonic() - started,
                "messages": state["messages"] + [{"role": "tool", "tool_call_id": call["id"], "content": text}]}

    def close(self, state: BuildState) -> dict:
        stop = state.get("stop") or {"reason": "stopped", "summary": ""}
        ops.record_build(self.repo_root, self.entry_id, stop_reason=stop["reason"], summary=stop["summary"],
                         steps=state.get("step", 0), minutes=state.get("seconds", 0) / 60,
                         installed=self.tools.installed)
        self.tracer.event(TRANSITION, stage="build_end", stop_reason=stop["reason"], steps=state.get("step", 0),
                          minutes=round(state.get("seconds", 0) / 60, 1), installed=self.tools.installed)
        return {}

    # ------------------------------------------------------------------ helpers

    def _note(self, text: str) -> dict:
        self.tracer.event(NOTE, text=text, to="model")
        return {"role": "user", "content": text}

    def _commit(self, step: int, used: list[str]) -> None:
        if not self.tools.changed or not self.commits:
            return
        self.tools.changed = False
        sha, left_out = git_ops.commit_poc_step(self.repo_root, self.worktree,
                                                f"Builder step {step}: {', '.join(dict.fromkeys(used))}")
        if sha or left_out:
            self.tracer.event(TRANSITION, stage="poc_commit", step=step, commit=sha, left_out=left_out)

    def graph(self) -> StateGraph:
        def after_model(state):
            return "close" if state.get("stop") else ("tools" if state.get("pending") else "model")

        def after_tools(state):
            return "close" if state.get("stop") else ("approval" if state.get("approval") else "model")

        def after_approval(state):
            return "tools" if state.get("pending") else "model"

        graph = StateGraph(BuildState)
        graph.add_node("prepare", self.prepare)
        graph.add_node("model", self.model)
        graph.add_node("tools", self.tools_node)
        graph.add_node("approval", self.approval_node)
        graph.add_node("close", self.close)
        graph.add_edge(START, "prepare")
        graph.add_edge("prepare", "model")
        graph.add_conditional_edges("model", after_model, ["close", "tools", "model"])
        graph.add_conditional_edges("tools", after_tools, ["close", "approval", "model"])
        graph.add_conditional_edges("approval", after_approval, ["tools", "model"])
        graph.add_edge("close", END)
        return graph


# ------------------------------------------------------------------ the stage


@dataclass
class BuildOutcome:
    candidate_id: str
    state: str
    """built, waiting, unavailable, needs-attention"""
    detail: str


def advance_pocs(
    repo_root: Path,
    client: LLMClient,
    tracer: Tracer,
    *,
    sandbox_factory: Callable[..., Sandbox] = Sandbox,
    tools_factory: Callable[..., BuilderTools] = BuilderTools,
    on_outcome: Optional[Callable[[BuildOutcome], None]] = None,
) -> list[BuildOutcome]:
    """Starts every planned POC, resumes every interrupted one, and resumes every POC
    whose approval has been decided. One at a time: there is one model."""
    config = ops.config_for(repo_root)
    max_steps = config.llm.for_role(ROLE).max_steps or 40
    saver = open_checkpointer(repo_root)
    outcomes = []
    for entry in list_entries(repo_root):
        resume = None
        if entry.status == POCStatus.PLANNED:
            entry = ops.start_build(repo_root, entry.id)
        elif entry.status == POCStatus.AWAITING_APPROVAL:
            asked = ops.list_approvals(repo_root, entry.id)
            latest = asked[-1] if asked else None
            if latest is None or latest.status == "pending":
                outcome = BuildOutcome(entry.id, "waiting", f"waiting for `teletran approve {latest.id}`"
                                       if latest else "awaiting approval, but no request is stored")
                outcomes.append(outcome)
                if on_outcome:
                    on_outcome(outcome)
                continue
            resume = Command(resume={"approved": latest.status == "approved", "reason": latest.reason})
        elif not (entry.status == POCStatus.IN_PROGRESS and entry.built_at is None):
            continue
        outcome = _advance(repo_root, entry, client, tracer, saver, config, max_steps, resume,
                           sandbox_factory, tools_factory)
        outcomes.append(outcome)
        if on_outcome:
            on_outcome(outcome)
    return outcomes


def _advance(repo_root, entry, client, tracer, saver, config, max_steps, resume,
             sandbox_factory, tools_factory) -> BuildOutcome:
    tracer = tracer.bind(role=ROLE, candidate_id=entry.id)
    worktree = Path(entry.isolation_path or "")
    if not entry.isolation_path or not worktree.is_dir():
        ops.mark_needs_attention(repo_root, entry.id, f"the POC's worktree is missing ({entry.isolation_path})")
        return BuildOutcome(entry.id, "needs-attention", "worktree missing")
    plan = ops.load_plan(repo_root, entry)
    sandbox = sandbox_factory(worktree, config.sandbox, name=f"teletran-{entry.id[:40].lower()}-{tracer.run_id[-4:]}"
                              .replace("_", "-").replace(".", "-"))
    tools = tools_factory(worktree, sandbox, config.sandbox)
    build = Build(repo_root, entry.id, worktree, plan, client.with_tracer(tracer), tracer, tools, max_steps,
                  plan.budget_minutes * 60.0, commits=entry.isolation_mode == "branch")
    app = build.graph().compile(checkpointer=saver)
    thread = {"configurable": {"thread_id": thread_id(entry)}}
    try:
        if resume is not None:
            given = resume
        elif app.get_state(thread).next:
            given = None  # a crash or a stop mid-build: carry on from the last step
        else:
            given = {}
        tracer.event(TRANSITION, stage="build_advance", thread=thread_id(entry),
                     mode="resume-approval" if resume is not None else ("resume" if given is None else "start"))
        result = app.invoke(given, thread)
    except LLMError as exc:
        return BuildOutcome(entry.id, "unavailable", f"model unavailable; resumes next run: {exc}")
    except Exception as exc:  # noqa: BLE001 -- a hard failure halts this POC, surfaced, never looped
        tracer.event(ERROR, stage="build", error=repr(exc))
        ops.mark_needs_attention(repo_root, entry.id, f"the build failed: {type(exc).__name__}: {exc}")
        return BuildOutcome(entry.id, "needs-attention", f"{type(exc).__name__}: {exc}")
    finally:
        sandbox.stop()
    if result.get("__interrupt__"):
        asked = result["__interrupt__"][0].value
        return BuildOutcome(entry.id, "waiting", f"asked for a {asked['kind']}: {asked['detail']} "
                                                 f"(`teletran approve {asked['approval_id']}`)")
    stored = load_entry(repo_root, entry.id)
    return BuildOutcome(entry.id, "built", f"{stored.build_stop_reason} after {stored.build_steps} step(s)")
