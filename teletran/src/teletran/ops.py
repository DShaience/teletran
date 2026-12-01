"""The operations layer (PRD §16): every validated write to the ledger.

Every caller goes through these functions: an agent node, the Selector, or a CLI
command. Each one enforces its rules, returns
a typed result on success, and raises OpsError on refusal. An OpsError's message is
written to be shown verbatim to whoever made the call, a model included, so it says
what was wrong and what would be accepted.

Nothing here reasons. Judgment arrives as arguments; this module decides only
whether those arguments are admissible.
"""

from __future__ import annotations

import re
import shlex

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import yaml

from . import brief, git_ops
from .collector.run import CollectionResult, run_collection_cycle
from .config import DEFAULT_CONFIG_FILENAME, ProductConfig, apply_brief_fields, load_config
from .ledger import list_entries, load_entry, save_entry
from .models import (
    OBJECTION_TYPES,
    Approval,
    CheckResult,
    EarlierAttempt,
    Evaluation,
    Investigation,
    LedgerEntry,
    Objection,
    PlanCheck,
    POCPlan,
    POCStatus,
    Provenance,
    ScoreBreakdown,
    ScoreHistoryEntry,
    VerifiedClaim,
)
from .references import verify_references
from .rubric import (
    SCORE_MAX,
    SCORE_MIN,
    apply_evidence_caps,
    out_of_range,
    passes_relevance_gate,
    weighted_average,
    weighted_total,
)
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

# Every POC holding a worktree. All of them count against autonomy.max_active_pocs:
# a needs-attention POC included, so failures nobody reads stop new builds.
LIVE_POC_STATUSES = (
    POCStatus.GREENLIT,
    POCStatus.PLANNED,
    POCStatus.IN_PROGRESS,
    POCStatus.AWAITING_APPROVAL,
    POCStatus.NEEDS_ATTENTION,
)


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
            "grounded in one (PRD §8.1). Draft it with `teletran brief draft`, and "
            "approve it with `teletran brief approve` once it's right."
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


def _not_for_this(entry: LedgerEntry, action: str) -> Optional[str]:
    """Why a live or finished POC can't be greenlit or rejected, or None."""
    if entry.status in LIVE_POC_STATUSES:
        return (f"{entry.id} is already {entry.status.value}. To stop it, "
                f"`teletran abandon {entry.id}`; it can't be {action} while live.")
    if entry.status in TERMINAL_OUTCOME_STATUSES:
        return f"{entry.id} already ended as {entry.status.value}; a finished POC isn't {action} again."
    return None


def reject(repo_root: Path, candidate_id: str, reason: str, *, cooldown_days: Optional[int] = None,
           now: Optional[datetime] = None) -> LedgerEntry:
    """A human veto. The Selector never picks a rejected candidate (PRD §8). With a
    cooldown it means "not now": once it passes, the candidate returns to the ranking."""
    entry = load_candidate(repo_root, candidate_id)
    refusal = _not_for_this(entry, "rejected")
    if refusal:
        raise OpsError(refusal)
    if not reason.strip():
        raise OpsError("a reason is required -- it is what a later reader has to go on.")
    if cooldown_days is not None and cooldown_days < 1:
        raise OpsError("a cooldown is a number of days, at least 1; leave it out to reject for good.")
    entry.status = POCStatus.REJECTED
    entry.decision_reason = reason.strip()
    entry.cooldown_until = ((now or datetime.now(timezone.utc)) + timedelta(days=cooldown_days)
                            if cooldown_days else None)
    save_entry(repo_root, entry)
    return entry


def release_cooldowns(repo_root: Path, now: Optional[datetime] = None) -> list[str]:
    """Rejections whose cooldown has passed go back where their score puts them."""
    now = now or datetime.now(timezone.utc)
    threshold = config_for(repo_root).relevance_threshold
    released = []
    for entry in list_entries(repo_root):
        if entry.status != POCStatus.REJECTED or entry.cooldown_until is None or entry.cooldown_until > now:
            continue
        if entry.score_history:
            relevance = entry.score_history[-1].score.relevance
            entry.status = POCStatus.SCORED if passes_relevance_gate(relevance, threshold) else POCStatus.WATCHING
        else:
            entry.status = POCStatus.PENDING
        entry.decision_reason = f"cooldown ended {now.date().isoformat()}; it was rejected: {entry.decision_reason}"
        entry.cooldown_until = None
        save_entry(repo_root, entry)
        released.append(entry.id)
    return released


