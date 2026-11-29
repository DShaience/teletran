"""GitHub's search tiers: relax the traction floor rather than return nothing.

The live trial's zero-candidate run was blamed on the operator bug, but its domain
tags fail the strict tier too: "created in the last 180 days AND 25+ stars" returns
0 for a narrow biomedical field, while dropping the star floor returns five on-topic
repos. A niche product is exactly what Teletran is for, so the default must not
starve it.
"""

from __future__ import annotations

import httpx
import pytest

from teletran.collector.sources.github import GitHubSource, search_tiers
from teletran.config import ProductConfig, SourceConfig


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def _config(**source_kwargs) -> ProductConfig:
    sources = {"github": SourceConfig(**source_kwargs)} if source_kwargs else {}
    return ProductConfig(
        product_name="Niche Product",
        domain_tags=["chromosome imaging", "karyotype analysis"],
        sources=sources,
    )


def _responder(monkeypatch: pytest.MonkeyPatch, payloads: list[dict]) -> list[str]:
    """Answer successive calls with successive payloads; record each query."""
    queries: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=None):
        queries.append(params["q"])
        return _FakeResponse(payloads[min(len(queries) - 1, len(payloads) - 1)])

    monkeypatch.setattr(httpx, "get", fake_get)
    return queries


_ITEM = {
    "full_name": "lab/karyotyper",
    "description": "Karyotype analysis",
    "html_url": "https://github.com/lab/karyotyper",
}


def test_a_field_with_traction_never_relaxes(monkeypatch: pytest.MonkeyPatch) -> None:
    queries = _responder(monkeypatch, [{"items": [_ITEM]}])
    source = GitHubSource()

    candidates = source.fetch(_config())

    assert len(candidates) == 1
    assert len(queries) == 1
    assert "stars:>=25" in queries[0]
    assert source.warnings == []


def test_an_empty_strict_search_drops_the_star_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    queries = _responder(monkeypatch, [{"items": []}, {"items": [_ITEM]}])
    source = GitHubSource()

    candidates = source.fetch(_config())

    assert len(candidates) == 1
    assert len(queries) == 2
    assert "stars:>=" in queries[0]
    assert "stars:>=" not in queries[1]
    assert "created:>" in queries[1]
    assert len(source.warnings) == 1
    assert "traction floor was dropped" in source.warnings[0]


def test_nothing_created_recently_falls_back_to_recently_updated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queries = _responder(monkeypatch, [{"items": []}, {"items": []}, {"items": [_ITEM]}])
    source = GitHubSource()

    candidates = source.fetch(_config())

    assert len(candidates) == 1
    assert len(queries) == 3
    assert "pushed:>" in queries[2]
    assert "created:>" not in queries[2]
    assert "may be long-standing" in source.warnings[0]


def test_every_tier_empty_returns_nothing_and_says_nothing_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A genuinely empty field is a real answer, not a degraded run."""
    queries = _responder(monkeypatch, [{"items": []}])
    source = GitHubSource()

    assert source.fetch(_config()) == []
    assert len(queries) == 3
    assert source.warnings == []


def test_min_stars_zero_skips_the_traction_tier_entirely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queries = _responder(monkeypatch, [{"items": [_ITEM]}])
    source = GitHubSource()

    source.fetch(_config(min_stars=0))

    assert "stars:>=" not in queries[0]
    assert source.warnings == []


def test_config_overrides_the_floor_and_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    queries = _responder(monkeypatch, [{"items": [_ITEM]}])

    GitHubSource().fetch(_config(min_stars=3, recency_days=30))

    assert "stars:>=3" in queries[0]


def test_tiers_are_ordered_from_strict_to_loose() -> None:
    tiers = search_tiers(min_stars=25, recency_days=180, cutoff="2026-01-01")

    assert len(tiers) == 3
    assert tiers[0][1] == ""  # the strict tier needs no explanation
    assert all(note for _, note in tiers[1:])  # every relaxation explains itself
