"""The operations layer (PRD §16): every validated write to the ledger.

Every caller goes through these functions: an agent node, the Selector, a CLI
command, and (until Phase 13h) the MCP tools. Each one enforces its rules, returns
a typed result on success, and raises OpsError on refusal. An OpsError's message is
written to be shown verbatim to whoever made the call, a model included, so it says
what was wrong and what would be accepted.

Nothing here reasons. Judgment arrives as arguments; this module decides only
whether those arguments are admissible.
"""

from __future__ import annotations

import re

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from . import brief, git_ops
from .collector.run import CollectionResult, run_collection_cycle
from .config import DEFAULT_CONFIG_FILENAME, ProductConfig, apply_brief_fields, load_config
from .ledger import list_entries, load_entry, save_entry
from .models import (
    OBJECTION_TYPES,
    Investigation,
    LedgerEntry,
    Objection,
    POCStatus,
    Provenance,
    ScoreBreakdown,
    ScoreHistoryEntry,
    SelfCheck,
    VerifiedClaim,
)
from .references import verify_references
from .rubric import (
    SCORE_MAX,
    SCORE_MIN,
    apply_evidence_caps,
    out_of_range,
    passes_relevance_gate,
    weighted_total,
)
from .state import record_checkpoint
from .util import is_valid_entry_id, slugify

TERMINAL_OUTCOME_STATUSES = {
    POCStatus.COMPLETED_PASS,
    POCStatus.COMPLETED_FAIL,
    POCStatus.INCONCLUSIVE,
    POCStatus.KILLED_EARLY,
}

# Scoring happens before a build is chosen, never after: re-scoring a greenlit,
# rejected or finished POC would silently rewrite a decision already acted on.
SCOREABLE_STATUSES = {
    POCStatus.PENDING,
    POCStatus.DISMISSED,
    POCStatus.SCORED,
    POCStatus.WATCHING,
}

LIVE_POC_STATUSES = (POCStatus.GREENLIT, POCStatus.IN_PROGRESS, POCStatus.NEEDS_ATTENTION)


class OpsError(Exception):
    """A refused operation. str(exc) is the message for the caller."""


# --------------------------------------------------------------------------- results


@dataclass
class BriefApproval:
    brief: brief.ProductBrief
    # field -> {"before": [...], "after": [...]}, for every brief-written config field
    config_diff: dict[str, dict[str, list[str]]]
    stale_ids: list[str]
    commit_status: str

    @property
    def changes(self) -> dict[str, dict[str, list[str]]]:
        return {k: v for k, v in self.config_diff.items() if v["before"] != v["after"]}


@dataclass
class ScoreResult:
    entry: LedgerEntry
    weighted_total: float
    brief_version: int
    on_watch_list: bool
    relevance: float
    relevance_threshold: float
    caps: list[str] = field(default_factory=list)


@dataclass
class GreenlightResult:
    entry: LedgerEntry
    mode: str
    path: Path


@dataclass
class LedgerCommit:
    files: int
    commit_status: str = ""

    @property
    def committed_anything(self) -> bool:
        return self.files > 0


@dataclass
class AbandonResult:
    entry: LedgerEntry
    isolation_note: str
    kept_branch: Optional[str]


@dataclass
class CheckpointResult:
    entry: LedgerEntry
    step: str
    flags: list[str] = field(default_factory=list)


@dataclass
class OutcomeResult:
    entry: LedgerEntry
    report_path: Path
    commit_status: str


# --------------------------------------------------------------------------- helpers


def config_for(repo_root: Path) -> ProductConfig:
    return load_config(repo_root / DEFAULT_CONFIG_FILENAME)


def load_candidate(repo_root: Path, candidate_id: str) -> LedgerEntry:
    """Validates the id before it reaches any path-building code: candidate_id is
    external input, and in revision 2 it can come straight from a model (PRD §21)."""
    if not is_valid_entry_id(candidate_id):
        raise OpsError(
            f"invalid candidate_id {candidate_id!r} -- ids become filesystem "
            "paths, so only letters, digits, '.', '_' and '-' are accepted"
        )
    entry = load_entry(repo_root, candidate_id)
    if entry is None:
        raise OpsError(f"no ledger entry with id {candidate_id!r}")
    return entry