def greenlight(repo_root: Path, candidate_id: str, notes: str = "", *, by: str = "human") -> GreenlightResult:
    """Choose a candidate for building: isolates it in its own worktree and branch (or
    a workspace copy without git), never touching the main working tree.

    The Selector greenlights only `scored` candidates. A person may also overrule the
    relevance gate (`watching`) or their own veto (`rejected`)."""
    entry = load_candidate(repo_root, candidate_id)
    refusal = _not_for_this(entry, "greenlit")
    if refusal:
        raise OpsError(refusal)
    allowed = (POCStatus.SCORED,) if by == "selector" else (POCStatus.SCORED, POCStatus.WATCHING, POCStatus.REJECTED)
    if entry.status == POCStatus.PENDING:
        raise OpsError(f"{candidate_id} hasn't been reviewed yet; `teletran run` scores it first.")
    if entry.status == POCStatus.DISMISSED:
        raise OpsError(f"{candidate_id} was dismissed ({entry.decision_reason}). Only a scored candidate is built.")
    if entry.status not in allowed:
        raise OpsError(f"{candidate_id} is {entry.status.value}; the Selector builds only scored candidates.")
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
    entry.selected_by = by
    entry.cooldown_until = None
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


def report_outcome(repo_root: Path, candidate_id: str, evaluation: Evaluation) -> OutcomeResult:
    """Record a POC's final outcome (PRD §12.4): the evaluation joins the entry,
    report.md is written, the worktree is reclaimed (its branch kept) and the ledger
    committed. Only a built POC awaiting evaluation gets an outcome."""
    entry = load_candidate(repo_root, candidate_id)
    if evaluation.status not in FINAL_OUTCOMES:
        raise OpsError(f"status must be one of: {', '.join(FINAL_OUTCOMES)}")
    if evaluation.recommendation not in RECOMMENDATIONS:
        raise OpsError(f"recommendation must be one of: {', '.join(RECOMMENDATIONS)}")
    if not awaiting_evaluation(entry):
        raise OpsError(f"{candidate_id} is {entry.status.value}"
                       + (" and still building" if entry.status == POCStatus.IN_PROGRESS else "")
                       + "; only a built POC awaiting evaluation gets an outcome")
    try:
        plan = load_plan(repo_root, entry)
    except OpsError:
        plan = None

    entry.evaluations.append(evaluation)
    entry.eval_round += 1
    entry.status = POCStatus(evaluation.status)
    entry.outcome_summary = evaluation.summary.strip()
    entry.recommendation = evaluation.recommendation
    entry.builder_feedback = None
    report_path = repo_root / "poc-results" / candidate_id / "report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_report(entry, plan, evaluation), encoding="utf-8")
    entry.report_path = report_path.relative_to(repo_root).as_posix()

    # The worktree goes (its .deps can be gigabytes); the branch, with everything
    # committed, stays. What the checks wrote is committed to the branch first.
    if entry.isolation_path and Path(entry.isolation_path).exists():
        worktree = Path(entry.isolation_path)
        try:
            if entry.isolation_mode == "branch":
                git_ops.commit_poc_step(repo_root, worktree, f"Evaluation round {evaluation.round}: the checks' outputs")
            git_ops.remove_poc_isolation(repo_root, entry.isolation_mode or "branch", worktree,
                                         discard_uncommitted=True)
            entry.isolation_path = None
            entry.isolation_mode = None
        except Exception as exc:  # noqa: BLE001 -- the outcome stands; the worktree can go by hand
            entry.decision_reason = f"the worktree at {worktree} couldn't be removed: {exc}"
    save_entry(repo_root, entry)

    config = config_for(repo_root)
    commit_status = git_ops.commit_base_branch(
        repo_root,
        f"Report outcome for {candidate_id}: {evaluation.status}",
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


# ------------------------------------------------------------------ the Selector (PRD §8)


@dataclass
class Selection:
    chosen: list[GreenlightResult] = field(default_factory=list)
    stopped: str = ""
    """Why selection chose what it did, in a line a person reads."""
    active: int = 0
    slots: int = 0
    eligible: list[str] = field(default_factory=list)
    passed_over: list[tuple[str, str]] = field(default_factory=list)
    """The best candidates that weren't eligible, with why, so a near miss is visible."""
    released: list[str] = field(default_factory=list)


def select_for_build(repo_root: Path, now: Optional[datetime] = None) -> Selection:
    """Deterministic selection: no model decides what gets built. A candidate is
    eligible when it is `scored`, its score is not stale, it is not in cooldown, and
    its weighted average reaches autonomy.build_threshold. Eligible candidates are
    taken in ranked order, as far as the caps allow."""
    now = now or datetime.now(timezone.utc)
    config = config_for(repo_root)
    autonomy = config.autonomy
    result = Selection()
    if not autonomy.enabled:
        result.stopped = "paused (autonomy.enabled is false; `teletran resume` turns it back on)"
        return result
    result.released = release_cooldowns(repo_root, now)

    entries = list_entries(repo_root)
    result.active = sum(1 for e in entries if e.status in LIVE_POC_STATUSES)
    result.slots = max(0, min(autonomy.max_builds_per_cycle, autonomy.max_active_pocs - result.active))
    approved = brief.latest_approved(repo_root)
    current = approved.brief_version if approved else None
    ranked = sorted((e for e in entries if e.status == POCStatus.SCORED and e.score_history),
                    key=lambda e: e.score_history[-1].score.weighted_total, reverse=True)
    averages = {}
    for entry in ranked:
        average = weighted_average(entry.score_history[-1].score.weighted_total, config.rubric_weights)
        averages[entry.id] = average
        if brief.is_stale(entry, current):
            why = "its score predates the current brief"
        elif entry.cooldown_until is not None and entry.cooldown_until > now:
            why = f"in cooldown until {entry.cooldown_until.date().isoformat()}"
        elif average < autonomy.build_threshold:
            why = f"average {average:.2f} is below the build threshold {autonomy.build_threshold:g}"
        else:
            result.eligible.append(entry.id)
            continue
        if len(result.passed_over) < 3:
            result.passed_over.append((entry.id, why))

    if result.slots == 0:
        result.stopped = (f"no free slot: {result.active} active POC(s), autonomy.max_active_pocs is "
                          f"{autonomy.max_active_pocs}" if autonomy.max_builds_per_cycle
                          else "autonomy.max_builds_per_cycle is 0")
        return result
    if not result.eligible:
        result.stopped = "nothing eligible"
        return result
    for rank, entry_id in enumerate(result.eligible[:result.slots], 1):
        try:
            chosen = greenlight(repo_root, entry_id, by="selector", notes=(
                f"selected: average {averages[entry_id]:.2f} >= threshold {autonomy.build_threshold:g}, "
                f"eligible #{rank}"))
        except OpsError as exc:
            # An isolation failure is the machine's problem, not the next candidate's turn.
            result.stopped = f"could not greenlight {entry_id}: {exc}"
            return result
        result.chosen.append(chosen)
    result.stopped = f"selected {len(result.chosen)} of {len(result.eligible)} eligible"
    return result


# ------------------------------------------------------------------ plans (PRD §12.3)

# Programs that succeed whatever happened: a check made only of these measures nothing.
CANNOT_FAIL = {"true", ":", "echo", "printf", "exit", "cd", "sleep"}
MAX_STEPS = 15
MAX_CHECKS = 8
DEPENDENCY = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?(?:\[[A-Za-z0-9._,-]+\])?"
    r"(?:\s*(?:==|>=|<=|~=|!=|>|<)\s*[A-Za-z0-9.*+!_-]+(?:\s*,\s*(?:==|>=|<=|~=|!=|>|<)\s*[A-Za-z0-9.*+!_-]+)*)?$"
)


