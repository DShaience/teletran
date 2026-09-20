"""Orchestrates one Collector cycle: fetch -> dedup -> update the ledger (PRD §5, §13.1)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from .. import git_ops
from ..config import ProductConfig
from ..ledger import list_entries, save_entry
from ..models import Candidate, LedgerEntry, POCStatus
from .base import Source
from ..util import is_valid_entry_id
from ..identifiers import canonical_of
from .dedup import find_duplicate_with_reason, normalize_title
from .registry import SourceStatus, resolve


class CollectionResult:
    def __init__(self) -> None:
        self.fetched = 0
        self.new = 0
        self.duplicates = 0
        self.skipped = 0
        self.excluded = 0
        self.thin = 0
        self.no_summary = 0
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.source_status: list[SourceStatus] = []

    def __repr__(self) -> str:
        return (
            f"CollectionResult(fetched={self.fetched}, new={self.new}, "
            f"duplicates={self.duplicates}, skipped={self.skipped}, "
            f"excluded={self.excluded}, thin={self.thin}, "
            f"errors={len(self.errors)}, "
            f"warnings={len(self.warnings)})"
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

    if sources is None:
        sources, result.source_status = resolve(config)
        for status in result.source_status:
            if status.state != "ready":
                # Logged, not warned: a source nobody configured isn't a degraded run,
                # but it should never be invisible either.
                _append_log(log_path, f"{now.isoformat()} SOURCE {status.state}: {status.name}")

    for source in sources:
        try:
            candidates = source.fetch(config)
        except Exception as exc:  # noqa: BLE001 -- a failing source must not abort the cycle (PRD §10).
            message = f"{now.isoformat()} ERROR source={source.name}: {exc}"
            result.errors.append(message)
            _append_log(log_path, message)
            continue

        for warning in getattr(source, "warnings", None) or []:
            # A source that degraded but still returned something (a partial page, a
            # skipped credential) must not look identical to a clean run.
            message = f"{now.isoformat()} WARNING source={source.name}: {warning}"
            result.warnings.append(message)
            _append_log(log_path, message)

        result.fetched += len(candidates)
        for candidate in candidates:
            if not is_valid_entry_id(candidate.id):
                # Part of every id comes from an external API response; a malformed
                # one would otherwise reach path-building code (PRD §18).
                message = f"{now.isoformat()} SKIPPED source={source.name} invalid id {candidate.id!r}"
                result.skipped += 1
                _append_log(log_path, message)
                continue

            summary_length = len((candidate.summary or "").strip())
            if summary_length == 0:
                # Always counted, never silently dropped: a bare repo name is hard to
                # score, but a brand-new project with no description yet is exactly the
                # early work Teletran is meant to catch.
                result.no_summary += 1
            threshold = _min_summary_chars(config, source.name)
            if threshold and summary_length < threshold:
                result.thin += 1
                _append_log(
                    log_path,
                    f"{now.isoformat()} THIN source={source.name} id={candidate.id} "
                    f"summary={summary_length} chars < {threshold}",
                )
                continue

            matched = _matched_exclusion(candidate, config.exclusions)
            if matched is not None:
                # Backstop for the sources' query-level negative terms, whose syntax
                # support and operator precedence vary by API.
                result.excluded += 1
                _append_log(
                    log_path,
                    f"{now.isoformat()} EXCLUDED source={source.name} id={candidate.id} "
                    f"matched exclusion {matched!r}",
                )
                continue

            duplicate, reason = find_duplicate_with_reason(candidate, ledger_entries)
            if duplicate is not None:
                _merge_sighting(duplicate, candidate)
                save_entry(repo_root, duplicate)
                result.duplicates += 1
                _append_log(
                    log_path,
                    f"{now.isoformat()} DUPLICATE source={source.name} id={candidate.id} "
                    f"merged into {duplicate.id} ({reason})",
                )
                continue

            entry = LedgerEntry(
                id=candidate.id,
                title=candidate.title,
                normalized_title=normalize_title(candidate.title),
                source=candidate.source,
                summary=candidate.summary,
                first_seen_at=candidate.first_seen_at,
                last_seen_at=candidate.last_seen_at,
                provenance=candidate.provenance,
                identifiers=dict(candidate.identifiers),
                canonical=canonical_of(candidate.identifiers),
                status=POCStatus.PENDING,
            )
            save_entry(repo_root, entry)
            ledger_entries.append(entry)
            result.new += 1

    summary = (
        f"{now.isoformat()} collect: fetched={result.fetched} new={result.new} "
        f"duplicates={result.duplicates} skipped={result.skipped} "
        f"excluded={result.excluded} thin={result.thin} "
        f"errors={len(result.errors)} "
        f"warnings={len(result.warnings)}"
    )
    _append_log(log_path, summary)

    # Commit protocol (PRD §13.1): commit bookkeeping after each Collector run, not
    # on every write. Logged rather than discarded so a skipped commit (e.g. HEAD on
    # the wrong branch) is visible after the fact.
    commit_status = git_ops.commit_base_branch(
        repo_root,
        f"Collector run: {summary}",
        ["poc-results/ledger", "poc-results/collector.log"],
        config.base_branch,
    )
    _append_log(log_path, f"{now.isoformat()} commit: {commit_status}")

    return result


def _append_log(log_path: Path, message: str) -> None:
    with log_path.open("a", encoding="utf-8") as f:
        f.write(message + "\n")


def _merge_sighting(entry: LedgerEntry, candidate: Candidate) -> None:
    """Fold a second venue's sighting into the entry that already exists.

    Identity is frozen: id, first_seen_at and title never change, because the id is a
    filename, a worktree path and part of a branch name, and normalized_title is the
    dedup key. Only two things improve, and both narrowly, so that the same entry
    doesn't rewrite differently depending on which venue answered first that day.
    """
    entry.last_seen_at = candidate.last_seen_at
    entry.identifiers = {**candidate.identifiers, **entry.identifiers}
    entry.canonical = canonical_of(entry.identifiers) or entry.canonical

    # An arXiv or GitHub candidate often arrives with nothing to score against; a later
    # venue's abstract is strictly better than the empty string.
    if not (entry.summary or "").strip() and (candidate.summary or "").strip():
        entry.summary = candidate.summary
    # A DOI link outlives a preprint URL, so it's worth taking -- but only that.
    if "doi.org" in (candidate.source or "") and "doi.org" not in (entry.source or ""):
        entry.source = candidate.source

    if candidate.provenance is not None:
        already = {(seen.source, seen.query) for seen in entry.also_seen}
        if (candidate.provenance.source, candidate.provenance.query) not in already:
            entry.also_seen.append(candidate.provenance)


def _min_summary_chars(config: ProductConfig, source_name: str) -> int:
    source_config = config.sources.get(source_name)
    if source_config is None or source_config.min_summary_chars is None:
        return 0
    return max(source_config.min_summary_chars, 0)


def _matched_exclusion(candidate: Candidate, exclusions: list[str]) -> str | None:
    """Whole-word, case-insensitive match against title and summary, so an exclusion
    of "face recognition" doesn't also drop "interface recognition"."""
    text = f"{candidate.title} {candidate.summary}".lower()
    for term in exclusions:
        cleaned = term.strip().lower()
        # Lookarounds rather than \b, so terms that start or end with a symbol
        # (e.g. "C++") still match.
        if cleaned and re.search(rf"(?<!\w){re.escape(cleaned)}(?!\w)", text):
            return term
    return None