def uncommitted_count(repo_root: Path) -> int:
    return len(git_ops.uncommitted_teletran_paths(repo_root))


# --------------------------------------------------------------------------- brief


def submit_product_brief(
    repo_root: Path,
    *,
    what_it_does: str,
    current_approach: str,
    direction: str,
    limitations: str,
    constraints: str,
    sources: list[str],
    domain_tags: list[str],
    exclusions: Optional[list[str]] = None,
    known_gaps: Optional[list[str]] = None,
    known_constraints: Optional[list[str]] = None,
    interview_notes: str = "",
) -> brief.ProductBrief:
    """Store a draft brief. Submitting again before approval revises the same draft;
    a draft never unlocks scoring."""
    try:
        return brief.save_draft(
            repo_root,
            what_it_does=what_it_does,
            current_approach=current_approach,
            direction=direction,
            limitations=limitations,
            constraints=constraints,
            interview_notes=interview_notes,
            sources=sources,
            proposed_config=brief.ProposedConfig(
                domain_tags=domain_tags,
                exclusions=exclusions or [],
                known_gaps=known_gaps or [],
                known_constraints=known_constraints or [],
            ),
        )
    except brief.BriefValidationError as exc:
        raise OpsError("the brief is incomplete: " + "; ".join(exc.problems)) from exc


def approve_product_brief(repo_root: Path, notes: str = "") -> BriefApproval:
    """A human's approval of the current draft. Writes the proposed fields into
    poc-mas.yaml in place, and commits brief and config together (PRD §8.1)."""
    draft = brief.current_draft(repo_root)
    if draft is None:
        raise OpsError("there is no draft Product Brief to approve -- submit one first")
    try:
        import ruamel.yaml  # noqa: F401 -- checked before anything is written
    except ModuleNotFoundError as exc:
        raise OpsError(
            "approving needs the ruamel.yaml package, which this install is "
            "missing -- reinstall Teletran (pip install -e <teletran checkout>)"
        ) from exc

    config_path = repo_root / DEFAULT_CONFIG_FILENAME
    derived_from = git_ops.head_commit(repo_root)
    diff = apply_brief_fields(config_path, draft.proposed_config.model_dump())
    approved = brief.approve(repo_root, notes=notes, derived_from_commit=derived_from)
    config = load_config(config_path)
    commit_status = git_ops.commit_base_branch(
        repo_root,
        f"Approve Product Brief v{approved.brief_version}",
        [brief.BRIEFS_DIR.as_posix(), brief.RENDERED_BRIEF.as_posix(), DEFAULT_CONFIG_FILENAME],
        config.base_branch,
    )
    stale = [
        entry.id
        for entry in list_entries(repo_root)
        if entry.status in (POCStatus.SCORED, POCStatus.WATCHING)
        and brief.is_stale(entry, approved.brief_version)
    ]
    return BriefApproval(brief=approved, config_diff=diff, stale_ids=stale, commit_status=commit_status)


# --------------------------------------------------------------------------- triage