def check_problem(command: str) -> Optional[str]:
    """Why a success check's exit code wouldn't mean what it says, or None.

    The check is the one thing the Evaluator trusts mechanically, so the exit code
    must be the command's own: nothing may mask a failure (`||`, a later `;`, a
    pipeline into `tee`, `&`), and it must run something that can fail."""
    text = (command or "").strip()
    if not text:
        return "is empty"
    if "\n" in text or "\r" in text:
        return "spans several lines; write one command line, joining commands with &&"
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError as exc:
        return f"doesn't parse as a shell command ({exc})"
    parts: list[list[str]] = [[]]
    for index, token in enumerate(tokens):
        if token == "||":
            return "uses ||, which turns a failure into a pass"
        if token in (";", ";;", "&"):
            if index == len(tokens) - 1 and token != "&":
                continue  # a trailing ; changes nothing
            if token == "&":
                return "runs in the background with &, so it exits 0 before anything is checked"
            return "has commands after ;, and only the last one's exit code would count; join them with &&"
        if token in ("|", "|&"):
            return ("pipes into another command, whose exit code would replace this one's; "
                    "to check what it prints, set expect_output instead")
        if token == "&&":
            parts.append([])
        elif token not in ("(", ")"):
            parts[-1].append(token)
    programs = []
    for part in parts:
        words = [w for w in part if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)]  # skip FOO=bar
        if not words:
            return "has an empty command between &&"
        programs.append(words[0])
    if all(program in CANNOT_FAIL for program in programs):
        return f"can't fail: {' && '.join(programs)} always succeeds"
    return None


