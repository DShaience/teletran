import httpx
import pytest

from teletran.collector.sources import arxiv
from teletran.collector.sources.arxiv import ArxivSource
from teletran.config import ProductConfig

SAMPLE_ATOM_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2401.12345v1</id>
    <title>  A Paper About
      Multi-Agent Systems  </title>
    <summary>  This paper studies multi-agent
      systems.  </summary>
  </entry>
</feed>
"""


class _FakeResponse:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass


def test_fetch_parses_atom_feed_into_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["params"] = params
        return _FakeResponse(SAMPLE_ATOM_FEED)

    monkeypatch.setattr(httpx, "get", fake_get)

    config = ProductConfig(product_name="Widget", domain_tags=["multi-agent systems"])
    candidates = ArxivSource().fetch(config)

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.id == "arxiv--2401.12345"
    assert candidate.title == "A Paper About Multi-Agent Systems"
    assert candidate.summary == "This paper studies multi-agent systems."
    assert candidate.source == "http://arxiv.org/abs/2401.12345v1"


def test_fetch_returns_empty_without_domain_tags() -> None:
    config = ProductConfig(product_name="Widget")

    assert ArxivSource().fetch(config) == []


EMPTY_ATOM_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"></feed>
"""

EXCLUDING_CONFIG = ProductConfig(
    product_name="Widget", domain_tags=["multi-agent systems"], exclusions=["robotics"]
)


def test_fetch_sends_exclusions_once_when_they_return_results(monkeypatch: pytest.MonkeyPatch) -> None:
    queries = []

    def fake_get(url, params=None, headers=None, timeout=None):
        queries.append(params["search_query"])
        return _FakeResponse(SAMPLE_ATOM_FEED)

    monkeypatch.setattr(httpx, "get", fake_get)

    assert len(ArxivSource().fetch(EXCLUDING_CONFIG)) == 1
    assert queries == ['(all:"multi-agent systems") ANDNOT all:"robotics"']


def test_fetch_retries_without_exclusions_when_they_empty_the_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queries = []

    def fake_get(url, params=None, headers=None, timeout=None):
        queries.append(params["search_query"])
        return _FakeResponse(EMPTY_ATOM_FEED if "ANDNOT" in params["search_query"] else SAMPLE_ATOM_FEED)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(arxiv, "RETRY_DELAY_SECONDS", 0)

    candidates = ArxivSource().fetch(EXCLUDING_CONFIG)

    assert [c.id for c in candidates] == ["arxiv--2401.12345"]
    assert queries == [
        '(all:"multi-agent systems") ANDNOT all:"robotics"',
        'all:"multi-agent systems"',
    ]


def test_fetch_does_not_retry_an_empty_result_without_exclusions(monkeypatch: pytest.MonkeyPatch) -> None:
    queries = []

    def fake_get(url, params=None, headers=None, timeout=None):
        queries.append(params["search_query"])
        return _FakeResponse(EMPTY_ATOM_FEED)

    monkeypatch.setattr(httpx, "get", fake_get)
    config = ProductConfig(product_name="Widget", domain_tags=["multi-agent systems"])

    assert ArxivSource().fetch(config) == []
    assert queries == ['all:"multi-agent systems"']