def submit_score(
    repo_root: Path,
    candidate_id: str,
    *,
    relevance: float,
    impact: float,
    feasibility: float,
    time_to_signal: float,
    product_fit: str,
    impact_for_product: str,
    references: list[str],
    scored_by: str = "",
    kind: Optional[str] = None,
    evidence_level: Optional[str] = None,
    evidence_basis: str = "",
    underlying_methods: Optional[list[str]] = None,
    assessment: str = "",
) -> ScoreResult:
    """Record a grounded rubric score (PRD §9). Refused without an approved brief,
    outside 1-5, without grounding fields, or when a cited reference doesn't exist.

    With `kind` and `evidence_level` (the Reviewer always sends both), the evidence
    caps of PRD §9.2 lower what the evidence can't support, and each change is
    recorded on the score."""
    entry = load_candidate(repo_root, candidate_id)

    approved = brief.latest_approved(repo_root)
    if approved is None:
        raise OpsError(
            "there is no approved Product Brief yet, and every score must be "
            "grounded in one (PRD §8.1). Draft it with submit_product_brief, starting "
            "from poc-mas://repo-profile, and have the human approve it with "
            "approve_product_brief."
        )

    if entry.status not in SCOREABLE_STATUSES:
        raise OpsError(
            f"{candidate_id!r} is {entry.status.value}; scores can only be "
            "submitted before the human gate (pending, dismissed, scored, watching)"
        )

    cited = [reference.strip() for reference in references if reference.strip()]
    missing = [
        name
        for name, present in (
            ("product_fit", product_fit.strip()),
            ("impact_for_product", impact_for_product.strip()),
            ("references", cited),
        )
        if not present
    ]
    if missing:
        raise OpsError(
            f"{', '.join(missing)} must be filled in -- a score has to say how "
            "it is grounded in this product's approved brief, not just give numbers"
        )

    scores = {
        "relevance": relevance,
        "impact": impact,
        "feasibility": feasibility,
        "time_to_signal": time_to_signal,
    }
    invalid = out_of_range(scores)
    if invalid:
        raise OpsError(
            f"every score must be between {SCORE_MIN:g} and {SCORE_MAX:g} "
            f"(higher is better on every dimension); out of range: {invalid}"
        )

    caps: list[str] = []
    accepted_level = evidence_level
    if kind is not None or evidence_level is not None:
        try:
            scores, accepted_level, caps = apply_evidence_caps(
                scores, kind=kind or "", evidence_level=evidence_level or "", evidence=entry.evidence,
                investigations=entry.investigations,
            )
        except ValueError as exc:
            raise OpsError(str(exc)) from exc
        relevance = scores["relevance"]

    config = config_for(repo_root)
    weights = config.rubric_weights
    total = weighted_total(scores, weights)
    score = ScoreBreakdown(
        **scores,
        weighted_total=total,
        product_fit=product_fit.strip(),
        impact_for_product=impact_for_product.strip(),
        references=cited,
        kind=kind,
        evidence_level=accepted_level,
        evidence_basis=evidence_basis.strip() or None,
        assessment=assessment.strip() or None,
        caps=caps,
    )
    statuses, failures = verify_references(repo_root, cited)
    if failures:
        # A fabricated citation is checkable without a model, so it stops the score
        # rather than annotating it.
        listed = "; ".join(failures)
        raise OpsError(
            f"{len(failures)} reference(s) could not be found: {listed}. "
            "Cite what you actually read: a URL that resolves, or a path in this repo."
        )

    entry.score_history.append(
        ScoreHistoryEntry(
            date=datetime.now(timezone.utc),
            weights_used=dict(weights),
            brief_version=approved.brief_version,
            scored_by=scored_by.strip() or None,
            reference_check=statuses,
            score=score,
        )
    )
    on_watch_list = not passes_relevance_gate(relevance, config.relevance_threshold)
    if underlying_methods is not None:
        entry.underlying_methods = _clean_list(underlying_methods)
    entry.status = POCStatus.WATCHING if on_watch_list else POCStatus.SCORED
    save_entry(repo_root, entry)
    return ScoreResult(
        entry=entry,
        weighted_total=total,
        brief_version=approved.brief_version,
        on_watch_list=on_watch_list,
        relevance=relevance,
        relevance_threshold=config.relevance_threshold,
        caps=caps,
    )


DISMISS_CATEGORIES = ("no_usable_description", "not_a_method", "out_of_domain", "integration", "archive", "duplicate")


def dismiss(repo_root: Path, candidate_id: str, reason: str,
            underlying_methods: Optional[list[str]] = None, category: Optional[str] = None) -> LedgerEntry:
    """Looked at a pending candidate and judged it not worth scoring (PRD §7). For a
    wrapper, `underlying_methods` names what it builds on, for the drill-down."""
    entry = load_candidate(repo_root, candidate_id)
    if entry.status != POCStatus.PENDING:
        raise OpsError(
            f"only pending candidates can be dismissed; {candidate_id!r} is {entry.status.value}"
        )
    if not reason.strip():
        raise OpsError("a reason is required when dismissing a candidate")
    if category is not None and category not in DISMISS_CATEGORIES:
        # Missing code is deliberately not a category: it lowers feasibility (PRD §9.2).
        raise OpsError(
            f"a dismissal needs one of these categories: {', '.join(DISMISS_CATEGORIES)}. "
            "If none fits, score the candidate instead; missing code only lowers feasibility."
        )
    entry.dismiss_category = category
    entry.status = POCStatus.DISMISSED
    entry.decision_reason = reason.strip()
    if underlying_methods:
        entry.underlying_methods = _clean_list(underlying_methods)
    save_entry(repo_root, entry)
    return entry


