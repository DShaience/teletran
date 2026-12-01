"""Data models shared across Teletran: candidates, POC records, and ledger entries.

See MultiPOCAgent.prd §12 for the schema these models implement.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field

CURRENT_SCHEMA_VERSION = 5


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
    # Versions 2 to 5 only added optional fields and new statuses, so older files
    # load unchanged: a version-2 entry simply has no provenance, which the ranked table
    # reports as unknown rather than inventing, and a version-3 entry has no identifiers
    # until `teletran reindex` derives them. The refusal above is what makes the bump
    # worth doing at all -- not that new files break old readers, but that an old reader
    # would load a newer entry, silently drop the fields it doesn't know, and write it
    # back. A change that alters existing fields would need a migration here, keyed on
    # the old version.


class POCStatus(str, Enum):
    """Lifecycle states from MultiPOCAgent.prd §7."""

    PENDING = "pending"
    DISMISSED = "dismissed"
    SCORED = "scored"
    WATCHING = "watching"
    REJECTED = "rejected"
    GREENLIT = "greenlit"
    PLANNED = "planned"
    IN_PROGRESS = "in-progress"
    AWAITING_APPROVAL = "awaiting-approval"
    NEEDS_ATTENTION = "needs-attention"
    COMPLETED_PASS = "completed-pass"
    COMPLETED_FAIL = "completed-fail"
    INCONCLUSIVE = "inconclusive"
    KILLED_EARLY = "killed-early"


class Provenance(BaseModel):
    """How a candidate came to be in the ledger -- the mechanical facts, recorded at
    collection time.

    The live trial's highest-severity finding: nothing separated what the Collector
    actually found from what the scoring agent inferred, so a human at the Gate could
    not tell careful analysis from plausible-sounding numbers. This is the first half
    of the answer. The second is that a score's references are verified.
    """

    source: str
    """Which source produced it."""
    query: str = ""
    """The exact query sent. "Why was this surfaced" should have a checkable answer."""
    rank: Optional[int] = None
    """Position in that source's results, 1-based. For a source that returns results in
    relevance order, rank *is* the signal."""
    signal: dict[str, float] = Field(default_factory=dict)
    """The source's own numbers, raw and never normalised -- a star count and a cosine
    similarity are not comparable, and flattening them into one score would invent a
    comparability that doesn't exist."""
    note: str = ""
    """Anything qualifying the find, e.g. which relaxation tier answered."""
    origin: str = "collector"
    """"collector" or "agent": whether the Collector found it or an agent proposed it."""


class Candidate(BaseModel):
    """A raw, unscored item surfaced by the Collector (PRD §12.2)."""

    id: str
    title: str
    source: str
    first_seen_at: datetime
    last_seen_at: datetime
    summary: str = ""
    provenance: Optional[Provenance] = None
    identifiers: dict[str, str] = Field(default_factory=dict)
    """Normalised, e.g. {"doi": "10.1109/iccv51070.2023.00371", "arxiv": "2304.02643"}."""


class RepoEvidence(BaseModel):
    """What a code repo shows about itself beyond its one-line description.

    The first live run ranked three zero-star repos in its top five on their
    descriptions alone; each README said plainly what it was ("integration, not
    authorship"; "not runnable by third parties"). The Reviewer now sees this.
    """

    url: str
    stars: int = 0
    forks: int = 0
    open_issues: int = 0
    created_at: Optional[str] = None
    pushed_at: Optional[str] = None
    archived: bool = False
    license: Optional[str] = None
    notebook_share: float = 0.0
    """Share of the repo's code bytes in Jupyter notebooks, 0-1."""
    files: list[str] = Field(default_factory=list)
    """Top-level names, which show what a repo wraps (`cell_tracking_trackastra.py`)."""
    readme_excerpt: str = ""
    dependencies_excerpt: str = ""


class Evidence(BaseModel):
    """Facts gathered without a model before review (PRD §9.2). Untrusted text from the
    internet, shown to the Reviewer as data."""

    gathered_at: datetime
    repo: Optional[RepoEvidence] = None
    """The candidate's own repo, or the code repo a paper links to."""
    peer_reviewed: Optional[bool] = None
    """True for a journal record, False for a preprint, None when the source can't say."""
    cited_by: Optional[int] = None
    problems: list[str] = Field(default_factory=list)
    """What couldn't be gathered, so "no evidence" and "couldn't look" stay distinct."""


class VerifiedClaim(BaseModel):
    claim: str
    status: Literal["confirmed", "contradicted", "unverifiable"]
    source: str = ""
    """A page the Investigator fetched. Required unless unverifiable."""
    independent: bool = False
    """The source is not the authors' own (a leaderboard, another project using it)."""


