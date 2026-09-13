"""GitHub source: searches for repos matching the product's domain tags.

Auth is optional -- unauthenticated GitHub search works but is rate-limited;
if config.sources["github"].token_env names an environment variable, its
value is sent as a bearer token (PRD §18: no secrets in poc-mas.yaml itself).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import httpx

from ...config import ProductConfig
from ...models import Candidate

GITHUB_SEARCH_URL = "https://api.github.com/search/repositories"
MAX_DOMAIN_TAGS_PER_QUERY = 3
RECENCY_WINDOW_DAYS = 180
MIN_STARS = 25
MAX_EXCLUSIONS_PER_QUERY = 5


class GitHubSource:
    name = "github"

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        if not config.domain_tags:
            return []

        headers = {"Accept": "application/vnd.github+json"}
        source_config = config.sources.get(self.name)
        if source_config and source_config.token_env:
            token = os.environ.get(source_config.token_env)
            if token:
                headers["Authorization"] = f"Bearer {token}"

        # Each tag is quoted as a phrase and OR'd. Joining them unquoted ANDs every
        # bare word ("computer vision chromosome imaging" => five required words),
        # which matches almost nothing and returns whatever incidental repos happen
        # to contain them all.
        phrases = " OR ".join(f'"{tag}"' for tag in config.domain_tags[:MAX_DOMAIN_TAGS_PER_QUERY])
        # Capped because GitHub limits query length; the Collector's post-fetch
        # filter catches any exclusions past the cap.
        negatives = "".join(
            f' NOT "{term.strip().replace(chr(34), "")}"'
            for term in config.exclusions[:MAX_EXCLUSIONS_PER_QUERY]
            if term.strip()
        )
        created_after = (
            datetime.now(timezone.utc) - timedelta(days=RECENCY_WINDOW_DAYS)
        ).date().isoformat()
        # in:name,description deliberately excludes readme -- readme matching pulls in
        # "awesome list" repos that merely mention the term. created:/stars: make this
        # a *new developments* feed: recently created work that already drew attention,
        # rather than the same established libraries on every run.
        params = {
            "q": (
                f"{phrases}{negatives} in:name,description "
                f"created:>{created_after} stars:>={MIN_STARS}"
            ),
            "sort": "stars",
            "order": "desc",
            "per_page": 20,
        }

        response = httpx.get(GITHUB_SEARCH_URL, params=params, headers=headers, timeout=15.0)
        response.raise_for_status()
        payload = response.json()

        now = datetime.now(timezone.utc)
        candidates = []
        for item in payload.get("items", []):
            full_name = item["full_name"]
            description = item.get("description") or ""
            candidates.append(
                Candidate(
                    id=f"gh--{full_name.replace('/', '--')}",
                    title=f"{full_name}: {description}".rstrip(": "),
                    source=item["html_url"],
                    first_seen_at=now,
                    last_seen_at=now,
                    summary=description,
                )
            )
        return candidates
