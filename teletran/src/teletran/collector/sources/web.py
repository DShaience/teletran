"""Web/news source: Hacker News, via its free public search API.

Stands in for the PRD's "general web/news" source -- HN is explicitly named
as a Tier-2 community-signal source in resources/skiils/WeeklySummary.md, and
unlike arbitrary blog scraping it's a stable, documented, no-auth API.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from ...config import ProductConfig
from ...models import Candidate
from ..http import get_json

HN_SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
MAX_DOMAIN_TAGS_PER_QUERY = 3
MAX_RESULTS = 15
MAX_EXCLUSIONS_PER_QUERY = 5


class HackerNewsSource:
    name = "web"

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        self.warnings = []
        if not config.domain_tags:
            return []

        query = " ".join(config.domain_tags[:MAX_DOMAIN_TAGS_PER_QUERY])
        # Only plain single words go into the query, as -word. Algolia's HN search
        # returns no results at all for a quoted negative phrase (-"like this"), and
        # splitting a phrase into separate -words would over-exclude; phrases,
        # hyphenated terms and symbols are left to the Collector's post-fetch filter.
        plain_words = [
            term.strip() for term in config.exclusions if re.fullmatch(r"\w+", term.strip())
        ]
        query += "".join(f" -{word}" for word in plain_words[:MAX_EXCLUSIONS_PER_QUERY])
        params = {"query": query, "tags": "story", "hitsPerPage": MAX_RESULTS}

        payload = get_json(
            HN_SEARCH_URL, params=params, warnings=self.warnings, label="Hacker News"
        )

        now = datetime.now(timezone.utc)
        candidates = []
        for hit in payload.get("hits", []):
            object_id = hit.get("objectID")
            title = hit.get("title")
            if not object_id or not title:
                continue

            url = hit.get("url") or f"https://news.ycombinator.com/item?id={object_id}"
            candidates.append(
                Candidate(
                    id=f"hn--{object_id}",
                    title=title,
                    source=url,
                    first_seen_at=now,
                    last_seen_at=now,
                    summary="",
                )
            )
        return candidates
