"""Product config (poc-mas.yaml) loading and saving. See MultiPOCAgent.prd §12.1."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field

from .models import CURRENT_SCHEMA_VERSION, ensure_schema_version_supported
from .rubric import SCORE_MAX, SCORE_MIN

DEFAULT_CONFIG_FILENAME = "poc-mas.yaml"

DEFAULT_RUBRIC_WEIGHTS = {
    "relevance": 1.0,
    "impact": 1.5,
    "feasibility": 1.0,
    "time_to_signal": 1.0,
}


class SourceConfig(BaseModel):
    """Per-source override, including credential indirection (PRD §18 — no secrets in config)."""

    enabled: bool = True
    """Lets a brief switch a whole venue off for this product. A disabled source still
    appears in the sources table with its reason, so a blind spot can't form silently."""
    token_env: Optional[str] = None
    repo: Optional[str] = None
    """GitHub 'owner/name' -- used by the repo_issues source to know which repo to watch."""
    min_stars: Optional[int] = None
    """GitHub only. Overrides the default traction floor; 0 disables it. A narrow field
    has no 25-star repos, so the default starves exactly the products Teletran is for."""
    recency_days: Optional[int] = None
    """How far back a source looks for new work."""
    min_summary_chars: Optional[int] = None
    """Drop candidates whose summary is shorter than this. Off by default, because the
    right threshold differs by venue: a GitHub repo with no description can't be scored
    at all, while a paper's title is informative even when its abstract is missing.
    Candidates with no summary are always *counted* and reported, filtered only on
    request -- a silent drop is how a promising early-stage project disappears."""
    max_results: Optional[int] = None
    """Cap on candidates per run. The first run against a fresh ledger backfills a whole
    window and can return a hundred candidates across all sources; later runs only see
    the delta, because dedup drops what's already there. Lower this if triage is the
    bottleneck."""


class BriefConfig(BaseModel):
    interview: Literal["adaptive", "always", "off"] = "adaptive"
    """Whether the Profiler interviews the human while drafting the Product Brief: only
    where the repo leaves gaps, always, or never (PRD §8.1)."""


AGENT_ROLES = ("profiler", "reviewer", "investigator", "critic", "planner", "builder", "evaluator")


class RoleConfig(BaseModel):
    """Per-role LLM overrides (PRD §17). Anything left unset falls back to LLMConfig."""

    model: Optional[str] = None
    base_url: Optional[str] = None
    thinking: Optional[bool] = None
    """Gemma-style reasoning before the answer. It counts against max_tokens: with too
    small a budget the model thinks until the limit and returns no answer at all."""
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None
    max_steps: Optional[int] = None
    """Tool-loop roles only (Profiler, Builder): a hard cap on tool calls per run."""


# Defaults per role, chosen from measurements on the reference model (PRD §17): a
# small scoring call took ~1 s without thinking and ~13 s with it.
DEFAULT_ROLES: dict[str, dict] = {
    "profiler": {"thinking": True, "max_tokens": 8000, "max_steps": 30},
    "reviewer": {"thinking": False, "max_tokens": 2500},
    "investigator": {"thinking": True, "max_tokens": 6000, "max_steps": 12},
    # Measured: 6000 ran out mid-reasoning over a ~9k-token ranking.
    "critic": {"thinking": True, "max_tokens": 16000},
    "planner": {"thinking": True, "max_tokens": 6000, "max_steps": 10},
    "builder": {"thinking": True, "max_tokens": 8000, "max_steps": 40},
    "evaluator": {"thinking": True, "max_tokens": 4000},
}


@dataclass(frozen=True)
class ResolvedRole:
    role: str
    model: str
    base_url: str
    thinking: bool
    max_tokens: int
    temperature: Optional[float]
    max_steps: Optional[int]


class LLMConfig(BaseModel):
    """The OpenAI-compatible endpoint every agent calls (PRD §17)."""

    base_url: str = "http://localhost:8080/v1"
    api_key_env: Optional[str] = None
    """Name of the environment variable holding a key, never the key itself. llama.cpp
    needs none."""
    model: str = "teletran-gemma26"
    timeout_seconds: float = 300.0
    thinking_control: Literal["chat_template_kwargs", "none"] = "chat_template_kwargs"
    """How the per-role thinking flag is sent. llama.cpp reads chat_template_kwargs;
    set "none" for a hosted API that rejects unknown request fields."""
    roles: dict[str, RoleConfig] = Field(default_factory=dict)

    def for_role(self, role: str) -> ResolvedRole:
        defaults = DEFAULT_ROLES.get(role, {})
        override = self.roles.get(role, RoleConfig())

        def pick(name: str, fallback=None):
            value = getattr(override, name)
            return value if value is not None else defaults.get(name, fallback)

        return ResolvedRole(
            role=role,
            model=override.model or self.model,
            base_url=(override.base_url or self.base_url).rstrip("/"),
            thinking=bool(pick("thinking", False)),
            max_tokens=int(pick("max_tokens", 2000)),
            temperature=pick("temperature"),
            max_steps=pick("max_steps"),
        )


DEFAULT_FETCH_DOMAINS = [
    # Hosts whose request logs an attacker can't read: a URL is an outbound message,
    # and a steered model could hide repo contents in one (PRD §14.3).
    "huggingface.co", "hf.co",  # hf.co: Hugging Face's CDN, where its file links redirect
    "github.com", "objects.githubusercontent.com", "raw.githubusercontent.com",
    "zenodo.org", "figshare.com", "arxiv.org",
]


