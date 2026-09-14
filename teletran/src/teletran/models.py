"""Data models shared across Teletran: candidates, POC records, and ledger entries.

See MultiPOCAgent.prd §12 for the schema these models implement.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

CURRENT_SCHEMA_VERSION = 2


class SchemaVersionError(Exception):
    """A stored document's schema_version is newer than this install of Teletran
    understands (PRD §12.1). Refuse to load rather than silently misinterpret it."""


def ensure_schema_version_supported(version: int, source: str) -> None:
    if version > CURRENT_SCHEMA_VERSION:
        raise SchemaVersionError(
            f"{source} was written by a newer version of Teletran (schema_version="
            f"{version}, this install understands up to {CURRENT_SCHEMA_VERSION}). "
            "Upgrade Teletran before reading it."
        )
    # Version 2 only added optional fields and new statuses, so version-1 files load
    # unchanged. A change that alters existing fields would need a migration here, keyed
    # on the old version.


class POCStatus(str, Enum):
    """Lifecycle states from MultiPOCAgent.prd §7."""

    PENDING = "pending"
    DISMISSED = "dismissed"
    SCORED = "scored"
    WATCHING = "watching"
    REJECTED = "rejected"
    GREENLIT = "greenlit"
    IN_PROGRESS = "in-progress"
    NEEDS_ATTENTION = "needs-attention"
    COMPLETED_PASS = "completed-pass"
    COMPLETED_FAIL = "completed-fail"
    INCONCLUSIVE = "inconclusive"
    KILLED_EARLY = "killed-early"


class Candidate(BaseModel):
    """A raw, unscored item surfaced by the Collector (PRD §12.2)."""

    id: str
    title: str
    source: str
    first_seen_at: datetime
    last_seen_at: datetime
    summary: str = ""


class ScoreBreakdown(BaseModel):
    """A single scoring pass against the rubric (PRD §9)."""

    relevance: float
    impact: float
    feasibility: float
    time_to_signal: float
    weighted_total: float
    product_fit: Optional[str] = None
    impact_for_product: Optional[str] = None
    references: list[str] = Field(default_factory=list)
    rationale: Optional[str] = None
    """Free-text rationale from before scores were grounded in the Product Brief;
    kept so older ledger entries still load."""


class ScoreHistoryEntry(BaseModel):
    """One entry in a ledger entry's score_history (PRD §12.4)."""

    date: datetime
    weights_used: dict[str, float]
    brief_version: Optional[int] = None
    """The approved brief this score was grounded in. None for scores that predate the
    Product Brief, which count as stale (PRD §8.1)."""
    score: ScoreBreakdown


class LedgerEntry(BaseModel):
    """Persistent memory for one candidate/POC, sharded one file per id (PRD §12.4, §13.1)."""

    schema_version: int = CURRENT_SCHEMA_VERSION
    id: str
    title: str
    normalized_title: str
    source: Optional[str] = None
    summary: str = ""
    """What the source said about this candidate (e.g. a repo description). Carried
    into the ledger so a human reviewing the ranked table sees the raw signal the
    Collector actually found, not just a title and a score the agent wrote."""
    first_seen_at: datetime
    last_seen_at: datetime
    status: POCStatus = POCStatus.PENDING
    score_history: list[ScoreHistoryEntry] = Field(default_factory=list)
    decision_reason: Optional[str] = None
    cooldown_until: Optional[datetime] = None
    prd_path: Optional[str] = None
    branch: Optional[str] = None
    isolation_mode: Optional[str] = None  # "branch" or "workspace" -- PRD §13.2
    isolation_path: Optional[str] = None
    greenlit_at: Optional[datetime] = None
    over_budget: bool = False
    outcome_summary: Optional[str] = None
    recommendation: Optional[str] = None


class SelfCheck(BaseModel):
    """The introspection self-report attached to every checkpoint (PRD §14)."""

    on_track: bool
    resource_trend: str = ""
    data_handling_note: str = ""
    deviation: Optional[str] = None


class Checkpoint(BaseModel):
    step: str
    at: datetime
    self_check: SelfCheck


class RunState(BaseModel):
    """Resume state for one POC's build, sharded at poc-results/<id>/run-state.json
    (PRD §15). This is written to disk on every checkpoint regardless of git commit
    cadence -- resume depends on the file existing, not on it being committed."""

    schema_version: int = CURRENT_SCHEMA_VERSION
    poc_id: str
    checkpoints: list[Checkpoint] = Field(default_factory=list)


class POCRecord(BaseModel):
    """The per-POC PRD (PRD §12.3)."""

    schema_version: int = CURRENT_SCHEMA_VERSION
    id: str
    title: str
    source: str
    hypothesis: str = ""
    relevance_rationale: str = ""
    references: list[str] = Field(default_factory=list)
    score: Optional[ScoreBreakdown] = None
    minimum_steps: str = ""
    success_criteria: str = ""
    kill_criteria: str = ""
    estimated_effort: str = ""
    branch: Optional[str] = None
    status: POCStatus = POCStatus.PENDING
    outcome_summary: Optional[str] = None
    recommendation: Optional[str] = None
    created_at: datetime
    updated_at: datetime
