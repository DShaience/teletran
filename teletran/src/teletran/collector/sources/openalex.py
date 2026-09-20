"""OpenAlex source: embedding search over 250M+ works, across every field.

The one source that matches on *meaning* rather than keywords, which is why it was
the first thing in this project to return genuinely domain-specific work for a narrow
query where GitHub kept returning generic computer vision. It needs a free API key
(OpenAlex made keys mandatory in February 2026) and runs at one request per second.

Two behaviours worth knowing, both found by testing rather than reading:
semantic search rejects `from_publication_date` and accepts only `publication_year`,
and a semantic query with no date filter happily returns papers from the 1990s.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from ...config import ProductConfig
from ...models import Candidate, Provenance
from ...identifiers import clean
from ...util import is_valid_entry_id
from ..http import get_json

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
MAX_RESULTS = 25
RECENCY_WINDOW_YEARS = 1
MIN_INTERVAL_SECONDS = 1.0
"""Semantic search is capped at one request per second, and says so in a 429."""
SELECT_FIELDS = (
    "id,display_name,publication_date,relevance_score,abstract_inverted_index,"
    "primary_location,doi,ids"
)


class OpenAlexKeyMissing(RuntimeError):
    """Raised when no key is configured. OpenAlex cannot be queried without one."""


def build_semantic_query(config: ProductConfig) -> str:
    """A sentence, not keywords: the query is embedded and compared by meaning, so the
    product's own description outperforms a bag of tags when there is one."""
    description = (config.description or "").strip()
    tags = ", ".join(tag.strip() for tag in config.domain_tags if tag.strip())
    if description and tags:
        return f"{description}. Specifically: {tags}"
    return description or tags


def reconstruct_abstract(inverted_index: dict[str, list[int]] | None) -> str:
    """OpenAlex stores abstracts as a word -> positions map for copyright reasons.

    Coverage is partial (roughly half of recent records in spot checks), so a missing
    abstract is normal and leaves the title to speak for the candidate.
    """
    if not inverted_index:
        return ""
    positioned = sorted(
        (position, word) for word, positions in inverted_index.items() for position in positions
    )
    return " ".join(word for _, word in positioned)


class OpenAlexSource:
    name = "openalex"

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        self.warnings = []
        query = build_semantic_query(config)
        if not query:
            return []

        source_config = config.sources.get(self.name)
        limit = MAX_RESULTS
        if source_config and source_config.max_results is not None:
            limit = max(source_config.max_results, 1)
        token_env = (source_config.token_env if source_config else None) or "OPENALEX_API_KEY"
        key = os.environ.get(token_env, "").strip()
        if not key:
            raise OpenAlexKeyMissing(
                f"no API key in {token_env}. OpenAlex requires one (free, self-serve at "
                "openalex.org); without it this source cannot run."
            )

        now = datetime.now(timezone.utc)
        earliest_year = now.year - RECENCY_WINDOW_YEARS
        payload = get_json(
            OPENALEX_WORKS_URL,
            params={
                "search.semantic": query,
                # from_publication_date is rejected alongside semantic search; only
                # publication_year is supported, and without it a semantic query returns
                # decades-old work ranked purely by similarity.
                "filter": f"publication_year:>{earliest_year - 1}",
                "per_page": limit,
                "select": SELECT_FIELDS,
            },
            headers={"Authorization": f"Bearer {key}"},
            min_interval=MIN_INTERVAL_SECONDS,
            warnings=self.warnings,
            label="OpenAlex",
        )

        candidates = []
        for rank, work in enumerate(payload.get("results", []), start=1):
            candidate = self._to_candidate(work, now, query, rank)
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def _to_candidate(
        self, work: dict, now: datetime, query: str, rank: int
    ) -> Candidate | None:
        # Ids look like https://openalex.org/W7125947814; the last segment is the id.
        work_id = str(work.get("id") or "").rstrip("/").rsplit("/", 1)[-1]
        title = str(work.get("display_name") or "").strip()
        if not work_id or not title:
            return None
        entry_id = f"oa--{work_id}"
        if not is_valid_entry_id(entry_id):
            return None
        location = work.get("primary_location") or {}
        url = location.get("landing_page_url") or f"https://openalex.org/{work_id}"
        return Candidate(
            id=entry_id,
            title=title,
            source=str(url),
            first_seen_at=now,
            last_seen_at=now,
            summary=reconstruct_abstract(work.get("abstract_inverted_index")),
            identifiers=clean(
                {
                    "doi": work.get("doi") or "",
                    # OpenAlex only carries a pmid for biomedical records.
                    "pmid": str((work.get("ids") or {}).get("pmid") or ""),
                }
            ),
            provenance=Provenance(
                source=self.name,
                query=query,
                rank=rank,
                # Cosine similarity against the embedded query: the only source that
                # returns a genuine relevance number rather than a popularity proxy.
                signal={"relevance_score": float(work.get("relevance_score") or 0.0)},
                note="semantic match, not keyword",
            ),
        )