class SandboxConfig(BaseModel):
    """The Builder's container and the repo-blind install container (PRD §14)."""

    image: str = "python:3.12-slim"
    memory: str = "4g"
    cpus: float = 2.0
    pids: int = 256
    command_timeout_seconds: int = Field(300, ge=5)
    install_timeout_seconds: int = Field(1800, ge=60)
    packages: Literal["auto", "ask"] = "auto"
    """auto: PyPI packages install without asking, after the existence and age check."""
    min_package_age_days: int = Field(30, ge=0)
    """Refuse a package whose first release is newer than this: slopsquatting."""
    pip_extra_index_urls: list[str] = Field(default_factory=lambda: ["https://download.pytorch.org/whl/cpu"])
    """The sandbox has no GPU; without the CPU index, torch pulls ~3 GB of CUDA wheels."""
    fetch_domains: list[str] = Field(default_factory=lambda: list(DEFAULT_FETCH_DOMAINS))
    max_download_mb: int = Field(2048, ge=1)
    output_chars: int = Field(6000, ge=500)
    """How much of a command's output the Builder is shown: the head and the tail."""


class ReviewConfig(BaseModel):
    """The Investigator and Critic stage after scoring (PRD §9.3)."""

    critic_rounds: int = Field(1, ge=0, le=5)
    """Critic <-> Investigator rounds. A round with no significant objection and no
    evidence request ends the loop early. 0 turns the stage off."""
    critic_top_n: int = Field(5, ge=1, le=20)
    """How much of the ranking is investigated and challenged."""
    drill_down_per_candidate: int = Field(3, ge=0, le=5)


class AutonomyConfig(BaseModel):
    """What Teletran may build without asking (PRD §8). Selection is code, not a model
    decision; these caps are what stops a generous Reviewer becoming a build queue."""

    enabled: bool = True
    """The kill switch: false makes `teletran run` stop after review. `teletran pause`
    sets it."""
    build_threshold: float = Field(3.5, ge=SCORE_MIN, le=SCORE_MAX)
    """Minimum weighted *average* on the 1-5 scale (weighted_total / sum of weights),
    so it means the same thing whatever the weights are."""
    max_builds_per_cycle: int = Field(1, ge=0)
    max_active_pocs: int = Field(2, ge=0)
    """Counts every live POC: greenlit, planned, in progress, awaiting approval, and
    needs-attention, so failures that nobody looks at stop new builds."""
    max_eval_rounds: int = Field(2, ge=0)


class ProductConfig(BaseModel):
    """The structured half of product config; context_docs carries the narrative half (PRD §12.1)."""

    schema_version: int = CURRENT_SCHEMA_VERSION
    product_name: str
    description: str = ""
    domain_tags: list[str] = Field(default_factory=list)
    repo_location: str = "."
    base_branch: str = "main"
    known_constraints: list[str] = Field(default_factory=list)
    known_gaps: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    context_docs: list[str] = Field(default_factory=list)
    rubric_weights: dict[str, float] = Field(
        default_factory=lambda: dict(DEFAULT_RUBRIC_WEIGHTS)
    )
    sources: dict[str, SourceConfig] = Field(default_factory=dict)
    builder_budget_minutes: int = 60
    """The most a plan may budget. The orchestrator enforces the plan's own budget,
    counting the Builder's working time, not time spent waiting for an approval."""
    relevance_threshold: float = Field(3.0, ge=SCORE_MIN, le=SCORE_MAX)
    """Minimum relevance for a scored candidate to enter the ranked table; below it the
    candidate goes to the watch list (PRD §9). A weighted sum alone lets high
    feasibility carry an irrelevant candidate up the table."""
    brief: BriefConfig = Field(default_factory=BriefConfig)
    review: ReviewConfig = Field(default_factory=ReviewConfig)
    autonomy: AutonomyConfig = Field(default_factory=AutonomyConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)


def load_config(path: Path) -> ProductConfig:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    ensure_schema_version_supported(data.get("schema_version", CURRENT_SCHEMA_VERSION), str(path))
    return ProductConfig.model_validate(data)


def save_config(config: ProductConfig, path: Path) -> None:
    path.write_text(
        yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False),
        encoding="utf-8",
    )


BRIEF_CONFIG_FIELDS = ("domain_tags", "exclusions", "known_gaps", "known_constraints")


def apply_brief_fields(path: Path, values: dict[str, list[str]]) -> dict[str, dict[str, list[str]]]:
    """Writes an approved brief's fields into poc-mas.yaml in place, leaving comments,
    ordering and every other field untouched (PRD §8.1). Returns a before/after diff
    per field."""
    # Imported here so an editable install that predates this dependency fails only at
    # approval, with a clear error, rather than on every config load.
    from ruamel.yaml import YAML

    original = path.read_bytes().decode("utf-8")  # read_text would normalise CRLF away
    round_trip = YAML()
    data = round_trip.load(original)
    diff = {}
    for field in BRIEF_CONFIG_FIELDS:
        after = list(values.get(field, []))
        diff[field] = {"before": list(data.get(field) or []), "after": after}
        data[field] = after
    newline = "\r\n" if "\r\n" in original else "\n"
    with path.open("w", encoding="utf-8", newline=newline) as handle:
        round_trip.dump(data, handle)
    return diff


def set_autonomy_enabled(path: Path, enabled: bool) -> bool:
    """`teletran pause` / `resume`: flips autonomy.enabled in poc-mas.yaml in place,
    leaving comments and every other field as the person wrote them. Returns the
    previous value."""
    from ruamel.yaml import YAML

    original = path.read_bytes().decode("utf-8")
    round_trip = YAML()
    data = round_trip.load(original) or {}
    if data.get("autonomy") is None:
        data["autonomy"] = {}
    before = bool(data["autonomy"].get("enabled", True))
    data["autonomy"]["enabled"] = enabled
    newline = "\r\n" if "\r\n" in original else "\n"
    with path.open("w", encoding="utf-8", newline=newline) as handle:
        round_trip.dump(data, handle)
    return before