def reject(repo_root: Path, candidate_id: str, reason: str) -> LedgerEntry:
    """A human veto. The Selector never picks a rejected candidate (PRD §8)."""
    entry = load_candidate(repo_root, candidate_id)
    entry.status = POCStatus.REJECTED
    entry.decision_reason = reason
    save_entry(repo_root, entry)
    return entry


def greenlight(repo_root: Path, candidate_id: str, notes: str = "") -> GreenlightResult:
    """Choose a candidate for building: isolates it in its own worktree and branch (or
    a workspace copy without git), never touching the main working tree."""
    entry = load_candidate(repo_root, candidate_id)
    config = config_for(repo_root)
    try:
        mode, branch_name, path = git_ops.isolate_poc(
            repo_root, candidate_id, slugify(entry.title), config.base_branch
        )
    except Exception as exc:  # noqa: BLE001 -- any isolation failure is a refusal, not a crash.
        raise OpsError(f"could not isolate {candidate_id!r}: {exc}") from exc

    entry.status = POCStatus.GREENLIT
    entry.isolation_mode = mode
    entry.isolation_path = str(path)
    entry.branch = branch_name or None
    entry.greenlit_at = datetime.now(timezone.utc)
    if notes:
        entry.decision_reason = notes
    save_entry(repo_root, entry)
    return GreenlightResult(entry=entry, mode=mode, path=path)


def abandon_poc(
    repo_root: Path, candidate_id: str, reason: str, discard_uncommitted: bool = False
) -> AbandonResult:
    """Stop work on a live POC: removes its worktree, keeps its branch (PRD §13)."""
    entry = load_candidate(repo_root, candidate_id)
    if entry.status not in LIVE_POC_STATUSES:
        raise OpsError(
            f"{candidate_id} is {entry.status.value}, and only a POC that is "
            f"{', '.join(status.value for status in LIVE_POC_STATUSES)} can be abandoned."
        )
    if not reason.strip():
        raise OpsError("a reason is required -- it is what a later reader has to go on.")

    note = "no isolation recorded"
    if entry.isolation_path:
        try:
            note = git_ops.remove_poc_isolation(
                repo_root,
                entry.isolation_mode or "branch",
                Path(entry.isolation_path),
                discard_uncommitted=discard_uncommitted,
            )
        except ValueError as exc:
            # Refusing is the point: uncommitted work exists nowhere else.
            raise OpsError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise OpsError(f"could not remove isolation for {candidate_id!r}: {exc}") from exc

    kept = entry.branch
    entry.status = POCStatus.KILLED_EARLY
    entry.decision_reason = reason
    entry.isolation_path = None
    entry.isolation_mode = None
    save_entry(repo_root, entry)
    return AbandonResult(entry=entry, isolation_note=note, kept_branch=kept)


def commit_ledger(repo_root: Path, note: str = "") -> LedgerCommit:
    """Commit pending ledger changes once, through the base-branch guard (PRD §13)."""
    pending = git_ops.uncommitted_teletran_paths(repo_root)
    if not pending:
        return LedgerCommit(files=0)
    config = config_for(repo_root)
    summary = f"Triage: {len(pending)} ledger file(s) updated"
    if note.strip():
        summary += f" -- {note.strip()}"
    commit_status = git_ops.commit_base_branch(
        repo_root, summary, ["poc-results", DEFAULT_CONFIG_FILENAME], config.base_branch
    )
    return LedgerCommit(files=len(pending), commit_status=commit_status)


# --------------------------------------------------------------------------- build


