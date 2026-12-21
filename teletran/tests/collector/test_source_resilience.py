"""Every source must survive a slow response, not lose a cycle to one.

arXiv timed out in all three live trial rounds, and each time that source silently
contributed nothing. Phase 8b gave the new sources a shared retry; these tests exist
so the older ones can't drift back out of it -- the first version of that change
migrated only four of seven.
"""

from __future__ import annotations

import httpx
import pytest

from teletran.collector.sources.arxiv import ArxivSource
from teletran.collector.sources.europepmc import EuropePMCSource
from teletran.collector.sources.github import GitHubSource
from teletran.collector.sources.repo_issues import RepoIssuesSource
from teletran.collector.sources.semantic_scholar import SemanticScholarSource
from teletran.collector.sources.web import HackerNewsSource
from teletran.config import ProductConfig, SourceConfig

EMPTY_ATOM = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
)


class _Response:
    def __init__(self, payload=None, text: str = "", status_code: int = 200) -> None:
        self._payload = payload if payload is not None else {}
        self.text = text
        self.status_code = status_code
        self.headers: dict[str, str] = {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=None, response=self)  # type: ignore[arg-type]

    def json(self):
        return self._payload


def _config() -> ProductConfig:
    return ProductConfig(
        product_name="Widget",
        domain_tags=["vision"],
        sources={"repo_issues": SourceConfig(repo="owner/name")},
    )


SOURCES = [
    pytest.param(GitHubSource, {"items": []}, "", id="github"),
    pytest.param(ArxivSource, None, EMPTY_ATOM, id="arxiv"),
    pytest.param(HackerNewsSource, {"hits": []}, "", id="hacker_news"),
    pytest.param(RepoIssuesSource, [], "", id="repo_issues"),
    pytest.param(EuropePMCSource, {"resultList": {"result": []}}, "", id="europepmc"),
    pytest.param(SemanticScholarSource, {"data": []}, "", id="semantic_scholar"),
]


@pytest.mark.parametrize("factory,payload,text", SOURCES)
def test_a_timeout_is_retried_rather_than_losing_the_source(
    monkeypatch: pytest.MonkeyPatch, factory, payload, text
) -> None:
    calls: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ReadTimeout("too slow")
        return _Response(payload, text)

    monkeypatch.setattr(httpx, "get", fake_get)

    factory().fetch(_config())  # must not raise

    assert len(calls) >= 2, "the source gave up instead of retrying"


@pytest.mark.parametrize("factory,payload,text", SOURCES)
def test_a_retry_is_reported_not_swallowed(
    monkeypatch: pytest.MonkeyPatch, factory, payload, text
) -> None:
    """A run that limped must be distinguishable from a clean one."""
    calls: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ReadTimeout("too slow")
        return _Response(payload, text)

    monkeypatch.setattr(httpx, "get", fake_get)
    source = factory()

    source.fetch(_config())

    assert any("retried once" in warning for warning in source.warnings)


def test_repo_issues_explains_a_404_instead_of_repeating_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GitHub answers 404, not 403, for a repo the caller can't see, so an auth problem
    reads as a typo. The trial hit this in every round."""

    def fake_get(url, params=None, headers=None, timeout=None):
        return _Response([], status_code=404)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    with pytest.raises(RuntimeError) as excinfo:
        RepoIssuesSource().fetch(_config())

    message = str(excinfo.value)
    assert "owner/name" in message
    assert "private" in message
    assert "no GitHub token is loaded" in message
    assert "'repo' scope" in message  # public_repo is not enough, which is the real trap


def test_a_404_with_a_token_configured_does_not_blame_the_missing_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "a-token")

    def fake_get(url, params=None, headers=None, timeout=None):
        return _Response([], status_code=404)

    monkeypatch.setattr(httpx, "get", fake_get)
    config = ProductConfig(
        product_name="Widget",
        domain_tags=["vision"],
        sources={"repo_issues": SourceConfig(repo="owner/name", token_env="GH_TOKEN")},
    )

    with pytest.raises(RuntimeError) as excinfo:
        RepoIssuesSource().fetch(config)

    assert "no token_env is configured" not in str(excinfo.value)
