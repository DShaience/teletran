"""arXiv source: recent papers matching the product's domain tags."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from xml.etree import ElementTree

import httpx

from ...config import ProductConfig
from ...models import Candidate

ARXIV_API_URL = "https://export.arxiv.org/api/query"
ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
MAX_DOMAIN_TAGS_PER_QUERY = 3
MAX_RESULTS = 10


class ArxivSource:
    name = "arxiv"

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        if not config.domain_tags:
            return []

        search_terms = " OR ".join(
            f'all:"{tag}"' for tag in config.domain_tags[:MAX_DOMAIN_TAGS_PER_QUERY]
        )
        params = {
            "search_query": search_terms,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
            "max_results": MAX_RESULTS,
        }

        response = httpx.get(ARXIV_API_URL, params=params, timeout=15.0)
        response.raise_for_status()
        root = ElementTree.fromstring(response.text)

        now = datetime.now(timezone.utc)
        candidates = []
        for entry in root.findall("atom:entry", ATOM_NS):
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
                )
            )
        return candidates


def _short_id(arxiv_url: str) -> str:
    match = re.search(r"abs/([^v]+)", arxiv_url)
    return match.group(1) if match else arxiv_url


def _clean_whitespace(text: str) -> str:
    return " ".join(text.split())
