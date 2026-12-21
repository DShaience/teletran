"""Evidence gathered before review, without a model (PRD §9.2).

For a repo, the Reviewer used to see a one-line description. Here it gets what the
repo shows about itself: traction, activity, how much is notebooks, the top-level
files (which show what it wraps), the README and the dependency manifest. For a paper:
whether it is peer-reviewed, its citations, and the same repo facts for any code it
links to.

Everything fetched is untrusted text and is shown to the Reviewer as data. A failed
fetch is recorded as a problem on the evidence, never raised: "couldn't look" must
stay distinguishable from "looked and found nothing".
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import urlsplit

import httpx

from ..ledger import save_entry
from ..models import Evidence, LedgerEntry, RepoEvidence
from .http import request

API = "https://api.github.com"
MAX_README_CHARS = 6_000
MAX_DEPENDENCY_CHARS = 2_000
MAX_FILES = 60
DEPENDENCY_FILES = ("requirements.txt", "pyproject.toml", "environment.yml", "setup.py", "setup.cfg")
# A GitHub repo URL inside an abstract or summary; owner and name as GitHub allows them.
REPO_URL = re.compile(r"github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9_.-]{1,100})", re.IGNORECASE)
NOT_REPOS = {"orgs", "topics", "search", "marketplace", "features", "sponsors", "settings"}

Getter = Callable[..., httpx.Response]


class RateLimited(Exception):
    """GitHub refused for quota: stop asking for the rest of this run."""


def repo_of(entry: LedgerEntry) -> Optional[str]:
    """`owner/name` of the candidate's own repo, or of the first repo its summary
    links to (a paper's "code is available at ...")."""
    for text in (entry.source or "", entry.summary or ""):
        match = REPO_URL.search(text)
        if match and match.group(1).lower() not in NOT_REPOS:
            name = match.group(2).rstrip(".")
            if name.lower().endswith(".git"):
                name = name[:-4]
            if name:
                return f"{match.group(1)}/{name}"
    return None


def peer_review_of(entry: LedgerEntry) -> Optional[bool]:
    """From where the record came: a Europe PMC MED record (or anything with a PubMed
    id) is a journal article; Europe PMC's PPR and arXiv are preprints. Otherwise
    unknown, which is not the same as "not reviewed"."""
    url = urlsplit(entry.source or "")
    host, path = url.netloc.lower(), url.path
    if (host.endswith("europepmc.org") and "/MED/" in path) or "pmid" in entry.identifiers:
        return True
    if (host.endswith("europepmc.org") and "/PPR/" in path) or host.endswith("arxiv.org"):
        return False
    return None


def citations_of(entry: LedgerEntry) -> Optional[int]:
    values = [p.signal.get("cited_by") for p in [entry.provenance, *entry.also_seen] if p is not None]
    values = [int(v) for v in values if v is not None]
    return max(values) if values else None


def _headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _get(get: Getter, url: str, *, raw: bool = False) -> httpx.Response:
    headers = _headers()
    if raw:
        headers["Accept"] = "application/vnd.github.raw"
    try:
        return get(url, headers=headers, label="GitHub evidence")
    except httpx.HTTPStatusError as exc:
        response = exc.response
        if response is not None and response.status_code in (403, 429) and (
            response.headers.get("x-ratelimit-remaining") == "0" or response.status_code == 429
        ):
            raise RateLimited("GitHub's rate limit is spent") from exc
        raise


def fetch_repo(full_name: str, get: Getter = request) -> RepoEvidence:
    """Raises httpx errors (404 for a repo that's gone) and RateLimited."""
    meta = _get(get, f"{API}/repos/{full_name}").json()
    evidence = RepoEvidence(
        url=meta.get("html_url") or f"https://github.com/{full_name}",
        stars=int(meta.get("stargazers_count") or 0),
        forks=int(meta.get("forks_count") or 0),
        open_issues=int(meta.get("open_issues_count") or 0),
        created_at=meta.get("created_at"),
        pushed_at=meta.get("pushed_at"),
        archived=bool(meta.get("archived")),
        license=((meta.get("license") or {}).get("spdx_id")),
    )
    languages = _get(get, f"{API}/repos/{full_name}/languages").json() or {}
    total = sum(int(v) for v in languages.values())
    if total:
        evidence.notebook_share = round(int(languages.get("Jupyter Notebook", 0)) / total, 2)

    try:
        listing = _get(get, f"{API}/repos/{full_name}/contents").json()
    except httpx.HTTPStatusError:
        listing = []  # an empty repo has no contents
    items = [item for item in listing if isinstance(item, dict) and item.get("name")] if isinstance(listing, list) else []
    names = [item["name"] for item in items]
    evidence.files = [item["name"] + ("/" if item.get("type") == "dir" else "") for item in items][:MAX_FILES]

    try:
        readme = _get(get, f"{API}/repos/{full_name}/readme", raw=True).text
        evidence.readme_excerpt = _excerpt(readme, MAX_README_CHARS)
    except httpx.HTTPStatusError:
        pass  # no README is itself evidence; the empty excerpt says so

    for name in DEPENDENCY_FILES:
        if name in names:
            try:
                text = _get(get, f"{API}/repos/{full_name}/contents/{name}", raw=True).text
            except httpx.HTTPStatusError:
                continue
            evidence.dependencies_excerpt = f"{name}:\n" + _excerpt(text, MAX_DEPENDENCY_CHARS)
            break
    return evidence


def _excerpt(text: str, limit: int) -> str:
    text = text.lstrip("﻿").strip()
    return text if len(text) <= limit else text[:limit] + f"\n[... {len(text) - limit} more characters]"


def gather(entry: LedgerEntry, get: Getter = request, *, now: Optional[datetime] = None) -> Evidence:
    evidence = Evidence(
        gathered_at=now or datetime.now(timezone.utc),
        peer_reviewed=peer_review_of(entry),
        cited_by=citations_of(entry),
    )
    full_name = repo_of(entry)
    if full_name:
        try:
            evidence.repo = fetch_repo(full_name, get)
        except RateLimited:
            raise
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code if exc.response is not None else "?"
            evidence.problems.append(f"github.com/{full_name}: HTTP {code}")
        except httpx.HTTPError as exc:
            evidence.problems.append(f"github.com/{full_name}: {type(exc).__name__}")
    return evidence


def gather_for(repo_root: Path, entries: Iterable[LedgerEntry], get: Getter = request) -> tuple[int, list[str]]:
    """Gather and save evidence for every entry that has none. Returns how many were
    gathered, and warnings. A spent rate limit stops the pass; the rest are gathered
    next run, and are reviewed meanwhile on what they have, flagged as such."""
    gathered, warnings = 0, []
    for entry in entries:
        if entry.evidence is not None:
            continue
        try:
            entry.evidence = gather(entry, get)
        except RateLimited as exc:
            warnings.append(f"{exc}; evidence for the remaining candidates waits for the next run")
            break
        save_entry(repo_root, entry)
        gathered += 1
    return gathered, warnings