def start_build_checkpoint(
    repo_root: Path,
    candidate_id: str,
    step: str,
    self_check: SelfCheck,
) -> CheckpointResult:
    """Revision-1 advisory checkpoint. Retired in Phase 13f, when the orchestrator's
    checkpointer and enforced budgets replace it (PRD §14.4, §15)."""
    entry = load_candidate(repo_root, candidate_id)
    if entry.status not in LIVE_POC_STATUSES:
        raise OpsError(f"{candidate_id!r} is {entry.status.value}, not greenlit yet")

    config = config_for(repo_root)
    over_budget = False
    if entry.greenlit_at is not None:
        elapsed_minutes = (datetime.now(timezone.utc) - entry.greenlit_at).total_seconds() / 60
        over_budget = elapsed_minutes > config.builder_budget_minutes

    record_checkpoint(repo_root, candidate_id, step, self_check)

    off_track = not self_check.on_track or bool(self_check.deviation)
    entry.over_budget = entry.over_budget or over_budget
    entry.status = POCStatus.NEEDS_ATTENTION if (off_track or over_budget) else POCStatus.IN_PROGRESS
    save_entry(repo_root, entry)

    flags = []
    if over_budget:
        flags.append("over-budget")
    if off_track:
        flags.append("needs-attention")
    return CheckpointResult(entry=entry, step=step, flags=flags)


def report_outcome(
    repo_root: Path,
    candidate_id: str,
    *,
    status: str,
    evidence: str,
    summary: str,
    recommendation: str,
) -> OutcomeResult:
    """Record a final outcome: writes report.md, updates the ledger, commits both."""
    entry = load_candidate(repo_root, candidate_id)
    allowed = ", ".join(s.value for s in TERMINAL_OUTCOME_STATUSES)
    try:
        outcome_status = POCStatus(status)
    except ValueError as exc:
        raise OpsError(f"status must be one of: {allowed}") from exc
    if outcome_status not in TERMINAL_OUTCOME_STATUSES:
        raise OpsError(f"status must be one of: {allowed}")

    report_dir = repo_root / "poc-results" / candidate_id
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / "report.md"
    report_path.write_text(
        f"# {entry.title}\n\n"
        f"**Status:** {outcome_status.value}\n\n"
        f"## Summary\n\n{summary}\n\n"
        f"## Evidence\n\n{evidence}\n\n"
        f"## Recommendation\n\n{recommendation}\n",
        encoding="utf-8",
    )

    entry.status = outcome_status
    entry.outcome_summary = summary
    entry.recommendation = recommendation
    save_entry(repo_root, entry)

    config = config_for(repo_root)
    commit_status = git_ops.commit_base_branch(
        repo_root,
        f"Report outcome for {candidate_id}: {outcome_status.value}",
        ["poc-results/ledger", f"poc-results/{candidate_id}"],
        config.base_branch,
    )
    return OutcomeResult(entry=entry, report_path=report_path, commit_status=commit_status)


# --------------------------------------------------------------------------- collection


def run_collector(repo_root: Path) -> CollectionResult:
    """One model-free Collector cycle -- the same scan `teletran collect` runs."""
    return run_collection_cycle(repo_root, config_for(repo_root))


def _clean_list(items: list[str]) -> list[str]:
    seen: list[str] = []
    for item in items:
        text = item.strip() if isinstance(item, str) else ""
        if text and text not in seen:
            seen.append(text)
    return seen


# ------------------------------------------------------------------ Investigator and Critic (PRD §9.3)

