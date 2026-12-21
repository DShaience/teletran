"""How each source's query is built, and the quirks of each API it encodes.

GitHub's shared operator budget and the source warning channel came from the Phase 8a trial.

The trial's 422 came from capping tag ORs and exclusion NOTs independently, so a normal
brief (3 tags, 4+ exclusions) exceeded GitHub's limit of five operators per query and the
whole source returned nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from teletran.collector.run import run_collection_cycle
from teletran.collector.sources.github import (
    MAX_QUERY_OPERATORS,
    MAX_QUERY_TEXT_CHARS,
    GitHubSource,
    build_query,
)
from teletran.config import ProductConfig
from teletran.models import Candidate


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def _config(tags: int, exclusions: int, term: str = "term") -> ProductConfig:
    return ProductConfig(
        product_name="Widget",
        domain_tags=[f"tag {index}" for index in range(tags)],
        exclusions=[f"{term} {index}" for index in range(exclusions)],
    )


QUALIFIERS = "in:name,description created:>2026-01-01 stars:>=25"


def _operators(query: str) -> int:
    return query.count(" OR ") + query.count(" NOT ")


# --- the operator budget -----------------------------------------------------


@pytest.mark.parametrize(
    "tags,exclusions",
    [(3, 5), (3, 4), (2, 5), (1, 6), (3, 0), (1, 0), (2, 3)],
)
def test_query_never_exceeds_githubs_operator_limit(tags: int, exclusions: int) -> None:
    query = build_query(_config(tags, exclusions), QUALIFIERS)

    assert _operators(query) <= MAX_QUERY_OPERATORS


def test_tags_claim_operators_first_and_exclusions_take_what_is_left() -> None:
    """Exclusions only save result slots -- run_collection_cycle filters them out of the
    results regardless -- so a tag is never dropped to make room for one."""
    query = build_query(_config(3, 5), QUALIFIERS)

    assert query.count(" OR ") == 2  # all three tags survive
    assert query.count(" NOT ") == 3  # 5 - 2 already spent
    assert '"tag 2"' in query


def test_a_single_tag_still_gets_the_full_exclusion_cap() -> None:
    query = build_query(_config(1, 6), QUALIFIERS)

    assert query.count(" NOT ") == 5


def test_query_never_uses_the_minus_form() -> None:
    """GitHub accepts the minus form on free text and then matches nothing at all, which
    is worse than the 422: it fails silently (verified against the live API 2026-09-14)."""
    query = build_query(_config(3, 5), QUALIFIERS)

    assert '-"' not in query


# --- the 256-character text budget -------------------------------------------


def test_long_exclusions_are_trimmed_to_the_text_budget() -> None:
    config = _config(2, 5, term="an extremely long exclusion phrase about something")

    query = build_query(config, QUALIFIERS)

    searchable = query.split(" in:name,description")[0]
    text_length = len(searchable.replace(" OR ", " ").replace(" NOT ", " "))
    assert text_length <= MAX_QUERY_TEXT_CHARS
    assert '"tag 0"' in query  # tags survive the trim


def test_at_least_one_tag_survives_even_when_tags_alone_are_too_long() -> None:
    config = ProductConfig(product_name="Widget", domain_tags=["x" * 200, "y" * 200, "z" * 200])

    query = build_query(config, QUALIFIERS)

    assert query.count('"') >= 2
    assert "in:name,description" in query


# --- incomplete results ------------------------------------------------------


def test_incomplete_results_is_reported_as_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get(url, params=None, headers=None, timeout=None):
        return _FakeResponse({"incomplete_results": True, "items": []})

    monkeypatch.setattr(httpx, "get", fake_get)
    source = GitHubSource()

    source.fetch(_config(1, 0))

    assert len(source.warnings) == 1
    assert "incomplete_results" in source.warnings[0]


def test_a_clean_run_records_no_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get(url, params=None, headers=None, timeout=None):
        return _FakeResponse({"incomplete_results": False, "items": []})

    monkeypatch.setattr(httpx, "get", fake_get)
    source = GitHubSource()

    source.fetch(_config(1, 0))

    assert source.warnings == []


class _WarningSource:
    name = "stub"

    def __init__(self) -> None:
        self.warnings = ["degraded but not failed"]

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        now = datetime.now(timezone.utc)
        return [
            Candidate(
                id="stub--one",
                title="A candidate",
                source="https://example.test/one",
                first_seen_at=now,
                last_seen_at=now,
                summary="",
            )
        ]


def test_collection_cycle_surfaces_source_warnings(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Widget", domain_tags=["vision"])

    result = run_collection_cycle(tmp_path, config, sources=[_WarningSource()])

    assert result.new == 1
    assert len(result.warnings) == 1
    assert "degraded but not failed" in result.warnings[0]
    log = (tmp_path / "poc-results" / "collector.log").read_text(encoding="utf-8")
    assert "WARNING source=stub" in log


# --- each source's query syntax ------------------------------------------------

from teletran.collector.sources.arxiv import ArxivSource  # noqa: E402
from teletran.collector.sources.web import HackerNewsSource  # noqa: E402

EMPTY_ATOM_FEED = '<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'


class _TextResponse(_FakeResponse):
    def __init__(self, text: str) -> None:
        super().__init__({})
        self.text = text


def _capture(monkeypatch, key: str, response):
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured.setdefault("params", params)
        return response

    monkeypatch.setattr(httpx, "get", fake_get)
    return captured


def test_github_quotes_phrases_and_searches_names_and_descriptions_only(monkeypatch) -> None:
    """Regression (first trial): unquoted tags ANDed every bare word; matching readmes
    pulled in awesome-lists."""
    captured = _capture(monkeypatch, "q", _FakeResponse({"items": []}))

    GitHubSource().fetch(ProductConfig(product_name="W", domain_tags=["computer vision", "aneuploidy detection"]))

    query = captured["params"]["q"]
    assert '"computer vision" OR "aneuploidy detection"' in query
    assert "in:name,description " in query + " " and "readme" not in query
    assert "created:>" in query and "stars:>=" in query


@pytest.mark.parametrize(
    ("exclusions", "expected"),
    [
        (["face recognition"], '(all:"computer vision" OR all:"object detection") ANDNOT all:"face recognition"'),
        ([], 'all:"computer vision" OR all:"object detection"'),
    ],
)
def test_arxiv_groups_the_or_clause_before_andnot(monkeypatch, exclusions, expected) -> None:
    captured = _capture(monkeypatch, "search_query", _TextResponse(EMPTY_ATOM_FEED))
    monkeypatch.setattr("teletran.collector.sources.arxiv.RETRY_DELAY_SECONDS", 0)

    ArxivSource().fetch(ProductConfig(product_name="W", domain_tags=["computer vision", "object detection"],
                                      exclusions=exclusions))

    assert captured["params"]["search_query"] == expected


def test_hacker_news_only_negates_plain_single_words(monkeypatch) -> None:
    """Algolia returns nothing at all for a quoted negative phrase, which would silently
    empty the source; phrases and symbols are left to the post-fetch filter."""
    captured = _capture(monkeypatch, "query", _FakeResponse({"hits": []}))

    HackerNewsSource().fetch(ProductConfig(product_name="W", domain_tags=["computer vision"],
                                           exclusions=["face recognition", "drones", "real-time", '"quoted"', "C++"]))

    assert captured["params"]["query"] == "computer vision -drones"