def plan_problems(raw: dict, budget_limit: int) -> list[str]:
    """Every reason a plan would be refused, so the Planner fixes them in one pass."""
    problems = []
    for name in ("hypothesis", "approach"):
        if not str(raw.get(name) or "").strip():
            problems.append(f"{name} is empty")
    steps = [str(s).strip() for s in raw.get("steps") or [] if str(s).strip()]
    if not steps:
        problems.append("steps is empty")
    elif len(steps) > MAX_STEPS:
        problems.append(f"{len(steps)} steps; at most {MAX_STEPS}. A POC this big needs a smaller first question.")
    checks = raw.get("success_criteria") or []
    if not checks:
        problems.append("there is no success criterion: a POC needs at least one runnable check")
    elif len(checks) > MAX_CHECKS:
        problems.append(f"{len(checks)} success criteria; at most {MAX_CHECKS}")
    for number, item in enumerate(checks, 1):
        item = item if isinstance(item, dict) else {}
        if not str(item.get("description") or "").strip():
            problems.append(f"success criterion {number} has no description")
        why = check_problem(str(item.get("check") or ""))
        if why:
            problems.append(f"success criterion {number}'s check {item.get('check')!r} {why}")
        expect = item.get("expect_output")
        if expect:
            try:
                re.compile(str(expect))
            except re.error as exc:
                problems.append(f"success criterion {number}'s expect_output isn't a valid regex ({exc})")
    for dependency in raw.get("dependencies") or []:
        if not DEPENDENCY.match(str(dependency).strip()):
            problems.append(f"dependency {dependency!r} isn't a PyPI name (optionally with a version); "
                            "URLs and paths can't be checked before install")
    try:
        budget = int(raw.get("budget_minutes"))
    except (TypeError, ValueError):
        budget = 0
    if not 1 <= budget <= budget_limit:
        problems.append(f"budget_minutes must be between 1 and builder_budget_minutes ({budget_limit})")
    return problems


@dataclass
class PlanResult:
    entry: LedgerEntry
    plan: POCPlan
    path: Path


def plan_file(repo_root: Path, candidate_id: str, version: int) -> Path:
    name = "plan.yaml" if version == 1 else f"plan.v{version}.yaml"
    return repo_root / "poc-results" / candidate_id / name


def submit_plan(repo_root: Path, candidate_id: str, raw: dict, *, run_id: str = "",
                revision_reason: Optional[str] = None) -> PlanResult:
    """Store the Planner's plan and move the POC to `planned`. A plan file is never
    overwritten: a revision before the build starts is plan.v<n>.yaml with its
    reason, and once the build starts the plan is fixed (PRD §12.3)."""
    entry = load_candidate(repo_root, candidate_id)
    if entry.status == POCStatus.PLANNED:
        if not (revision_reason or "").strip():
            raise OpsError(f"{candidate_id} already has a plan; a revision needs a reason.")
    elif entry.status != POCStatus.GREENLIT:
        raise OpsError(f"{candidate_id} is {entry.status.value}; only a greenlit POC is planned, "
                       "and a plan is fixed once the build starts.")
    config = config_for(repo_root)
    problems = plan_problems(raw, config.builder_budget_minutes)
    if problems:
        raise OpsError("the plan was refused:\n- " + "\n- ".join(problems))
    version = 1
    while plan_file(repo_root, candidate_id, version).exists():
        version += 1
    approved = brief.latest_approved(repo_root)
    plan = POCPlan(
        id=candidate_id, version=version, at=datetime.now(timezone.utc), run_id=run_id,
        brief_version=approved.brief_version if approved else None,
        hypothesis=str(raw["hypothesis"]).strip(), approach=str(raw["approach"]).strip(),
        steps=[str(s).strip() for s in raw["steps"] if str(s).strip()],
        success_criteria=[PlanCheck(description=str(c["description"]).strip(), check=str(c["check"]).strip(),
                                    expect_output=(str(c["expect_output"]) if c.get("expect_output") else None))
                          for c in raw["success_criteria"]],
        kill_criteria=_clean_list(raw.get("kill_criteria") or []),
        dependencies=_clean_list(raw.get("dependencies") or []),
        budget_minutes=int(raw["budget_minutes"]),
        revision_reason=(revision_reason or "").strip() or None,
    )
    path = plan_file(repo_root, candidate_id, version)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(plan.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
                    encoding="utf-8")
    entry.status = POCStatus.PLANNED
    entry.plan_path = path.relative_to(repo_root).as_posix()
    save_entry(repo_root, entry)
    return PlanResult(entry=entry, plan=plan, path=path)


