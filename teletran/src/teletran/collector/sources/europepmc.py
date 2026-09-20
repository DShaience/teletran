"""Europe PMC source: biomedical literature, including the preprint servers.

No key, no registration, no rate limit to negotiate. It aggregates PubMed, PMC,
bioRxiv and medRxiv, which is where a biomedical product's field actually publishes
-- the live trial spent three rounds searching GitHub and arXiv for work that was
never going to be there. Abstracts come back in full, so candidates arrive with real
text to score rather than a bare title.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ...config import ProductConfig
from ...models import Candidate, Provenance
from ...identifiers import clean
from ...util import is_valid_entry_id
from ..http import get_json

EUROPEPMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
RECENCY_WINDOW_DAYS = 365
"""A year, not the six months used for repos: papers are slower than commits, and a
preprint from ten months ago is still news to a product that hasn't seen it."""
MAX_RESULTS = 25
MAX_DOMAIN_TAGS_PER_QUERY = 6
MAX_EXCLUSIONS_PER_QUERY = 6


def _phrase(text: str) -> str:
    return '"{}"'.format(text.strip().replace('"', ""))


def build_query(config: ProductConfig, cutoff: str, today: str) -> str:
    """TITLE_ABS keeps matches to the title and abstract, so a paper that merely cites
    the term in its reference list doesn't qualify."""
    tags = [tag for tag in config.domain_tags[:MAX_DOMAIN_TAGS_PER_QUERY] if tag.strip()]
    terms = " OR ".join(f"TITLE_ABS:{_phrase(tag)}" for tag in tags)
    query = f"({terms}) AND (FIRST_PDATE:[{cutoff} TO {today}])"
    negatives = [term for term in config.exclusions[:MAX_EXCLUSIONS_PER_QUERY] if term.strip()]
    if negatives:
        excluded = " OR ".join(f"TITLE_ABS:{_phrase(term)}" for term in negatives)
        query += f" NOT ({excluded})"
    return query


class EuropePMCSource:
    name = "europepmc"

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

        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(days=window)).date().isoformat()
        query = build_query(config, cutoff, now.date().isoformat())
        payload = get_json(
            EUROPEPMC_SEARCH_URL,
            params={
                "query": query,
                "format": "json",
                "pageSize": limit,
                # resultType=core carries abstractText; the lighter types return a title
                # and little else, which is the empty-description problem by another name.
                "resultType": "core",
            },
            warnings=self.warnings,
            label="Europe PMC",
        )

        candidates = []
        for rank, record in enumerate(payload.get("resultList", {}).get("result", []), start=1):
            candidate = self._to_candidate(record, now, query, rank)
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def _to_candidate(
        self, record: dict, now: datetime, query: str, rank: int
    ) -> Candidate | None:
        raw_id = str(record.get("id") or "").strip()
        archive = str(record.get("source") or "MED").strip()
        if not raw_id:
            return None
        entry_id = f"epmc--{archive}-{raw_id}".replace("/", "-")
        if not is_valid_entry_id(entry_id):
            return None
        title = str(record.get("title") or "").strip()
        if not title:
            return None
        return Candidate(
            id=entry_id,
            title=title,
            source=f"https://europepmc.org/article/{archive}/{raw_id}",
            first_seen_at=now,
            last_seen_at=now,
            summary=str(record.get("abstractText") or "").strip(),
            identifiers=clean(
                {
                    "doi": record.get("doi") or "",
                    "pmid": record.get("pmid") or (raw_id if archive == "MED" else ""),
                }
            ),
            provenance=Provenance(
                source=self.name,
                query=query,
                rank=rank,
                # Citations are a crude age-biased measure, useful only as the source's
                # own number -- which is exactly what this field is for.
                signal={"cited_by": float(record.get("citedByCount") or 0)},
            ),
        )
