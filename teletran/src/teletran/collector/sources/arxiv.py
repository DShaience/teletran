"""arXiv source: recent papers matching the product's domain tags."""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from xml.etree import ElementTree

from ...config import ProductConfig
from ...identifiers import clean
from ...models import Candidate, Provenance
from ..http import request

ARXIV_API_URL = "https://export.arxiv.org/api/query"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
MAX_DOMAIN_TAGS_PER_QUERY = 3
MAX_RESULTS = 10
MAX_EXCLUSIONS_PER_QUERY = 5
# arXiv asks API clients to leave three seconds between requests, on one connection.
RETRY_DELAY_SECONDS = 3.0
MIN_INTERVAL_SECONDS = 3.0


class ArxivSource:
    name = "arxiv"

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        self.warnings = []
        if not config.domain_tags:
            return []

        search_terms = " OR ".join(
            f'all:"{tag}"' for tag in config.domain_tags[:MAX_DOMAIN_TAGS_PER_QUERY]
        )
        exclusions = [
            term.strip().replace('"', "")
            for term in config.exclusions[:MAX_EXCLUSIONS_PER_QUERY]
            if term.strip()
        ]
        if not exclusions:
            return _query(search_terms, self.warnings)

        # Parenthesised so the exclusions apply to the whole OR'd group, whatever
        # arXiv's operator precedence.
        candidates = _query(
            f"({search_terms})" + "".join(f' ANDNOT all:"{term}"' for term in exclusions),
            self.warnings,
        )
        if candidates:
            return candidates
        # ANDNOT is verified working (2026-09-19: excluding a word present in every
        # hit empties the result set, excluding an unrelated word changes nothing), so
        # this fallback should now be rare. It stays because an empty result is
        # ambiguous -- a genuinely quiet field looks identical to a bad negative
        # silently emptying the source, as quoted phrases did on HN -- and one extra
        # request is cheaper than losing arXiv for a cycle.
        time.sleep(RETRY_DELAY_SECONDS)
        return _query(search_terms, self.warnings)


def _query(search_query: str, warnings: list[str] | None = None) -> list[Candidate]:
    params = {
        "search_query": search_query,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "max_results": MAX_RESULTS,
    }
    response = request(
        ARXIV_API_URL,
        params=params,
        min_interval=MIN_INTERVAL_SECONDS,
        warnings=warnings,
        label="arXiv",
    )
    root = ElementTree.fromstring(response.text)

    now = datetime.now(timezone.utc)
    candidates = []
    for rank, entry in enumerate(root.findall("atom:entry", ATOM_NS), start=1):
        link = entry.findtext("atom:id", default="", namespaces=ATOM_NS)
        arxiv_id = _short_id(link)
        title = _clean_whitespace(entry.findtext("atom:title", default="", namespaces=ATOM_NS))
        summary = _clean_whitespace(entry.findtext("atom:summary", default="", namespaces=ATOM_NS))

        if not arxiv_id or not title:
            continue

        candidates.append(
            Candidate(
                id=f"arxiv--{arxiv_id}",
                title=title,
                source=link,
                first_seen_at=now,
                last_seen_at=now,
                summary=summary,
                identifiers=clean({"arxiv": arxiv_id}),
                provenance=Provenance(
                    source="arxiv",
                    query=search_query,
                    rank=rank,
                    note="newest first; recency, not relevance, decides this order",
                ),
            )
        )
    return candidates


def _short_id(arxiv_url: str) -> str:
    match = re.search(r"abs/([^v]+)", arxiv_url)
    return match.group(1) if match else arxiv_url


def _clean_whitespace(text: str) -> str:
    return " ".join(text.split())
