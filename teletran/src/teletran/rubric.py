"""The scoring scale and weighted-total math (PRD §9).

The scale lives here rather than being implied by whatever a driving agent picks,
because the ranked table sorts on the weighted total: two sessions using different
scales would produce entries that silently can't be compared to each other.
"""

from __future__ import annotations

SCORE_MIN = 1.0
SCORE_MAX = 5.0
DIMENSIONS = ("relevance", "impact", "feasibility", "time_to_signal")


def out_of_range(scores: dict[str, float]) -> dict[str, float]:
    return {name: value for name, value in scores.items() if not SCORE_MIN <= value <= SCORE_MAX}


def weighted_total(scores: dict[str, float], weights: dict[str, float]) -> float:
    return sum(value * weights.get(name, 1.0) for name, value in scores.items())


def passes_relevance_gate(relevance: float, threshold: float) -> bool:
    return relevance >= threshold