class Investigation(BaseModel):
    """One Investigator pass over a scored candidate (PRD §9.3)."""

    at: datetime
    run_id: str = ""
    round: int = 1
    brief_version: Optional[int] = None
    claims: list[VerifiedClaim] = Field(default_factory=list)
    already_used: list[str] = Field(default_factory=list)
    """Methods it builds on that the product already uses, per the brief."""
    notes: str = ""
    fetched: list[str] = Field(default_factory=list)
    drill_down: list[str] = Field(default_factory=list)
    """Ids of the candidates it added."""
    questions: list[str] = Field(default_factory=list)
    """The Critic's evidence requests this pass answered, if any."""


OBJECTION_TYPES = ("ungrounded", "evidence_mismatch", "inconsistent", "duplicate", "already_used", "rubric_violation")


class Objection(BaseModel):
    """One Critic objection and what became of it (PRD §9.3). Kept on the entry so
    whether the Critic was right can be measured later (Phase 14)."""

    at: datetime
    run_id: str = ""
    round: int = 1
    type: Literal["ungrounded", "evidence_mismatch", "inconsistent", "duplicate", "already_used", "rubric_violation"]
    claim: str
    cites: list[str] = Field(default_factory=list)
    """Verbatim facts from what the Critic was shown, checked by ops."""
    suggested_change: str = ""
    significant: bool = False
    status: Literal["open", "accepted", "rejected"] = "open"
    response: str = ""
    """The Reviewer's reason, recorded either way."""
    before: str = ""
    after: str = ""
    """Status and total before and after the rescore, e.g. "scored 16.50"."""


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
    kind: Optional[str] = None
    """What the candidate is: method, integration, archive, dataset or other."""
    evidence_level: Optional[str] = None
    """none, self_reported or corroborated, after Teletran's own check (PRD §9.2)."""
    evidence_basis: Optional[str] = None
    assessment: Optional[str] = None
    """The Reviewer's analysis, written before the numbers. Kept so the Critic can
    check the numbers against it."""
    caps: list[str] = Field(default_factory=list)
    """Every score Teletran lowered and why, e.g. "impact 4 -> 3: self-reported results"."""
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
    scored_by: Optional[str] = None
    """<model>/<role>, e.g. "teletran-gemma26/reviewer". Scores from revision 1 hold
    whatever the driving agent of the time reported about itself."""
    reference_check: dict[str, str] = Field(default_factory=dict)
    """Per reference: "ok" (it resolves or the file exists) or "unverified" (the check
    itself couldn't run, e.g. no network). A reference that was positively *absent*
    never reaches here -- it fails the score instead."""
    score: ScoreBreakdown


class EarlierAttempt(BaseModel):
    """A finished POC a person sent back for another attempt (`teletran revisit`): what
    the attempt was and how it ended. Its code stays on its branch, its report in
    report.attempt<n>.md."""

    attempt: int
    branch: Optional[str] = None
    status: str
    recommendation: Optional[str] = None
    summary: str = ""
    rounds: int = 0
    build_minutes: float = 0.0
    report_path: Optional[str] = None
    revisited_at: datetime
    note: str = ""
    """Why the person revisited it."""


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
    provenance: Optional[Provenance] = None
    """How the Collector found it. None for entries collected before schema 3, which
    the ranked table reports as unknown rather than guessing."""
    identifiers: dict[str, str] = Field(default_factory=dict)
    """Normalised identifiers this work is known by. Empty for entries collected before
    schema 4 until `teletran reindex` derives what it can offline."""
    canonical: Optional[str] = None
    """What the work *is*, as "doi:...", "arxiv:..." or "pmid:...". Separate from `id`,
    which is a filename, a worktree path and part of a branch name, and therefore frozen
    once minted however much better an identifier arrives later."""
    also_seen: list[Provenance] = Field(default_factory=list)
    """Other venues that returned this same work. A duplicate used to vanish into a
    counter; keeping the sighting means a wrong merge is detectable, and that a second
    venue's opinion of the same paper isn't thrown away."""
    first_seen_at: datetime
    last_seen_at: datetime
    evidence: Optional[Evidence] = None
    underlying_methods: list[str] = Field(default_factory=list)
    """For an integration or archive: the methods it builds on, which are the real
    candidates (the drill-down follows them)."""
    investigations: list[Investigation] = Field(default_factory=list)
    objections: list[Objection] = Field(default_factory=list)
    status: POCStatus = POCStatus.PENDING
    score_history: list[ScoreHistoryEntry] = Field(default_factory=list)
    decision_reason: Optional[str] = None
    dismiss_category: Optional[str] = None
    cooldown_until: Optional[datetime] = None
    plan_path: Optional[str] = None
    """poc-results/<id>/plan.yaml (or plan.v<n>.yaml for a revision), relative to the
    repo root. Replaces revision 1's prd_path, which was specified and never set."""
    selected_by: Optional[str] = None
    """"selector" or "human": whether code or a person chose to build it."""
    branch: Optional[str] = None
    isolation_mode: Optional[str] = None  # "branch" or "workspace" -- PRD §13.2
    isolation_path: Optional[str] = None
    greenlit_at: Optional[datetime] = None
    build_started_at: Optional[datetime] = None
    built_at: Optional[datetime] = None
    """When the Builder's current round stopped; the Evaluator takes it from there.
    None again when the Evaluator sends the POC back for another round."""
    build_stop_reason: Optional[str] = None
    build_summary: Optional[str] = None
    build_steps: int = 0
    """Builder steps across every round."""
    build_minutes: float = 0.0
    """Builder working time across every round (model calls and tool calls)."""
    build_installed: dict[str, str] = Field(default_factory=dict)
    """Packages installed for the POC, name -> resolved version (PRD §14.3)."""
    eval_round: int = 0
    """Evaluations done so far; round n+1's Builder works on round n's feedback."""
    builder_feedback: Optional[str] = None
    """The Evaluator's feedback for the Builder's next round."""
    rebuild_note: Optional[str] = None
    """A person's note, when they sent a needs-attention POC back for a fresh round."""
    earlier_attempts: list[EarlierAttempt] = Field(default_factory=list)
    """Finished attempts at this same plan before the current one (`teletran revisit`)."""
    evaluations: list[Evaluation] = Field(default_factory=list)
    outcome_summary: Optional[str] = None
    recommendation: Optional[str] = None
    report_path: Optional[str] = None


