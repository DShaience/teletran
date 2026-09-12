"""Repo-issues source: the product's own backlog/open issues (PRD §12.1's known_gaps feed)."""

from __future__ import annotations

import os
from datetime import datetime, timezone

import httpx

from ...config import ProductConfig
from ...models import Candidate

GITHUB_ISSUES_URL_TEMPLATE = "https://api.github.com/repos/{repo}/issues"
MAX_RESULTS = 20


class RepoIssuesSource:
    name = "repo_issues"

    def fetch(self, config: ProductConfig) -> list[Candidate]:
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
        response = httpx.get(
            GITHUB_ISSUES_URL_TEMPLATE.format(repo=repo), params=params, headers=headers, timeout=15.0
        )
        response.raise_for_status()
        items = response.json()

        now = datetime.now(timezone.utc)
        candidates = []
        for item in items:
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
                )
            )
        return candidates