def mark_needs_attention(repo_root: Path, candidate_id: str, reason: str) -> LedgerEntry:
    """A hard failure nobody can classify: halts that POC, surfaced by status, never
    retried in a loop (PRD §15)."""
    entry = load_candidate(repo_root, candidate_id)
    if entry.status not in LIVE_POC_STATUSES:
        raise OpsError(f"{candidate_id} is {entry.status.value}, not a live POC")
    entry.status = POCStatus.NEEDS_ATTENTION
    entry.decision_reason = reason.strip() or "unspecified failure"
    save_entry(repo_root, entry)
    return entry


def rebuild_poc(repo_root: Path, candidate_id: str, note: str) -> LedgerEntry:
    """A person sends a needs-attention POC back to the Builder for one fresh round
    (PRD §15): a new thread, starting from what is committed, carrying their note and
    the Evaluator's last feedback. The round counts against max_eval_rounds, so once
    those are spent the Evaluator reaches an outcome rather than retrying."""
    entry = load_candidate(repo_root, candidate_id)
    if entry.status != POCStatus.NEEDS_ATTENTION:
        raise OpsError(f"{candidate_id} is {entry.status.value}; only a needs-attention POC can be rebuilt")
    if not note.strip():
        raise OpsError("a note is required: it is what the Builder starts from")
    if not entry.plan_path or not entry.build_started_at:
        raise OpsError(f"{candidate_id} never started building; there is nothing to rebuild")
    if not entry.isolation_path or not Path(entry.isolation_path).is_dir():
        raise OpsError(f"{candidate_id}'s worktree is gone ({entry.isolation_path}); abandon it instead")
    entry.status = POCStatus.IN_PROGRESS
    entry.eval_round += 1
    entry.rebuild_note = note.strip()
    entry.built_at = None
    entry.decision_reason = f"sent back for a fresh round: {note.strip()}"
    save_entry(repo_root, entry)
    return entry


REVISITABLE = (POCStatus.COMPLETED_FAIL, POCStatus.INCONCLUSIVE, POCStatus.KILLED_EARLY)


def revisit_poc(repo_root: Path, candidate_id: str, note: str) -> LedgerEntry:
    """A person sends a finished POC back for another attempt at the same plan
    (the Evaluator's `revisit-later`). The attempt is recorded and its report kept as
    report.attempt<n>.md; its branch stays. The new attempt starts from the base
    branch on a branch of its own, with the full round count, and the Builder is told
    how the last attempt ended."""
    entry = load_candidate(repo_root, candidate_id)
    if entry.status not in REVISITABLE:
        raise OpsError(f"{candidate_id} is {entry.status.value}; only a POC that ended "
                       f"{', '.join(s.value for s in REVISITABLE)} can be revisited")
    if not note.strip():
        raise OpsError("a note is required: it is what the Builder starts from")
    if not entry.plan_path or not (repo_root / entry.plan_path).is_file():
        raise OpsError(f"{candidate_id} has no plan on disk to build again")
    if entry.isolation_path and Path(entry.isolation_path).exists():
        raise OpsError(f"{candidate_id} still has a worktree at {entry.isolation_path}; remove it first")
    attempt = len(entry.earlier_attempts) + 1
    report = None
    if entry.report_path and (repo_root / entry.report_path).is_file():
        kept = (repo_root / entry.report_path).with_name(f"report.attempt{attempt}.md")
        (repo_root / entry.report_path).replace(kept)
        report = kept.relative_to(repo_root).as_posix()
    config = config_for(repo_root)
    try:
        mode, branch_name, path = git_ops.isolate_poc(repo_root, f"{candidate_id}-a{attempt + 1}",
                                                      slugify(entry.title), config.base_branch)
    except Exception as exc:  # noqa: BLE001 -- any isolation failure is a refusal, not a crash.
        if report:
            (repo_root / report).replace(repo_root / entry.report_path)
        raise OpsError(f"could not isolate {candidate_id!r}: {exc}") from exc
    entry.earlier_attempts.append(EarlierAttempt(
        attempt=attempt, branch=entry.branch, status=entry.status.value, recommendation=entry.recommendation,
        summary=entry.outcome_summary or "", rounds=entry.eval_round, build_minutes=entry.build_minutes,
        report_path=report, revisited_at=datetime.now(timezone.utc), note=note.strip()))
    entry.status = POCStatus.PLANNED
    entry.isolation_mode, entry.isolation_path, entry.branch = mode, str(path), branch_name or None
    entry.greenlit_at, entry.selected_by = datetime.now(timezone.utc), "human"
    entry.build_started_at = entry.built_at = None
    entry.build_stop_reason = entry.build_summary = None
    entry.build_steps, entry.build_minutes, entry.build_installed = 0, 0.0, {}
    entry.eval_round, entry.builder_feedback, entry.rebuild_note = 0, None, None
    entry.evaluations = []
    entry.outcome_summary = entry.recommendation = entry.report_path = None
    entry.decision_reason = f"revisited for attempt {attempt + 1}: {note.strip()}"
    save_entry(repo_root, entry)
    return entry