def record_investigation(
    repo_root: Path,
    candidate_id: str,
    *,
    claims: list[dict],
    already_used: list[str],
    notes: str,
    fetched: list[str],
    round: int = 1,
    run_id: str = "",
    questions: Optional[list[str]] = None,
) -> Investigation:
    """Store what the Investigator verified. A confirmed or contradicted claim must
    cite a page it actually fetched: a verification nobody can retrace is a claim."""
    entry = load_candidate(repo_root, candidate_id)
    parsed, problems = [], []
    for number, raw in enumerate(claims, 1):
        try:
            claim = VerifiedClaim.model_validate(raw)
        except ValueError as exc:
            problems.append(f"claim {number} is malformed: {exc}")
            continue
        if claim.status != "unverifiable" and claim.source.strip() not in fetched:
            problems.append(
                f"claim {number} ({claim.claim[:60]!r}) is {claim.status} but cites "
                f"{claim.source or 'nothing'}, which you didn't fetch. Cite a page you read, "
                "or mark it unverifiable."
            )
            continue
        if claim.independent and _is_own_source(entry, claim.source):
            # Seen live: a repo's own README marked "independent". The model may not
            # decide that a candidate corroborates itself.
            claim.independent = False
        parsed.append(claim)
    if problems:
        raise OpsError("; ".join(problems))
    approved = brief.latest_approved(repo_root)
    investigation = Investigation(
        at=datetime.now(timezone.utc), run_id=run_id, round=round,
        brief_version=approved.brief_version if approved else None,
        claims=parsed, already_used=_clean_list(already_used), notes=notes.strip(),
        fetched=list(dict.fromkeys(fetched)), questions=_clean_list(questions or []),
    )
    entry.investigations.append(investigation)
    save_entry(repo_root, entry)
    return investigation


def _own_prefixes(entry: LedgerEntry) -> list[str]:
    urls = [entry.source or ""]
    if entry.evidence is not None and entry.evidence.repo is not None:
        urls.append(entry.evidence.repo.url)
    return [u.rstrip("/").lower() for u in urls if u]


def _is_own_source(entry: LedgerEntry, url: str) -> bool:
    """Under the candidate's own URL or its own code repo."""
    url = (url or "").rstrip("/").lower()
    return any(url == own or url.startswith(own + "/") for own in _own_prefixes(entry))


def _drill_down_id(url: str, title: str) -> str:
    from .collector.evidence import REPO_URL

    match = REPO_URL.search(url)
    if match and "github.com" in url.lower():
        name = match.group(2).rstrip(".")
        name = name[:-4] if name.lower().endswith(".git") else name
        return f"gh--{match.group(1)}--{name}"
    epmc = re.search(r"europepmc\.org/article/([A-Z]+)/([\w.-]+)", url)
    if epmc:
        return f"epmc--{epmc.group(1)}-{epmc.group(2)}"
    return "dd--" + slugify(title or url, max_length=60)


def add_drill_down(
    repo_root: Path,
    parent_id: str,
    *,
    name: str,
    url: str,
    title: str,
    why: str,
    seen: list[str],
) -> LedgerEntry:
    """A method an integration builds on, added as a candidate of its own (PRD §9.3).
    One level deep, at most `review.drill_down_per_candidate` per parent, and only a
    URL a tool actually returned."""
    parent = load_candidate(repo_root, parent_id)
    if parent.provenance is not None and parent.provenance.origin == "drill-down":
        raise OpsError(f"{parent_id} was itself found by drill-down; drill-down goes one level deep")
    url = (url or "").strip()
    if url not in seen:
        raise OpsError(f"{url or 'no URL'} wasn't returned by any of your tools; cite a search result or a page you fetched")
    if _is_own_source(parent, url):
        # Seen live: a paper's own repo added as "what it builds on".
        raise OpsError(f"{url} is {parent_id}'s own code or page, the same work; drill-down is for "
                       "methods by others that it builds on")
    limit = config_for(repo_root).review.drill_down_per_candidate
    entries = list_entries(repo_root)
    children = [e for e in entries if e.provenance is not None and e.provenance.origin == "drill-down"
                and e.provenance.note == f"from {parent_id}"]
    if len(children) >= limit:
        raise OpsError(f"{parent_id} already has {limit} drill-down candidate(s), the limit")
    for other in entries:
        if other.source and other.source.rstrip("/").lower() == url.rstrip("/").lower():
            raise OpsError(f"{url} is already in the ledger as {other.id}")
    entry_id = _drill_down_id(url, title or name)
    if not is_valid_entry_id(entry_id):
        raise OpsError(f"can't make a ledger id from {url!r}")
    if load_entry(repo_root, entry_id) is not None:
        raise OpsError(f"{url} is already in the ledger as {entry_id}")
    now = datetime.now(timezone.utc)
    title = (title or name).strip()
    entry = LedgerEntry(
        id=entry_id, title=title, normalized_title=" ".join(slugify(title, 200).split("-")),
        source=url, summary=why.strip(), first_seen_at=now, last_seen_at=now,
        provenance=Provenance(source="drill-down", query=name.strip(), note=f"from {parent_id}",
                              origin="drill-down"),
    )
    save_entry(repo_root, entry)
    return entry


