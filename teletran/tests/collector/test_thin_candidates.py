"""Candidates that arrive with nothing to read.

Two of twenty candidates in the trial's batch had an empty GitHub description,
leaving a bare repo name as the only thing to score against (relevance taxonomy,
bucket E). They are always counted, and dropped only when a threshold is set: a
brand-new project with no description yet is exactly the early work Teletran exists
to catch, so a silent drop would remove the best case along with the worst.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from teletran.collector.run import run_collection_cycle
from teletran.config import ProductConfig, SourceConfig
from teletran.models import Candidate


class _Source:
    name = "github"

    def __init__(self, summaries: list[str]) -> None:
        self.summaries = summaries
        self.warnings: list[str] = []

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        now = datetime.now(timezone.utc)
        return [
            Candidate(
                id=f"gh--lab--tool{index}",
                title=f"lab/tool{index}",
                source=f"https://github.com/lab/tool{index}",
                first_seen_at=now,
                last_seen_at=now,
                summary=summary,
            )
            for index, summary in enumerate(self.summaries)
        ]


def _config(**source_kwargs) -> ProductConfig:
    sources = {"github": SourceConfig(**source_kwargs)} if source_kwargs else {}
    return ProductConfig(product_name="Widget", domain_tags=["vision"], sources=sources)


def test_candidates_with_no_summary_are_counted_not_dropped(tmp_path: Path) -> None:
    source = _Source(["A real description", "", "   "])

    result = run_collection_cycle(tmp_path, _config(), sources=[source])

    assert result.new == 3, "nothing is dropped without an explicit threshold"
    assert result.no_summary == 2
    assert result.thin == 0


def test_a_threshold_drops_them_and_says_so(tmp_path: Path) -> None:
    source = _Source(["A real description, long enough to judge", "", "tiny"])

    result = run_collection_cycle(tmp_path, _config(min_summary_chars=20), sources=[source])

    assert result.new == 1
    assert result.thin == 2
    log = (tmp_path / "poc-results" / "collector.log").read_text(encoding="utf-8")
    assert "THIN source=github" in log
    assert "< 20" in log


def test_the_threshold_is_per_source(tmp_path: Path) -> None:
    """A repo with no description can't be scored; a paper's title still carries
    meaning even when its abstract is missing, so one number can't serve both."""
    source = _Source(["", "also empty"])
    config = ProductConfig(
        product_name="Widget",
        domain_tags=["vision"],
        sources={"europepmc": SourceConfig(min_summary_chars=50)},
    )

    result = run_collection_cycle(tmp_path, config, sources=[source])

    assert result.thin == 0, "a threshold on another source must not apply here"
    assert result.new == 2


def test_a_zero_threshold_keeps_everything(tmp_path: Path) -> None:
    source = _Source(["", "x"])

    result = run_collection_cycle(tmp_path, _config(min_summary_chars=0), sources=[source])

    assert result.thin == 0
    assert result.new == 2
