"""Provenance (PRD §12.2): how the Collector found each candidate, recorded raw and
kept separate from anything an agent later inferred."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from helpers import entry
from teletran.collector.run import run_collection_cycle
from teletran.collector.sources.github import GitHubSource
from teletran.config import ProductConfig
from teletran.ledger import list_entries, load_entry
from teletran.models import CURRENT_SCHEMA_VERSION


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def test_github_records_the_query_rank_and_star_count(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "items": [
            {
                "full_name": "lab/karyotyper",
                "description": "Karyotype analysis",
                "html_url": "https://github.com/lab/karyotyper",
                "stargazers_count": 42,
            }
        ]
    }
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _FakeResponse(payload))

    candidates = GitHubSource().fetch(
        ProductConfig(product_name="Widget", domain_tags=["karyotype analysis"])
    )

    provenance = candidates[0].provenance
    assert provenance is not None
    assert provenance.source == "github"
    assert "karyotype analysis" in provenance.query
    assert provenance.rank == 1
    assert provenance.signal["stars"] == 42.0
    assert provenance.origin == "collector"


def test_a_relaxed_search_says_so_in_the_provenance(monkeypatch: pytest.MonkeyPatch) -> None:
    """Which tier answered is itself a signal: these results cleared a lower bar."""
    calls: list[str] = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(params["q"])
        if len(calls) == 1:
            return _FakeResponse({"items": []})
        return _FakeResponse(
            {
                "items": [
                    {
                        "full_name": "lab/new-thing",
                        "description": "brand new",
                        "html_url": "https://github.com/lab/new-thing",
                        "stargazers_count": 1,
                    }
                ]
            }
        )

    monkeypatch.setattr(httpx, "get", fake_get)

    candidates = GitHubSource().fetch(
        ProductConfig(product_name="Widget", domain_tags=["karyotype analysis"])
    )

    assert "relaxing" in candidates[0].provenance.note
    assert "stars:>=" not in candidates[0].provenance.query


def test_provenance_survives_into_the_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "items": [
            {
                "full_name": "lab/tool",
                "description": "a tool",
                "html_url": "https://github.com/lab/tool",
                "stargazers_count": 7,
            }
        ]
    }
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _FakeResponse(payload))
    config = ProductConfig(product_name="Widget", domain_tags=["vision"])

    run_collection_cycle(tmp_path, config, sources=[GitHubSource()])

    entry = list_entries(tmp_path)[0]
    assert entry.provenance is not None
    assert entry.provenance.signal["stars"] == 7.0
    assert entry.schema_version == CURRENT_SCHEMA_VERSION


def test_an_older_entry_has_no_invented_provenance(tmp_path: Path) -> None:
    """A version-2 entry's query is gone and can't be reconstructed."""
    entry(tmp_path, "gh--old--entry", schema_version=2)

    loaded = load_entry(tmp_path, "gh--old--entry")

    assert loaded.provenance is None and loaded.schema_version == 2