class Approval(BaseModel):
    """A request the Builder can't have without a person (PRD §14.3), stored at
    poc-results/approvals/<poc id>-<n>.yaml and decided with `teletran approve` or `deny`."""

    schema_version: int = CURRENT_SCHEMA_VERSION
    id: str
    poc_id: str
    kind: str
    """"download" (a URL off the allow-list), "install" (with sandbox.packages: ask),
    or what the Builder named, e.g. "network"."""
    detail: str
    why: str = ""
    call_id: str = ""
    """The Builder tool call that asked: a resumed run finds its request by it."""
    run_id: str = ""
    status: Literal["pending", "approved", "denied"] = "pending"
    requested_at: datetime
    decided_at: Optional[datetime] = None
    reason: str = ""


class PlanCheck(BaseModel):
    description: str
    check: str
    """A command run in the sandbox from the worktree root; its exit code is the result."""
    expect_output: Optional[str] = None
    """Optionally, a regex the command's output must also match."""


class CheckResult(BaseModel):
    """One success check, run by the Evaluator exactly as the plan wrote it."""

    description: str
    check: str
    exit_code: int
    timed_out: bool = False
    expect_output: Optional[str] = None
    output_matched: Optional[bool] = None
    """None when the plan set no expect_output."""
    excerpt: str = ""
    seconds: float = 0.0

    @property
    def passed(self) -> bool:
        return self.exit_code == 0 and self.output_matched is not False


class KillJudgement(BaseModel):
    criterion: str
    hit: bool
    evidence: str


class Evaluation(BaseModel):
    """One Evaluator round (PRD §14.4): the checks' mechanical results, then the verdict."""

    round: int
    at: datetime
    run_id: str = ""
    checks: list[CheckResult]
    analysis: str = ""
    weakened: dict[str, str] = Field(default_factory=dict)
    """Check number -> why the Evaluator judged it weakened, or not measuring what it claims."""
    kill_criteria: list[KillJudgement] = Field(default_factory=list)
    status: str
    """completed-pass, completed-fail, inconclusive, killed-early, or "retry"."""
    feedback: str = ""
    summary: str = ""
    recommendation: Optional[str] = None


class POCPlan(BaseModel):
    """The Planner's plan (PRD §12.3): written before the Builder starts, so the
    Evaluator judges against criteria fixed in advance rather than its own impression."""

    schema_version: int = CURRENT_SCHEMA_VERSION
    id: str
    version: int = 1
    at: datetime
    run_id: str = ""
    brief_version: Optional[int] = None
    hypothesis: str
    approach: str
    steps: list[str]
    success_criteria: list[PlanCheck]
    kill_criteria: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    budget_minutes: int
    revision_reason: Optional[str] = None


LedgerEntry.model_rebuild()  # it names Evaluation, defined below it
