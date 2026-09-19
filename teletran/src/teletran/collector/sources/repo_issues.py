"""Repo-issues source: the product's own backlog/open issues (PRD §12.1's known_gaps feed)."""

from __future__ import annotations

import os
from datetime import datetime, timezone

import httpx

from ...config import ProductConfig
from ...models import Candidate, Provenance
from ..http import request

GITHUB_ISSUES_URL_TEMPLATE = "https://api.github.com/repos/{repo}/issues"
MAX_RESULTS = 20


class RepoIssuesSource:
    name = "repo_issues"

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        self.warnings = []
        source_config = config.sources.get(self.name)
        repo = source_config.repo if source_config else None
        if not repo:
            return []

        headers = {"Accept": "application/vnd.github+json"}
        if source_config and source_config.token_env:
            token = os.environ.get(source_config.token_env)
            if token:
                headers["Authorization"] = f"Bearer {token}"

        params = {"state": "open", "sort": "created", "direction": "desc", "per_page": MAX_RESULTS}
        try:
            response = request(
                GITHUB_ISSUES_URL_TEMPLATE.format(repo=repo),
                params=params,
                headers=headers,
                warnings=self.warnings,
                label="repo issues",
            )
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                # GitHub answers 404, not 403, for a repo the caller can't see, so an
                # auth problem reads as a typo. The trial hit this every round.
                configured = " and no token_env is configured" if not headers.get(
                    "Authorization"
                ) else ""
                raise RuntimeError(
                    f"{repo} not found. Either the name is wrong, or the repo is private"
                    f"{configured} -- GitHub returns 404 rather than 403 for a repo it "
                    "can't see. Reading a private repo's issues needs a token with the "
                    "full 'repo' scope; 'public_repo' is not enough."
                ) from exc
            raise
        items = response.json()

        now = datetime.now(timezone.utc)
        candidates = []
        for rank, item in enumerate(items, start=1):
            if "pull_request" in item:
                continue  # the issues endpoint also returns PRs; we only want real issues.

            number = item["number"]
            candidates.append(
                Candidate(
                    id=f"issue--{repo.replace('/', '--')}--{number}",
                    title=item.get("title", ""),
                    source=item["html_url"],
                    first_seen_at=now,
                    last_seen_at=now,
                    summary=(item.get("body") or "")[:280],
                    provenance=Provenance(
                        source=self.name,
                        query=f"open issues in {repo}, newest first",
                        rank=rank,
                        signal={"comments": float(item.get("comments") or 0)},
                    ),
                )
            )
        return candidates
