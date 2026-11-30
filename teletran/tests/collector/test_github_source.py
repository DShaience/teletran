import httpx
import pytest

from teletran.collector.sources.github import GitHubSource
from teletran.config import ProductConfig


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def test_fetch_maps_search_results_to_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "items": [
            {
                "full_name": "octocat/hello-world",
                "description": "An example repository",
                "html_url": "https://github.com/octocat/hello-world",
            }
        ]
    }
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["url"] = url
        captured["params"] = params
        captured["headers"] = headers
        return _FakeResponse(payload)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    config = ProductConfig(product_name="Widget", domain_tags=["computer vision"])
    candidates = GitHubSource().fetch(config)

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.id == "gh--octocat--hello-world"
    assert "octocat/hello-world" in candidate.title
    assert candidate.source == "https://github.com/octocat/hello-world"
    assert "Authorization" not in captured["headers"]


def test_fetch_returns_empty_without_domain_tags() -> None:
    config = ProductConfig(product_name="Widget")

    assert GitHubSource().fetch(config) == []


def test_fetch_includes_auth_header_when_token_env_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_GH_TOKEN", "secret-token")
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["headers"] = headers
        return _FakeResponse({"items": []})

    monkeypatch.setattr(httpx, "get", fake_get)

    config = ProductConfig(
        product_name="Widget",
        domain_tags=["computer vision"],
        sources={"github": {"token_env": "FAKE_GH_TOKEN"}},
    )
    GitHubSource().fetch(config)

    assert captured["headers"]["Authorization"] == "Bearer secret-token"


def test_fetch_omits_auth_header_when_token_env_var_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MISSING_TOKEN", raising=False)
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["headers"] = headers
        return _FakeResponse({"items": []})

    monkeypatch.setattr(httpx, "get", fake_get)

    config = ProductConfig(
        product_name="Widget",
        domain_tags=["computer vision"],
        sources={"github": {"token_env": "MISSING_TOKEN"}},
    )
    GitHubSource().fetch(config)

    assert "Authorization" not in captured["headers"]


def test_fetch_uses_github_token_when_no_token_env_is_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    # Real bug: a loaded GITHUB_TOKEN was ignored unless the config named it, so runs
    # searched unauthenticated at a third of the rate.
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["headers"] = headers
        return _FakeResponse({"items": []})

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setenv("GITHUB_TOKEN", "default-token")

    GitHubSource().fetch(ProductConfig(product_name="Widget", domain_tags=["computer vision"]))

    assert captured["headers"]["Authorization"] == "Bearer default-token"