def _normalise(text: str) -> str:
    return " ".join(str(text).lower().replace('"', "").replace("'", "").split())


def validate_objection(raw: dict, material: dict[str, str]) -> tuple[Optional[dict], str]:
    """(the objection with only its checkable cites, "") or (None, why it was refused).
    A cite must appear verbatim in what the Critic was shown, for any candidate: a
    Critic told to find fault will otherwise invent it."""
    candidate_id = str(raw.get("candidate_id") or "").strip()
    if candidate_id not in material:
        return None, f"{candidate_id or 'no candidate'} wasn't among the candidates shown"
    if raw.get("type") not in OBJECTION_TYPES:
        return None, f"type must be one of {', '.join(OBJECTION_TYPES)}"
    if not str(raw.get("claim") or "").strip():
        return None, "an objection needs a claim"
    everything = _normalise("\n".join(material.values()))
    cites = [str(c).strip() for c in raw.get("cites") or [] if str(c).strip()]
    checkable = [c for c in cites if len(_normalise(c)) >= 3 and _normalise(c) in everything]
    if not checkable:
        return None, (f"the objection on {candidate_id} cites nothing that appears in what you were shown"
                      + (f" ({'; '.join(cites)[:200]})" if cites else "")
                      + ". Copy the fact verbatim, e.g. a field and its value.")
    return {**raw, "candidate_id": candidate_id, "cites": checkable}, ""


def record_objection(repo_root: Path, objection: dict, *, round: int = 1, run_id: str = "") -> Objection:
    """Store a validated objection, open, with the candidate's standing before it."""
    entry = load_candidate(repo_root, objection["candidate_id"])
    recorded = Objection(
        at=datetime.now(timezone.utc), run_id=run_id, round=round, type=objection["type"],
        claim=str(objection["claim"]).strip(), cites=objection["cites"],
        suggested_change=str(objection.get("suggested_change") or "").strip(),
        significant=bool(objection.get("significant")),
        before=_standing(entry),
    )
    entry.objections.append(recorded)
    save_entry(repo_root, entry)
    return recorded


def _standing(entry: LedgerEntry) -> str:
    if entry.score_history and entry.status in (POCStatus.SCORED, POCStatus.WATCHING):
        return f"{entry.status.value} {entry.score_history[-1].score.weighted_total:.2f}"
    return entry.status.value


def open_objections(entry: LedgerEntry) -> list[tuple[int, Objection]]:
    return [(i, o) for i, o in enumerate(entry.objections) if o.status == "open"]


def reopen_for_objections(repo_root: Path, candidate_id: str) -> LedgerEntry:
    """Back to pending, so the Reviewer can score or dismiss again with the objections
    in front of it. Only with an open objection: nothing else reopens a decision."""
    entry = load_candidate(repo_root, candidate_id)
    if not open_objections(entry):
        raise OpsError(f"{candidate_id} has no open objection, so there is nothing to reopen it for")
    if entry.status not in (POCStatus.SCORED, POCStatus.WATCHING, POCStatus.DISMISSED, POCStatus.PENDING):
        raise OpsError(f"{candidate_id} is {entry.status.value}; only a triage decision can be reopened")
    entry.status = POCStatus.PENDING
    entry.decision_reason = None
    save_entry(repo_root, entry)
    return entry


def resolve_objections(repo_root: Path, candidate_id: str, responses: dict[int, tuple[bool, str]]) -> LedgerEntry:
    """Record the Reviewer's answer to each open objection (keyed by its index in
    entry.objections), and the standing it led to. An unanswered objection is
    recorded as rejected, saying so."""
    entry = load_candidate(repo_root, candidate_id)
    after = _standing(entry)
    for index, objection in open_objections(entry):
        accepted, reason = responses.get(index, (False, "the Reviewer did not respond to this objection"))
        objection.status = "accepted" if accepted else "rejected"
        objection.response = reason.strip()
        objection.after = after
    save_entry(repo_root, entry)
    return entry
