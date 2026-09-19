"""Which sources exist, which will run this cycle, and why the rest won't.

A source that quietly doesn't run is the failure mode this exists to prevent. The
live trial lost a round to a source returning nothing, and a configured token that
nothing reads is just as invisible. Every known source therefore appears in the
status list on every run -- ready, disabled, or unconfigured -- and an unconfigured
one says what configuring it would buy, so the option is discoverable at the moment
it's relevant rather than buried in a README.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable, Literal

from ..config import ProductConfig
from .base import Source
from .sources.arxiv import ArxivSource
from .sources.europepmc import EuropePMCSource
from .sources.github import GitHubSource
from .sources.openalex import OpenAlexSource
from .sources.repo_issues import RepoIssuesSource
from .sources.semantic_scholar import SemanticScholarSource
from .sources.web import HackerNewsSource

State = Literal["ready", "disabled", "unconfigured"]


@dataclass(frozen=True)
class SourceInfo:
    name: str
    factory: Callable[[], Source]
    covers: str
    key_env: str | None = None
    """Environment variable holding a key the source cannot run without."""
    payoff: str = ""
    """What configuring this source would buy, in one line, for the sources table."""


REGISTRY: tuple[SourceInfo, ...] = (
    SourceInfo("github", GitHubSource, "new repositories matching your domain tags"),
    SourceInfo("arxiv", ArxivSource, "preprints in physics, maths and computer science"),
    SourceInfo("repo_issues", RepoIssuesSource, "your own product's open issues"),
    SourceInfo("web", HackerNewsSource, "Hacker News discussion"),
    SourceInfo(
        "europepmc",
        EuropePMCSource,
        "biomedical literature: PubMed, PMC, bioRxiv and medRxiv",
    ),
    SourceInfo(
        "openalex",
        OpenAlexSource,
        "250M+ works across every field, matched by meaning rather than keywords",
        key_env="OPENALEX_API_KEY",
        payoff=(
            "the strongest source for a narrow research domain, where keyword search "
            "returns only generic work. The key is free and self-serve at openalex.org"
        ),
    ),
    SourceInfo(
        "semantic_scholar",
        SemanticScholarSource,
        "200M+ papers with citation context, unauthenticated",
    ),
)


@dataclass(frozen=True)
class CredentialInfo:
    """A credential Teletran can use, and what setting it actually buys.

    No credential is ever required: every source runs without one, or reports itself
    unconfigured. That property is what keeps Teletran installable and usable in one
    sitting, and it should survive every future source.
    """

    env: str
    buys: str
    secret: bool = True
    blocks: str = ""
    """The source that cannot run at all without this, if any."""


CREDENTIALS: tuple[CredentialInfo, ...] = (
    CredentialInfo(
        "OPENALEX_API_KEY",
        "the only source that needs a credential, and the one worth getting: it matches "
        "on meaning rather than keywords, which is what a narrow research domain needs. "
        "Free and self-serve at https://openalex.org",
        blocks="openalex",
    ),
    CredentialInfo(
        "GITHUB_TOKEN",
        "raises GitHub search from 10 to 30 requests/min. Reading issues from a PRIVATE "
        "repo needs the full 'repo' scope -- 'public_repo' is not enough",
    ),
    CredentialInfo(
        "TELETRAN_CONTACT_EMAIL",
        "not a secret: a contact address puts you in the polite pool of OpenAlex, "
        "Crossref and NCBI -- higher limits, and a warning email before any block. It is "
        "sent to those services in the clear",
        secret=False,
    ),
)


@dataclass(frozen=True)
class SourceStatus:
    name: str
    state: State
    detail: str

    def line(self) -> str:
        marker = {"ready": "+", "disabled": "-", "unconfigured": "?"}[self.state]
        return f"  {marker} {self.name}: {self.detail}"


def resolve(config: ProductConfig) -> tuple[list[Source], list[SourceStatus]]:
    """Return the sources to run, and a status for every source Teletran knows about."""
    active: list[Source] = []
    statuses: list[SourceStatus] = []

    for info in REGISTRY:
        source_config = config.sources.get(info.name)
        if source_config is not None and not source_config.enabled:
            statuses.append(
                SourceStatus(info.name, "disabled", f"disabled in poc-mas.yaml -- {info.covers}")
            )
            continue

        key_env = info.key_env
        if source_config is not None and source_config.token_env:
            key_env = source_config.token_env
        if info.key_env and not os.environ.get(key_env or "", "").strip():
            statuses.append(
                SourceStatus(
                    info.name,
                    "unconfigured",
                    f"no {key_env} set -- {info.payoff or info.covers}",
                )
            )
            continue

        active.append(info.factory())
        statuses.append(SourceStatus(info.name, "ready", info.covers))

    return active, statuses