# ------------------------------------------------------------------ building (PRD §14)


def start_build(repo_root: Path, candidate_id: str) -> LedgerEntry:
    entry = load_candidate(repo_root, candidate_id)
    if entry.status != POCStatus.PLANNED or not entry.plan_path:
        raise OpsError(f"{candidate_id} is {entry.status.value}; only a planned POC starts building")
    entry.status = POCStatus.IN_PROGRESS
    entry.build_started_at = datetime.now(timezone.utc)
    save_entry(repo_root, entry)
    return entry


def load_plan(repo_root: Path, entry: LedgerEntry) -> POCPlan:
    if not entry.plan_path:
        raise OpsError(f"{entry.id} has no plan")
    return POCPlan.model_validate(yaml.safe_load((repo_root / entry.plan_path).read_text(encoding="utf-8")))


def record_build(repo_root: Path, candidate_id: str, *, stop_reason: str, summary: str, steps: int,
                 minutes: float = 0.0, installed: Optional[dict[str, str]] = None) -> LedgerEntry:
    """The Builder's round stopped: finished, or out of steps or time. Either way the
    Evaluator runs the plan's checks next; what a budget stop built may still pass.
    Steps and minutes are the round's, and add up across rounds."""
    entry = load_candidate(repo_root, candidate_id)
    if entry.status != POCStatus.IN_PROGRESS:
        raise OpsError(f"{candidate_id} is {entry.status.value}, not in progress")
    entry.built_at = datetime.now(timezone.utc)
    entry.build_stop_reason = stop_reason
    entry.build_summary = summary.strip()
    entry.build_steps += steps
    entry.build_minutes = round(entry.build_minutes + minutes, 1)
    entry.build_installed.update(installed or {})
    save_entry(repo_root, entry)
    return entry


# --------------------------------------------------------------------------- evaluation

FINAL_OUTCOMES = ("completed-pass", "completed-fail", "inconclusive", "killed-early")
RECOMMENDATIONS = ("promote", "revisit-later", "drop", "needs-bigger-poc")


def awaiting_evaluation(entry: LedgerEntry) -> bool:
    return entry.status == POCStatus.IN_PROGRESS and entry.built_at is not None


def check_verdict(verdict: dict, checks: list[CheckResult], kill_criteria: list[str], rounds_left: int) -> list[str]:
    """Why the Evaluator's verdict can't stand, every reason at once (PRD §6: it judges
    against real command output). The model may judge a passing check hollow; it may
    never call a failing check a pass."""
    problems = []
    status = verdict.get("status")
    if status not in (*FINAL_OUTCOMES, "retry"):
        problems.append(f"status must be one of {', '.join(FINAL_OUTCOMES)} or retry")
    weakened = verdict.get("weakened_checks") or []
    for item in weakened:
        if not 1 <= int(item.get("check", 0)) <= len(checks):
            problems.append(f"weakened_checks names check {item.get('check')}; the checks are numbered 1-{len(checks)}")
    kills = verdict.get("kill_criteria") or []
    for item in kills:
        if not 1 <= int(item.get("criterion", 0)) <= len(kill_criteria):
            problems.append(f"kill_criteria names criterion {item.get('criterion')}; the plan has "
                            f"{len(kill_criteria)} (numbered from 1)")
    if status == "completed-pass":
        failed = [f"check {i} ({'timed out' if c.timed_out else f'exit {c.exit_code}'}"
                  + (", output didn't match expect_output" if c.output_matched is False else "") + ")"
                  for i, c in enumerate(checks, 1) if not c.passed]
        if failed:
            problems.append("completed-pass needs every check to pass, and " + "; ".join(failed)
                            + " didn't. Choose completed-fail, inconclusive, killed-early or retry.")
        if weakened:
            problems.append("completed-pass can't stand with a check you judged weakened")
    if status == "killed-early" and not any(item.get("hit") for item in kills):
        problems.append("killed-early needs a kill criterion marked hit, with its evidence")
    if status == "retry":
        if rounds_left <= 0:
            problems.append("no Builder rounds are left (autonomy.max_eval_rounds); choose a final status")
        if not str(verdict.get("feedback") or "").strip():
            problems.append("retry needs feedback: what the Builder should do differently")
    elif verdict.get("recommendation") not in RECOMMENDATIONS:
        problems.append(f"recommendation must be one of {', '.join(RECOMMENDATIONS)}")
    elif verdict.get("recommendation") == "promote" and status != "completed-pass":
        problems.append("only a completed-pass can be recommended for promotion")
    elif verdict.get("recommendation") == "drop" and status == "inconclusive":
        # Seen live: three rounds that never got a measurement, recommended "drop".
        problems.append("an inconclusive POC never tested the idea, so it can't justify drop: choose "
                        "needs-bigger-poc or revisit-later")
    if not str(verdict.get("summary") or "").strip():
        problems.append("summary is empty")
    return problems


