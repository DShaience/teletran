"""Semantic Scholar source: 200M+ papers with a sane boolean query language.

Runs unauthenticated on purpose. Semantic Scholar stopped issuing API keys to
free-domain addresses and to third-party applications in September 2024, so a key is
not something a Teletran user can realistically obtain; the shared unauthenticated
pool is throttled but perfectly adequate for one collection run a day, given backoff.

Results are taken in relevance order rather than newest-first: sorting by date
surfaced marginally related case reports published that morning, while relevance
order surfaced the field's actual foundation models -- and carried abstracts for 19
of 20 results instead of 12.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from ...config import ProductConfig
from ...models import Candidate, Provenance
from ...identifiers import clean
from ...util import is_valid_entry_id
from ..http import get_json

SEMANTIC_SCHOLAR_BULK_URL = "https://api.semanticscholar.org/graph/v1/paper/search/bulk"
MAX_RESULTS = 25
RECENCY_WINDOW_DAYS = 365
MIN_INTERVAL_SECONDS = 1.0
MAX_DOMAIN_TAGS_PER_QUERY = 6
MAX_EXCLUSIONS_PER_QUERY = 6
FIELDS = "title,abstract,publicationDate,url,externalIds"


def _phrase(text: str) -> str:
    return '"{}"'.format(text.strip().replace('"', ""))


def build_query(config: ProductConfig) -> str:
    """Bulk search takes `|` for OR and `-` for exclusion, with no documented cap on
    how many -- the opposite of GitHub, where five operators is the hard ceiling."""
    tags = [tag for tag in config.domain_tags[:MAX_DOMAIN_TAGS_PER_QUERY] if tag.strip()]
    query = " | ".join(_phrase(tag) for tag in tags)
    negatives = [term for term in config.exclusions[:MAX_EXCLUSIONS_PER_QUERY] if term.strip()]
    for term in negatives:
        query += f" -{_phrase(term)}"
    return query


class SemanticScholarSource:
    name = "semantic_scholar"

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        self.warnings = []
        if not config.domain_tags:
            return []

        source_config = config.sources.get(self.name)
        window = RECENCY_WINDOW_DAYS
        limit = MAX_RESULTS
        if source_config:
            if source_config.recency_days is not None:
                window = max(source_config.recency_days, 1)
            if source_config.max_results is not None:
                limit = max(source_config.max_results, 1)

        headers = {}
        token_env = source_config.token_env if source_config else None
        if token_env:
            key = os.environ.get(token_env, "").strip()
            if key:
                headers["x-api-key"] = key

        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(days=window)).date().isoformat()
        query = build_query(config)
        payload = get_json(
            SEMANTIC_SCHOLAR_BULK_URL,
            params={
                "query": query,
                "fields": FIELDS,
                # An open-ended range: everything published since the cutoff.
                "publicationDateOrYear": f"{cutoff}:",
            },
            headers=headers or None,
            min_interval=MIN_INTERVAL_SECONDS,
            warnings=self.warnings,
            label="Semantic Scholar",
        )

        candidates = []
        for rank, paper in enumerate((payload.get("data") or [])[:limit], start=1):
            candidate = self._to_candidate(paper, now, query, rank)
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def _to_candidate(
        self, paper: dict, now: datetime, query: str, rank: int
    ) -> Candidate | None:
        paper_id = str(paper.get("paperId") or "").strip()
        external = paper.get("externalIds") or {}
        title = str(paper.get("title") or "").strip()
        if not paper_id or not title:
            return None
        entry_id = f"s2--{paper_id}"
        if not is_valid_entry_id(entry_id):
            return None
        url = paper.get("url") or f"https://www.semanticscholar.org/paper/{paper_id}"
        return Candidate(
            id=entry_id,
            title=title,
            source=str(url),
            first_seen_at=now,
            last_seen_at=now,
            summary=str(paper.get("abstract") or "").strip(),
            # The one source that returns DOI, ArXiv and PubMed together, which makes it
            # the bridge between the preprint world and the published one.
            identifiers=clean(
                {
                    "doi": external.get("DOI") or "",
                    "arxiv": external.get("ArXiv") or "",
                    "pmid": str(external.get("PubMed") or ""),
                }
            ),
            provenance=Provenance(
                source=self.name,
                query=query,
                rank=rank,
                # No score is returned, so position in a relevance-ordered list is the
                # only signal there is -- which is worth saying rather than leaving blank.
                note="relevance order; rank is the only signal this source gives",
            ),
        )
