"""Orchestrates one Collector cycle: fetch -> dedup -> update the ledger (PRD §5, §13.1)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .. import git_ops
from ..config import ProductConfig
from ..ledger import list_entries, save_entry
from ..models import LedgerEntry, POCStatus
from .base import Source
from .dedup import find_duplicate, normalize_title
from .sources.arxiv import ArxivSource
from .sources.github import GitHubSource
from .sources.repo_issues import RepoIssuesSource
from .sources.web import HackerNewsSource

DEFAULT_SOURCES: list[Source] = [
    GitHubSource(),
    ArxivSource(),
    RepoIssuesSource(),
    HackerNewsSource(),
]


class CollectionResult:
    def __init__(self) -> None:
        self.fetched = 0
        self.new = 0
        self.duplicates = 0
        self.errors: list[str] = []

    def __repr__(self) -> str:
        return (
            f"CollectionResult(fetched={self.fetched}, new={self.new}, "
            f"duplicates={self.duplicates}, errors={len(self.errors)})"
        )


def run_collection_cycle(
    repo_root: Path,
    config: ProductConfig,
    sources: list[Source] | None = None,
) -> CollectionResult:
    result = CollectionResult()
    ledger_entries = list_entries(repo_root)
    now = datetime.now(timezone.utc)

    log_path = repo_root / "poc-results" / "collector.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    for source in sources if sources is not None else DEFAULT_SOURCES:
        try:
            candidates = source.fetch(config)
        except Exception as exc:  # noqa: BLE001 -- a failing source must not abort the cycle (PRD §10).
            message = f"{now.isoformat()} ERROR source={source.name}: {exc}"
            result.errors.append(message)
            _append_log(log_path, message)
            continue

        result.fetched += len(candidates)
        for candidate in candidates:
            duplicate = find_duplicate(candidate, ledger_entries)
            if duplicate is not None:
                duplicate.last_seen_at = candidate.last_seen_at
                save_entry(repo_root, duplicate)
                result.duplicates += 1
                continue

            entry = LedgerEntry(
                id=candidate.id,
                title=candidate.title,
                normalized_title=normalize_title(candidate.title),
                source=candidate.source,
                first_seen_at=candidate.first_seen_at,
                last_seen_at=candidate.last_seen_at,
                status=POCStatus.PENDING,
            )
            save_entry(repo_root, entry)
            ledger_entries.append(entry)
            result.new += 1

    summary = (
        f"{now.isoformat()} collect: fetched={result.fetched} new={result.new} "
        f"duplicates={result.duplicates} errors={len(result.errors)}"
    )
    _append_log(log_path, summary)

    # Commit protocol (PRD §13.1): commit bookkeeping after each Collector run, not
    # on every write. A no-op outside a git repo.
    git_ops.commit_base_branch(
        repo_root,
        f"Collector run: {summary}",
        ["poc-results/ledger", "poc-results/collector.log"],
    )

    return result


def _append_log(log_path: Path, message: str) -> None:
    with log_path.open("a", encoding="utf-8") as f:
        f.write(message + "\n")
