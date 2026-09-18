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

# GitHub rejects a query with more than five AND/OR/NOT operators outright (422), and
# truncates nothing: the whole search fails. Tag ORs and exclusion NOTs draw on this one
# budget, so capping each list separately is what produced the trial's 422 -- three tags
# (2 ORs) plus five exclusions (5 NOTs) is seven.
MAX_QUERY_OPERATORS = 5
# The documented limit is on query text, "not including operators or qualifiers".
MAX_QUERY_TEXT_CHARS = 256


def _phrase(text: str) -> str:
    """A quoted search phrase. Embedded quotes would unbalance the query, so they go."""
    return '"{}"'.format(text.strip().replace('"', ""))


def build_query(config: ProductConfig, created_after: str) -> str:
    """Build the search query inside GitHub's operator and length budgets.

    Domain tags are what the search is *for*, so they claim operators first; exclusions
    only ever save result slots, because run_collection_cycle filters every excluded term
    out of the results afterwards regardless. Never use the `-"phrase"` form as a cheaper
    negative: GitHub accepts it and then matches nothing at all (verified 2026-09-14).
    """
    tags = [tag for tag in config.domain_tags[:MAX_DOMAIN_TAGS_PER_QUERY] if tag.strip()]
    phrases = [_phrase(tag) for tag in tags]

    or_operators = max(len(phrases) - 1, 0)
    exclusion_budget = min(MAX_EXCLUSIONS_PER_QUERY, MAX_QUERY_OPERATORS - or_operators)
    negatives = [_phrase(term) for term in config.exclusions if term.strip()][:exclusion_budget]

    # Trim to the text budget, dropping exclusions first and never the last tag: a query
    # with no tags searches for nothing, while one with no negatives still works.
    while negatives and _query_text_length(phrases, negatives) > MAX_QUERY_TEXT_CHARS:
        negatives.pop()
    while len(phrases) > 1 and _query_text_length(phrases, negatives) > MAX_QUERY_TEXT_CHARS:
        phrases.pop()

    clauses = " OR ".join(phrases)
    clauses += "".join(f" NOT {negative}" for negative in negatives)
    # in:name,description deliberately excludes readme -- readme matching pulls in
    # "awesome list" repos that merely mention the term. created:/stars: make this
    # a *new developments* feed: recently created work that already drew attention,
    # rather than the same established libraries on every run.
    return f"{clauses} in:name,description created:>{created_after} stars:>={MIN_STARS}"


def _query_text_length(phrases: list[str], negatives: list[str]) -> int:
    """Length of the searchable text, excluding operators and qualifiers as GitHub does."""
    return sum(len(part) for part in phrases + negatives) + max(len(phrases) + len(negatives) - 1, 0)


class GitHubSource:
    name = "github"

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        self.warnings = []
        if not config.domain_tags:
            return []

        headers = {"Accept": "application/vnd.github+json"}
        source_config = config.sources.get(self.name)
        if source_config and source_config.token_env:
            token = os.environ.get(source_config.token_env)
            if token:
                headers["Authorization"] = f"Bearer {token}"

        created_after = (
            datetime.now(timezone.utc) - timedelta(days=RECENCY_WINDOW_DAYS)
        ).date().isoformat()
        params = {
            "q": build_query(config, created_after),
            "sort": "stars",
            "order": "desc",
            "per_page": 20,
        }

        response = httpx.get(GITHUB_SEARCH_URL, params=params, headers=headers, timeout=15.0)
        response.raise_for_status()
        payload = response.json()

        if payload.get("incomplete_results"):
            # GitHub timed out mid-search and returned only what it had. Silently treating
            # a partial page as the whole field would hide a shrinking feed.
            self.warnings.append(
                "GitHub returned incomplete_results: the search timed out server-side, "
                "so this run saw only part of the matches."
            )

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
