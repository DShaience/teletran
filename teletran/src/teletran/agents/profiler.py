"""The Profiler (PRD §6, §8.1): reads the repo, interviews the human where the repo
leaves gaps, and drafts the Product Brief through the operations layer.

It never approves anything. Approval is a human action (`teletran brief approve`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .. import brief, ops, views
from ..config import load_config, DEFAULT_CONFIG_FILENAME
from ..llm import LLMClient
from ..trace import TRANSITION, Tracer
from .loop import Tool, ToolError, object_schema, run_tool_loop, string_list
from .repo_tools import RepoReader

ROLE = "profiler"
PROMPT = Path(__file__).parent / "prompts" / "profiler.md"
MAX_QUESTIONS = 6
MAX_PROFILE_CHARS = 12_000

INTERVIEW_INSTRUCTIONS = {
    "adaptive": (
        "Where the repo leaves a real gap (the product's goals, what would count as "
        "impactful, constraints that aren't written down), ask the human with "
        "`ask_human`. Only ask what the repo can't tell you, and at most {max_questions} "
        "questions. Ask once you have read the README and the main docs, before reading "
        "code in depth: the answers tell you which code matters."
    ),
    "always": (
        "After reading, ask the human {max_questions_low} to {max_questions} questions "
        "with `ask_human` about goals, what would count as impactful, and unwritten "
        "constraints, before submitting."
    ),
    "off": "There is no human available to ask. Work from the repo alone.",
}

Asker = Callable[[str], str]


@dataclass
class ProfilerResult:
    draft: Optional[brief.ProductBrief]
    steps: int
    stop_reason: str
    files_read: list[str] = field(default_factory=list)
    questions: list[tuple[str, str]] = field(default_factory=list)


def _system_prompt(interview: str, max_steps: int) -> str:
    instructions = INTERVIEW_INSTRUCTIONS[interview].format(
        max_questions=MAX_QUESTIONS, max_questions_low=2
    )
    return PROMPT.read_text(encoding="utf-8").format(
        interview_instructions=instructions, max_steps=max_steps
    )


def _opening_message(repo_root: Path, prior_interview: Optional[list[tuple[str, str]]] = None) -> str:
    config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
    profile = json.dumps(views.repo_profile(repo_root), ensure_ascii=False, indent=1)
    if len(profile) > MAX_PROFILE_CHARS:
        profile = profile[:MAX_PROFILE_CHARS] + "\n[... repo map truncated]"
    parts = [f"Product name: {config.product_name}"]
    if config.description:
        parts.append(f"Description from config: {config.description}")
    if config.context_docs:
        parts.append("Documents the owner listed as essential reading: " + ", ".join(config.context_docs))
    existing = brief.latest_approved(repo_root)
    if existing:
        parts.append(
            f"A brief (v{existing.brief_version}) was approved before. You are drafting a "
            "revision: check what has changed, and keep what is still true.\n"
            + brief.render_markdown(existing)
        )
    if prior_interview:
        parts.append(
            "You already interviewed the product's owner. Their answers outrank anything the "
            'repo implies; use them, and add "interview" to sources.\n\n'
            + "\n\n".join(f"Q: {q}\nA: {a}" for q, a in prior_interview)
        )
    parts.append("Repo map (where to look, not file contents):\n" + profile)
    return "\n\n".join(parts)


def run_profiler(
    repo_root: Path,
    client: LLMClient,
    tracer: Tracer,
    *,
    ask: Optional[Asker] = None,
    prior_interview: Optional[list[tuple[str, str]]] = None,
) -> ProfilerResult:
    """`ask` answers questions live. With `prior_interview`, the questions were asked
    and answered earlier (by phone, say): the answers are in the opening message and
    recorded verbatim, and the model isn't offered `ask_human` again."""
    config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
    settings = config.llm.for_role(ROLE)
    interview = config.brief.interview if (ask is not None and not prior_interview) else "off"
    max_steps = settings.max_steps or 30
    tracer = tracer.bind(role=ROLE)
    if hasattr(client, "with_tracer"):
        client = client.with_tracer(tracer)
    reader = RepoReader(repo_root)
    transcript: list[tuple[str, str]] = []

    def ask_human(args: dict) -> str:
        question = (args.get("question") or "").strip()
        if not question:
            raise ToolError("a question is required")
        if len(transcript) >= MAX_QUESTIONS:
            raise ToolError(f"the question limit ({MAX_QUESTIONS}) is reached; work with what you have")
        answer = (ask(question) or "").strip() if ask else ""
        answer = answer or "(the human skipped this question)"
        transcript.append((question, answer))
        return answer

    def submit_brief(args: dict) -> brief.ProductBrief:
        sources = [s.strip() for s in args.get("sources") or [] if isinstance(s, str) and s.strip()]
        unread = [s for s in sources if s != "interview" and s.replace("\\", "/") not in reader.files_read]
        if unread:
            raise ToolError(
                "sources must be files you opened with read_file (or 'interview'); not read: "
                + ", ".join(unread)
                + ". Read them, or remove them from sources."
            )
        notes = (args.get("interview_notes") or "").strip()
        if prior_interview:
            verbatim = "\n".join(f"Q: {q}\nA: {a}" for q, a in prior_interview)
            notes = (notes + "\n\nTranscript (answered separately):\n" + verbatim).strip()
        if transcript:
            verbatim = "\n".join(f"Q: {q}\nA: {a}" for q, a in transcript)
            # The human's own words go into the reviewed record verbatim, whatever the
            # model chose to summarise.
            notes = (notes + "\n\nTranscript:\n" + verbatim).strip()
        try:
            return ops.submit_product_brief(
                repo_root,
                what_it_does=args.get("what_it_does", ""),
                current_approach=args.get("current_approach", ""),
                direction=args.get("direction", ""),
                limitations=args.get("limitations", ""),
                constraints=args.get("constraints", ""),
                sources=sources,
                domain_tags=list(args.get("domain_tags") or []),
                exclusions=list(args.get("exclusions") or []),
                known_gaps=list(args.get("known_gaps") or []),
                known_constraints=list(args.get("known_constraints") or []),
                interview_notes=notes,
            )
        except ops.OpsError as exc:
            raise ToolError(str(exc)) from exc

    tools = reader.tools()
    if interview != "off":
        tools.append(Tool(
            "ask_human",
            "Ask the product's owner one question the repo can't answer. Returns their answer.",
            object_schema({"question": {"type": "string"}}),
            ask_human,
        ))
    text = {"type": "string"}
    tools.append(Tool(
        "submit_brief",
        "Submit the Product Brief. Ends your work. Refused, with the reason, if incomplete.",
        object_schema(
            {
                "what_it_does": text,
                "current_approach": text,
                "direction": text,
                "limitations": text,
                "constraints": text,
                "sources": string_list("Files you read, exactly as opened; plus 'interview' if used"),
                "domain_tags": string_list("3-8 specific search phrases for this product's niche"),
                "exclusions": string_list("Terms for work that must never be suggested"),
                "known_gaps": string_list("Specific problems a new technique could fix"),
                "known_constraints": string_list("Short hard constraints"),
                "interview_notes": text,
            },
            required=["what_it_does", "current_approach", "direction", "limitations",
                      "constraints", "sources", "domain_tags"],
        ),
        submit_brief,
        finishes=True,
    ))

    tracer.event(TRANSITION, stage="profiler_start", interview=interview, max_steps=max_steps)
    messages = [
        {"role": "system", "content": _system_prompt(interview, max_steps)},
        {"role": "user", "content": _opening_message(repo_root, prior_interview)},
    ]
    result = run_tool_loop(client, ROLE, messages, tools, max_steps=max_steps, tracer=tracer)
    tracer.event(TRANSITION, stage="profiler_end", finished=result.finished,
                 stop_reason=result.stop_reason, steps=result.steps)
    return ProfilerResult(
        draft=result.value if result.finished else None,
        steps=result.steps,
        stop_reason=result.stop_reason,
        files_read=list(reader.files_read),
        questions=transcript,
    )
