"""The Product Brief: the explicit, human-verified understanding of the product that
every score is grounded in (PRD §8.1, §12.6).

Each version is stored as its own file under poc-results/briefs/ rather than relying
on git history, so version history still works when git is disabled (PRD §13.2).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field

from .models import CURRENT_SCHEMA_VERSION, LedgerEntry, ensure_schema_version_supported

BRIEFS_DIR = Path("poc-results") / "briefs"
RENDERED_BRIEF = Path("poc-results") / "product-brief.md"

SECTION_TITLES = {
    "what_it_does": "What the product does",
    "current_approach": "Current approach",
    "direction": "Where it's heading",
    "limitations": "Known limitations",
    "constraints": "Constraints",
}


class BriefValidationError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class ProposedConfig(BaseModel):
    domain_tags: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    known_gaps: list[str] = Field(default_factory=list)
    known_constraints: list[str] = Field(default_factory=list)


class ProductBrief(BaseModel):
    schema_version: int = CURRENT_SCHEMA_VERSION
    brief_version: int
    status: Literal["draft", "approved"]
    what_it_does: str
    current_approach: str
    direction: str
    limitations: str
    constraints: str
    interview_notes: str = ""
    sources: list[str] = Field(default_factory=list)
    proposed_config: ProposedConfig
    created_at: datetime
    approved_at: Optional[datetime] = None
    approval_notes: str = ""
    derived_from_commit: Optional[str] = None


def list_briefs(repo_root: Path) -> list[ProductBrief]:
    directory = repo_root / BRIEFS_DIR
    if not directory.is_dir():
        return []
    briefs = []
    for path in directory.glob("v*.yaml"):
        if not re.fullmatch(r"v\d+\.yaml", path.name):
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        ensure_schema_version_supported(data.get("schema_version", CURRENT_SCHEMA_VERSION), str(path))
        briefs.append(ProductBrief.model_validate(data))
    return sorted(briefs, key=lambda brief: brief.brief_version)


def latest_approved(repo_root: Path) -> ProductBrief | None:
    approved = [brief for brief in list_briefs(repo_root) if brief.status == "approved"]
    return approved[-1] if approved else None


def current_draft(repo_root: Path) -> ProductBrief | None:
    briefs = list_briefs(repo_root)
    return briefs[-1] if briefs and briefs[-1].status == "draft" else None


def is_stale(entry: LedgerEntry, current_brief_version: int | None) -> bool:
    """A score is stale when a newer brief has been approved since it was made, or when
    it predates the Product Brief entirely (PRD §8.1)."""
    if current_brief_version is None or not entry.score_history:
        return False
    scored_against = entry.score_history[-1].brief_version
    return scored_against is None or scored_against < current_brief_version


def save_draft(
    repo_root: Path,
    *,
    what_it_does: str,
    current_approach: str,
    direction: str,
    limitations: str,
    constraints: str,
    interview_notes: str,
    sources: list[str],
    proposed_config: ProposedConfig,
) -> ProductBrief:
    """Stores the next version as a draft. Submitting again before approval revises that
    same draft rather than creating another version."""
    sections = {
        "what_it_does": what_it_does,
        "current_approach": current_approach,
        "direction": direction,
        "limitations": limitations,
        "constraints": constraints,
    }
    cleaned_sources = [source.strip() for source in sources if source.strip()]
    cleaned_config = ProposedConfig(
        **{
            field: [value.strip() for value in values if value.strip()]
            for field, values in proposed_config.model_dump().items()
        }
    )

    problems = [f"{name} is required" for name, text in sections.items() if not text.strip()]
    if not cleaned_sources:
        problems.append("sources must name at least one file, issue or doc the brief was built from")
    if not cleaned_config.domain_tags:
        problems.append("proposed_config.domain_tags needs at least one search term")
    if problems:
        raise BriefValidationError(problems)

    approved = latest_approved(repo_root)
    brief = ProductBrief(
        brief_version=(approved.brief_version if approved else 0) + 1,
        status="draft",
        **{name: text.strip() for name, text in sections.items()},
        interview_notes=interview_notes.strip(),
        sources=cleaned_sources,
        proposed_config=cleaned_config,
        created_at=datetime.now(timezone.utc),
    )
    _write(repo_root, brief)
    return brief


def approve(repo_root: Path, *, notes: str = "", derived_from_commit: str | None = None) -> ProductBrief:
    draft = current_draft(repo_root)
    if draft is None:
        raise LookupError("there is no draft Product Brief to approve")

    approved = draft.model_copy(
        update={
            "status": "approved",
            "approved_at": datetime.now(timezone.utc),
            "approval_notes": notes.strip(),
            "derived_from_commit": derived_from_commit,
        }
    )
    _write(repo_root, approved)
    (repo_root / RENDERED_BRIEF).write_text(render_markdown(approved), encoding="utf-8")
    return approved


def render_markdown(brief: ProductBrief) -> str:
    status = f"**Status:** {brief.status}"
    if brief.approved_at:
        status += f" · approved {brief.approved_at.date().isoformat()}"
    if brief.derived_from_commit:
        status += f" · derived from commit `{brief.derived_from_commit[:10]}`"

    lines = [f"# Product Brief — v{brief.brief_version}", "", status, ""]
    for field, title in SECTION_TITLES.items():
        lines += [f"## {title}", "", getattr(brief, field), ""]
    if brief.interview_notes:
        lines += ["## Interview notes", "", brief.interview_notes, ""]
    lines += ["## Sources", "", *(f"- {source}" for source in brief.sources), ""]
    lines += ["## Proposed config", ""]
    for field, values in brief.proposed_config.model_dump().items():
        lines.append(f"- `{field}`: {', '.join(values) if values else '(none)'}")
    if brief.approval_notes:
        lines += ["", "## Approval notes", "", brief.approval_notes]
    return "\n".join(lines) + "\n"


def _write(repo_root: Path, brief: ProductBrief) -> None:
    path = repo_root / BRIEFS_DIR / f"v{brief.brief_version}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(brief.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
