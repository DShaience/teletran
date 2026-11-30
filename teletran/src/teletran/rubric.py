"""The scoring scale and weighted-total math (PRD §9).

The scale lives here rather than being implied by whatever a driving agent picks,
because the ranked table sorts on the weighted total: two sessions using different
scales would produce entries that silently can't be compared to each other.
"""

from __future__ import annotations

from datetime import datetime, timezone

SCORE_MIN = 1.0
SCORE_MAX = 5.0
DIMENSIONS = ("relevance", "impact", "feasibility", "time_to_signal")


def out_of_range(scores: dict[str, float]) -> dict[str, float]:
    return {name: value for name, value in scores.items() if not SCORE_MIN <= value <= SCORE_MAX}


def weighted_total(scores: dict[str, float], weights: dict[str, float]) -> float:
    return sum(value * weights.get(name, 1.0) for name, value in scores.items())


CRITERIA = ("relevance", "impact", "feasibility", "time_to_signal")


def weighted_average(total: float, weights: dict[str, float]) -> float:
    """A weighted total back on the 1-5 scale, which is what autonomy.build_threshold
    is written in: 3.5 means the same thing whatever the weights are."""
    return total / sum(weights.get(name, 1.0) for name in CRITERIA)


def passes_relevance_gate(relevance: float, threshold: float) -> bool:
    return relevance >= threshold


# ------------------------------------------------------------------ evidence caps (PRD §9.2)
#
# The first live run's top three were repos that *claimed* quality: no stars, no
# benchmark, one of them "not runnable by third parties" by its own README. A model
# reading a description scores the claim. These rules are what Teletran will believe
# without corroboration, applied after the model answers, so they hold however
# persuasive the candidate's text is.

KINDS = ("method", "integration", "archive", "dataset", "other")
EVIDENCE_LEVELS = ("none", "self_reported", "corroborated")

IMPACT_CAP_BY_EVIDENCE = {"none": 2.0, "self_reported": 3.0}
# Adoption Teletran can check for itself. Peer review alone isn't on this list: a
# reviewed paper still reports its own numbers.
ADOPTION_MIN_STARS = 100
ADOPTION_MIN_FORKS = 20
ADOPTION_MIN_CITATIONS = 20
NOTEBOOK_HEAVY_SHARE = 0.5
STALE_AFTER_DAYS = 730


def adoption_signals(evidence, investigations=()) -> list[str]:
    """The checkable reasons to call a candidate's results corroborated: adoption, or
    a claim the Investigator confirmed on a page not by the authors (PRD §9.3)."""
    signals = []
    for investigation in investigations:
        for claim in investigation.claims:
            if claim.status == "confirmed" and claim.independent and claim.source:
                signals.append(f"confirmed independently at {claim.source}")
    if evidence is None:
        return signals
    repo = evidence.repo
    if repo is not None:
        if repo.stars >= ADOPTION_MIN_STARS:
            signals.append(f"{repo.stars} stars")
        if repo.forks >= ADOPTION_MIN_FORKS:
            signals.append(f"{repo.forks} forks")
    if evidence.cited_by is not None and evidence.cited_by >= ADOPTION_MIN_CITATIONS:
        signals.append(f"{evidence.cited_by} citations")
    return signals


def apply_evidence_caps(scores: dict[str, float], *, kind: str, evidence_level: str, evidence,
                        investigations=(), now=None) -> tuple[dict[str, float], str, list[str]]:
    """Returns the capped scores, the evidence level Teletran accepts, and one line
    per change. Raises ValueError for an unknown kind or level."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}; got {kind!r}")
    if evidence_level not in EVIDENCE_LEVELS:
        raise ValueError(f"evidence_level must be one of {', '.join(EVIDENCE_LEVELS)}; got {evidence_level!r}")

    capped = dict(scores)
    notes: list[str] = []

    def cap(name: str, limit: float, why: str) -> None:
        if capped[name] > limit:
            notes.append(f"{name} {capped[name]:g} -> {limit:g}: {why}")
            capped[name] = limit

    level = evidence_level
    if level == "corroborated" and not adoption_signals(evidence, investigations):
        level = "self_reported"
        notes.append("evidence corroborated -> self_reported: no adoption Teletran can check "
                     f"({ADOPTION_MIN_STARS}+ stars, {ADOPTION_MIN_FORKS}+ forks or "
                     f"{ADOPTION_MIN_CITATIONS}+ citations, or an independent confirmation)")
    if level in IMPACT_CAP_BY_EVIDENCE:
        cap("impact", IMPACT_CAP_BY_EVIDENCE[level],
            "no reported results" if level == "none" else "results are self-reported")

    if kind == "integration":
        cap("impact", 2.0, "an integration: the gain belongs to the methods underneath")
    if kind == "archive":
        cap("impact", 2.0, "an archive of a past run, not maintained for reuse")
        cap("feasibility", 2.0, "an archive of a past run, not maintained for reuse")

    repo = evidence.repo if evidence is not None else None
    if repo is not None:
        if repo.archived:
            cap("feasibility", 2.0, "the repo is archived")
        if repo.notebook_share >= NOTEBOOK_HEAVY_SHARE:
            cap("feasibility", 3.0, f"{repo.notebook_share:.0%} of the code is notebooks")
        if repo.pushed_at:
            pushed = datetime.fromisoformat(repo.pushed_at.replace("Z", "+00:00"))
            age = ((now or datetime.now(timezone.utc)) - pushed).days
            if age > STALE_AFTER_DAYS:
                cap("feasibility", 3.0, f"no push in {age} days")
    return capped, level, notes
