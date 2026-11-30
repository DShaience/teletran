"""GitHub source: searches for repos matching the product's domain tags.

Auth is optional -- unauthenticated GitHub search works but is rate-limited;
if config.sources["github"].token_env names an environment variable, its
value is sent as a bearer token (PRD §18: no secrets in poc-mas.yaml itself).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from ...config import ProductConfig
from ...models import Candidate, Provenance
from ..http import request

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

# in:name,description deliberately excludes readme -- readme matching pulls in
# "awesome list" repos that merely mention the term.
SEARCH_SCOPE = "in:name,description"


def _phrase(text: str) -> str:
    """A quoted search phrase. Embedded quotes would unbalance the query, so they go."""
    return '"{}"'.format(text.strip().replace('"', ""))


def build_query(config: ProductConfig, qualifiers: str) -> str:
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
    return f"{clauses} {qualifiers}".rstrip()


def _query_text_length(phrases: list[str], negatives: list[str]) -> int:
    """Length of the searchable text, excluding operators and qualifiers as GitHub does."""
    return sum(len(part) for part in phrases + negatives) + max(len(phrases) + len(negatives) - 1, 0)


def search_tiers(min_stars: int, recency_days: int, cutoff: str) -> list[tuple[str, str]]:
    """Progressively relaxed searches, to be tried until one finds something.

    "Created recently *and* already noticed" is the right first guess for a busy field and
    a starvation filter for a narrow one: a chromosome-imaging tool published last month
    will never have 25 stars. The trial's zero-candidate run was this, not the operator
    bug -- for its domain tags the strict tier returns 0 while dropping the star floor
    returns 5 on-topic repos. Rather than lowering the bar for every product, drop it only
    when the strict search comes back empty, and say which tier answered: "newer and less
    established than usual" is something the human scoring them should know.
    """
    first = (
        f"{SEARCH_SCOPE} created:>{cutoff} stars:>={min_stars}"
        if min_stars
        else f"{SEARCH_SCOPE} created:>{cutoff}"
    )
    tiers = [(first, "")]
    if min_stars:
        tiers.append(
            (
                f"{SEARCH_SCOPE} created:>{cutoff}",
                f"No repo created in the last {recency_days} days had {min_stars}+ stars, "
                "so the traction floor was dropped for this run: these results are newer "
                "and less established than usual.",
            )
        )
    tiers.append(
        (
            f"{SEARCH_SCOPE} pushed:>{cutoff}",
            f"Nothing matching was created in the last {recency_days} days, so this run "
            "fell back to repos merely *updated* in that window: they may be long-standing "
            "projects rather than new developments.",
        )
    )
    return tiers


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
        # Default to GITHUB_TOKEN, as OpenAlex defaults to OPENALEX_API_KEY: before this,
        # a loaded token was ignored unless the config named it, and runs went
        # unauthenticated at a third of the search rate.
        token_env = (source_config.token_env if source_config else None) or "GITHUB_TOKEN"
        token = os.environ.get(token_env, "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        min_stars = MIN_STARS
        recency_days = RECENCY_WINDOW_DAYS
        if source_config:
            if source_config.min_stars is not None:
                min_stars = max(source_config.min_stars, 0)
            if source_config.recency_days is not None:
                recency_days = max(source_config.recency_days, 1)
        cutoff = (datetime.now(timezone.utc) - timedelta(days=recency_days)).date().isoformat()

        payload: dict = {}
        used_query = ""
        used_note = ""
        for qualifiers, relaxation in search_tiers(min_stars, recency_days, cutoff):
            used_query = build_query(config, qualifiers)
            payload = request(
                GITHUB_SEARCH_URL,
                params={
                    "q": used_query,
                    "sort": "stars",
                    "order": "desc",
                    "per_page": 20,
                },
                headers=headers,
                warnings=self.warnings,
                label="GitHub search",
            ).json()
            if payload.get("items"):
                if relaxation:
                    self.warnings.append(relaxation)
                    used_note = "found only after relaxing the search"
                break

        if payload.get("incomplete_results"):
            # GitHub timed out mid-search and returned only what it had. Silently treating
            # a partial page as the whole field would hide a shrinking feed.
            self.warnings.append(
                "GitHub returned incomplete_results: the search timed out server-side, "
                "so this run saw only part of the matches."
            )

        now = datetime.now(timezone.utc)
        candidates = []
        for rank, item in enumerate(payload.get("items", []), start=1):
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
                    provenance=Provenance(
                        source=self.name,
                        query=used_query,
                        rank=rank,
                        # Stars are the traction the strict tier asks for, so the number
                        # that decided whether this needed a relaxed search is worth
                        # keeping next to the candidate it produced.
                        signal={"stars": float(item.get("stargazers_count") or 0)},
                        note=used_note,
                    ),
                )
            )
        return candidates