def return_to_builder(repo_root: Path, candidate_id: str, evaluation: Evaluation) -> LedgerEntry:
    """The Evaluator sent the POC back: the next run's Builder round starts on its feedback."""
    entry = load_candidate(repo_root, candidate_id)
    if not awaiting_evaluation(entry):
        raise OpsError(f"{candidate_id} isn't built and awaiting evaluation")
    config = config_for(repo_root)
    if entry.eval_round >= config.autonomy.max_eval_rounds:
        raise OpsError(f"{candidate_id} has used its {config.autonomy.max_eval_rounds} Builder retries")
    entry.evaluations.append(evaluation)
    entry.eval_round += 1
    entry.builder_feedback = evaluation.feedback.strip()
    entry.rebuild_note = None
    entry.built_at = None
    save_entry(repo_root, entry)
    return entry


def _fence(text: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{text.rstrip()}\n{fence}"


def render_report(entry: LedgerEntry, plan: Optional[POCPlan], evaluation: Evaluation) -> str:
    """poc-results/<id>/report.md (PRD §12.4), from the final evaluation."""
    weakened = evaluation.weakened
    lines = [f"# {entry.title}", "",
             f"**Status:** {evaluation.status}  ",
             f"**Recommendation:** {evaluation.recommendation}  ",
             f"**Source:** {entry.source}", "",
             "## Summary", "", evaluation.summary.strip(), ""]
    if plan is not None:
        lines += ["## Hypothesis", "", plan.hypothesis.strip(), ""]
    lines += ["## Success criteria", ""]
    for i, check in enumerate(evaluation.checks, 1):
        result = "timed out" if check.timed_out else f"exit {check.exit_code}"
        if check.output_matched is not None:
            result += ", output " + ("matched" if check.output_matched else "did NOT match") + \
                      f" `{check.expect_output}`"
        verdict = "pass" if check.passed else "fail"
        if str(i) in weakened:
            verdict += f"; judged weakened by the Evaluator: {weakened[str(i)]}"
        lines += [f"### {i}. {check.description}", "", f"`{check.check}`: {result} ({verdict}, "
                  f"{check.seconds:.0f}s)", "", _fence(check.excerpt or "(no output)"), ""]
    if evaluation.kill_criteria:
        lines += ["## Kill criteria", ""]
        lines += [f"- {'**hit**' if k.hit else 'not hit'}: {k.criterion}. {k.evidence}".rstrip()
                  for k in evaluation.kill_criteria]
        lines.append("")
    if evaluation.analysis.strip():
        lines += ["## The Evaluator's analysis", "", evaluation.analysis.strip(), ""]
    earlier = [e for e in entry.evaluations if e is not evaluation]
    if earlier:
        lines += ["## Earlier rounds", ""]
        for e in earlier:
            passed = sum(c.passed for c in e.checks)
            lines.append(f"- Round {e.round}: {passed}/{len(e.checks)} check(s) passed; sent back: "
                         f"{' '.join(e.feedback.split())}")
        lines.append("")
    if entry.earlier_attempts:
        lines += ["## Earlier attempts", ""]
        for a in entry.earlier_attempts:
            lines.append(f"- Attempt {a.attempt}: {a.status}, {a.recommendation or 'no recommendation'}; "
                         f"branch `{a.branch}`; report `{a.report_path}`. {' '.join(a.summary.split())} "
                         f"Revisited: {' '.join(a.note.split())}")
        lines.append("")
    lines += ["## Budget and provenance", "",
              f"- Builder: {entry.build_steps} step(s), {entry.build_minutes:g} minute(s) over "
              f"{entry.eval_round} round(s); the last stopped because: {entry.build_stop_reason}",
              f"- Plan: `{entry.plan_path}`" + (f", budget {plan.budget_minutes} minutes a round" if plan else ""),
              f"- Branch: `{entry.branch}`" if entry.branch else "- Branch: none (a workspace copy)",
              f"- Trace: `teletran trace {evaluation.run_id}`"]
    if entry.build_installed:
        def key(name: str) -> str:
            return re.sub(r"[-_.]+", "-", name).lower()

        wanted = {key(re.split(r"[\s\[<>=!~;]", d, maxsplit=1)[0]) for d in (plan.dependencies if plan else [])}
        named = [f"{n}=={v}" for n, v in sorted(entry.build_installed.items()) if key(n) in wanted]
        lines.append(f"- Installed: {', '.join(named) or 'see the trace'} "
                     f"({len(entry.build_installed)} packages in the environment)")
    lines += ["", "Read the diff on the branch before promoting anything: the Builder wrote the code "
              "its checks run (PRD §14.5).", ""]
    return "\n".join(lines)


def approvals_dir(repo_root: Path) -> Path:
    return repo_root / "poc-results" / "approvals"


def _approval_path(repo_root: Path, approval_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9._-]+-\d+", approval_id or ""):
        raise OpsError(f"{approval_id!r} isn't an approval id; `teletran approvals` lists them")
    return approvals_dir(repo_root) / f"{approval_id}.yaml"


def _save_approval(repo_root: Path, approval: Approval) -> None:
    path = _approval_path(repo_root, approval.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(approval.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
                    encoding="utf-8")


def list_approvals(repo_root: Path, poc_id: Optional[str] = None) -> list[Approval]:
    directory = approvals_dir(repo_root)
    if not directory.is_dir():
        return []
    found = [Approval.model_validate(yaml.safe_load(p.read_text(encoding="utf-8"))) for p in directory.glob("*.yaml")]
    found = [a for a in found if poc_id is None or a.poc_id == poc_id]
    return sorted(found, key=lambda a: a.requested_at)


def request_external_action(repo_root: Path, candidate_id: str, *, kind: str, detail: str, why: str,
                            call_id: str, run_id: str = "") -> Approval:
    """Queues a request for a person and moves the POC to awaiting-approval. The same
    tool call asks only once: a resumed run that re-enters the request finds it."""
    entry = load_candidate(repo_root, candidate_id)
    if entry.status not in (POCStatus.IN_PROGRESS, POCStatus.AWAITING_APPROVAL):
        raise OpsError(f"{candidate_id} is {entry.status.value}; only a POC being built can ask")
    if not detail.strip():
        raise OpsError("say what is needed: the URL, the package, or the host")
    existing = list_approvals(repo_root, candidate_id)
    approval = next((a for a in existing if call_id and a.call_id == call_id), None)
    if approval is None:
        approval = Approval(id=f"{candidate_id}-{len(existing) + 1}", poc_id=candidate_id, kind=kind.strip() or "other",
                            detail=detail.strip(), why=why.strip(), call_id=call_id, run_id=run_id,
                            requested_at=datetime.now(timezone.utc))
        _save_approval(repo_root, approval)
    if approval.status == "pending" and entry.status != POCStatus.AWAITING_APPROVAL:
        entry.status = POCStatus.AWAITING_APPROVAL
        save_entry(repo_root, entry)
    return approval


def decide_external_action(repo_root: Path, approval_id: str, *, approved: bool, reason: str = "") -> Approval:
    """`teletran approve` / `deny`. A decision is final; the next run resumes the POC."""
    path = _approval_path(repo_root, approval_id)
    if not path.exists():
        raise OpsError(f"no approval {approval_id!r}; `teletran approvals` lists them")
    approval = Approval.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if approval.status != "pending":
        raise OpsError(f"{approval_id} was already {approval.status}")
    if not approved and not reason.strip():
        raise OpsError("a denial needs a reason: the Builder is told it, and works around it")
    approval.status = "approved" if approved else "denied"
    approval.reason = reason.strip()
    approval.decided_at = datetime.now(timezone.utc)
    _save_approval(repo_root, approval)
    return approval


def resume_after_approval(repo_root: Path, candidate_id: str) -> LedgerEntry:
    entry = load_candidate(repo_root, candidate_id)
    if entry.status == POCStatus.AWAITING_APPROVAL:
        entry.status = POCStatus.IN_PROGRESS
        save_entry(repo_root, entry)
    return entry
