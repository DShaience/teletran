import httpx
import pytest

from teletran.collector.sources.repo_issues import RepoIssuesSource
from teletran.config import ProductConfig


class _FakeResponse:
    def __init__(self, payload, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self):
        return self._payload


def test_fetch_returns_empty_without_configured_repo() -> None:
    config = ProductConfig(product_name="Widget")

    assert RepoIssuesSource().fetch(config) == []


def test_fetch_maps_issues_and_skips_pull_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = [
        {
            "number": 42,
            "title": "Support batching",
            "html_url": "https://github.com/acme/widget/issues/42",
            "body": "It would help to batch requests.",
        },
        {
            "number": 43,
            "title": "A pull request, not an issue",
            "html_url": "https://github.com/acme/widget/pull/43",
            "pull_request": {"url": "https://api.github.com/repos/acme/widget/pulls/43"},
        },
    ]
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        return _FakeResponse(payload)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    config = ProductConfig(product_name="Widget", sources={"repo_issues": {"repo": "acme/widget"}})
    candidates = RepoIssuesSource().fetch(config)

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.id == "issue--acme--widget--42"
    assert candidate.title == "Support batching"
    assert captured["url"] == "https://api.github.com/repos/acme/widget/issues"
    assert "Authorization" not in captured["headers"]


def test_fetch_includes_auth_header_when_token_env_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_GH_TOKEN", "secret-token")
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["headers"] = headers
        return _FakeResponse([])

    monkeypatch.setattr(httpx, "get", fake_get)

    config = ProductConfig(
        product_name="Widget",
        sources={"repo_issues": {"repo": "acme/widget", "token_env": "FAKE_GH_TOKEN"}},
    )
    RepoIssuesSource().fetch(config)

    assert captured["headers"]["Authorization"] == "Bearer secret-token"
