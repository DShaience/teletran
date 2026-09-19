"""Checking that a score's references point at something that exists.

The live trial's accountability finding: everything that looks like reasoning in the
ranked table is text the driving agent generated seconds earlier, with nothing
validating it. An agent's reasoning can't be verified by any amount of schema -- but
its *citations* can, without a model, and a fabricated citation is precisely the
failure mode in question. So a reference that is positively absent fails the score.

The distinction that matters here is between "this isn't there" and "we couldn't
check". A 404 is evidence. A DNS failure on a train is not, and failing a score
because someone is offline would teach agents to cite nothing.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import httpx

TIMEOUT_SECONDS = 10.0
DEFINITELY_ABSENT = frozenset({404, 410})

OK = "ok"
UNVERIFIED = "unverified"


def _probe_url(url: str) -> str:
    """Return OK, UNVERIFIED, or "" when the server says it isn't there.

    Patched out in tests; the network is not a test dependency.
    """
    try:
        response = httpx.head(url, timeout=TIMEOUT_SECONDS, follow_redirects=True)
        if response.status_code == 405 or response.status_code >= 500:
            # Plenty of servers refuse HEAD, or fail it while GET works.
            response = httpx.get(url, timeout=TIMEOUT_SECONDS, follow_redirects=True)
    except httpx.HTTPError:
        # Offline, DNS failure, TLS problem, timeout: we learned nothing about the URL.
        return UNVERIFIED
    if response.status_code in DEFINITELY_ABSENT:
        return ""
    if response.status_code >= 400:
        # 401/403 and the like mean it exists but won't talk to us unauthenticated,
        # which is not evidence of fabrication.
        return UNVERIFIED
    return OK


def verify_references(
    repo_root: Path, references: list[str]
) -> tuple[dict[str, str], list[str]]:
    """Check each reference, returning (status per reference, failures).

    A reference is either a URL or a path inside the repo. Paths are checked offline
    and are therefore the strict case; URLs fail only on a definite 404 or 410.
    """
    statuses: dict[str, str] = {}
    failures: list[str] = []

    for raw in references:
        reference = raw.strip()
        if not reference:
            failures.append("an empty reference: cite something or cite nothing")
            continue

        parts = urlsplit(reference)
        if parts.scheme in {"http", "https"}:
            outcome = _probe_url(reference)
            if outcome == "":
                failures.append(f"{reference} -- the server says this does not exist (404)")
            else:
                statuses[reference] = outcome
            continue

        if parts.scheme:
            failures.append(
                f"{reference} -- only http(s) URLs and repo-relative paths can be cited"
            )
            continue

        candidate_path = (repo_root / reference).resolve()
        try:
            candidate_path.relative_to(Path(repo_root).resolve())
        except ValueError:
            failures.append(f"{reference} -- outside this repo, so nobody else can follow it")
            continue
        if not candidate_path.exists():
            failures.append(f"{reference} -- no such file in this repo")
            continue
        statuses[reference] = OK

    return statuses, failures
