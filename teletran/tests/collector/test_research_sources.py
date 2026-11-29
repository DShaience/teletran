"""Europe PMC, OpenAlex and Semantic Scholar: the venues a research product publishes in.

The live trial searched GitHub, arXiv and Hacker News for work that a biomedical
imaging field never posts there, and concluded its candidates were "generically
on-topic". These three sources are the answer to that, and each has a quirk that only
showed up against the live API -- recorded here so a refactor can't quietly undo it.
"""

from __future__ import annotations

import httpx
import pytest

from teletran.collector.sources import europepmc, openalex, semantic_scholar
from teletran.collector.sources.europepmc import EuropePMCSource
from teletran.collector.sources.openalex import (
    OpenAlexKeyMissing,
    OpenAlexSource,
    build_semantic_query,
    reconstruct_abstract,
)
from teletran.collector.sources.semantic_scholar import SemanticScholarSource
from teletran.config import ProductConfig, SourceConfig


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def _capture(monkeypatch: pytest.MonkeyPatch, payload: dict) -> dict:
    captured: dict = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["url"] = url
        captured["params"] = params or {}
        captured["headers"] = headers or {}
        return _FakeResponse(payload)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr("teletran.collector.http._sleep", lambda seconds: None)
    return captured


def _config(**kwargs) -> ProductConfig:
    base = dict(
        product_name="Chromosome Imaging",
        description="A pipeline that segments chromosomes in microscopy images",
        domain_tags=["chromosome imaging", "karyotype analysis"],
        exclusions=["wheat", "maize"],
    )
    base.update(kwargs)
    return ProductConfig(**base)


# --- Europe PMC --------------------------------------------------------------


EPMC_PAYLOAD = {
    "resultList": {
        "result": [
            {
                "id": "42711126",
                "source": "MED",
                "title": "Prenatal cytogenetic analysis",
                "abstractText": "A study of karyotype analysis in prenatal diagnosis.",
                "doi": "10.3760/cma.j.cn511374",
            }
        ]
    }
}


def test_europepmc_scopes_to_title_and_abstract(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without TITLE_ABS, a paper that merely cites the term in its bibliography matches."""
    captured = _capture(monkeypatch, EPMC_PAYLOAD)

    EuropePMCSource().fetch(_config())

    query = captured["params"]["query"]
    assert 'TITLE_ABS:"chromosome imaging"' in query
    assert " OR " in query
    assert "FIRST_PDATE:[" in query
    assert 'NOT (TITLE_ABS:"wheat" OR TITLE_ABS:"maize")' in query
    assert captured["params"]["resultType"] == "core"  # the type that carries abstracts


def test_europepmc_maps_a_record_to_a_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture(monkeypatch, EPMC_PAYLOAD)

    candidates = EuropePMCSource().fetch(_config())

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.id == "epmc--MED-42711126"
    assert candidate.source == "https://europepmc.org/article/MED/42711126"
    assert "karyotype analysis" in candidate.summary


def test_europepmc_skips_a_record_with_no_title(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture(monkeypatch, {"resultList": {"result": [{"id": "1", "source": "MED"}]}})

    assert EuropePMCSource().fetch(_config()) == []


def test_europepmc_needs_domain_tags() -> None:
    assert EuropePMCSource().fetch(ProductConfig(product_name="Widget")) == []


# --- OpenAlex ----------------------------------------------------------------


OPENALEX_PAYLOAD = {
    "results": [
        {
            "id": "https://openalex.org/W7125947814",
            "display_name": "An Explainable AI Framework for Chromosomal Anomaly Detection",
            "publication_date": "2026-01-01",
            "relevance_score": 0.89,
            "abstract_inverted_index": {"Chromosome": [0], "segmentation": [1], "works": [2]},
            "primary_location": {"landing_page_url": "https://doi.org/10.1007/xyz"},
        }
    ]
}


def test_openalex_refuses_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenAlex made keys mandatory in February 2026; there is no anonymous fallback."""
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)

    with pytest.raises(OpenAlexKeyMissing) as excinfo:
        OpenAlexSource().fetch(_config())

    assert "OPENALEX_API_KEY" in str(excinfo.value)
    assert "openalex.org" in str(excinfo.value)  # tells the reader where to get one


def test_openalex_filters_by_publication_year_not_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """from_publication_date is rejected alongside semantic search -- verified live, 400."""
    monkeypatch.setenv("OPENALEX_API_KEY", "test-key")
    captured = _capture(monkeypatch, OPENALEX_PAYLOAD)

    OpenAlexSource().fetch(_config())

    assert "publication_year:>" in captured["params"]["filter"]
    assert "from_publication_date" not in captured["params"]["filter"]
    assert "search.semantic" in captured["params"]
    assert captured["headers"]["Authorization"] == "Bearer test-key"


def test_openalex_always_constrains_recency(monkeypatch: pytest.MonkeyPatch) -> None:
    """A semantic query with no date filter returns work from the 1990s, ranked purely
    by similarity -- which is not a feed of new developments."""
    monkeypatch.setenv("OPENALEX_API_KEY", "test-key")
    captured = _capture(monkeypatch, OPENALEX_PAYLOAD)

    OpenAlexSource().fetch(_config())

    assert captured["params"]["filter"]


def test_openalex_honours_a_configured_token_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    monkeypatch.setenv("MY_OWN_KEY", "other-key")
    captured = _capture(monkeypatch, OPENALEX_PAYLOAD)

    OpenAlexSource().fetch(_config(sources={"openalex": SourceConfig(token_env="MY_OWN_KEY")}))

    assert captured["headers"]["Authorization"] == "Bearer other-key"


def test_openalex_maps_a_work_to_a_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENALEX_API_KEY", "test-key")
    _capture(monkeypatch, OPENALEX_PAYLOAD)

    candidates = OpenAlexSource().fetch(_config())

    assert len(candidates) == 1
    assert candidates[0].id == "oa--W7125947814"
    assert candidates[0].source == "https://doi.org/10.1007/xyz"
    assert candidates[0].summary == "Chromosome segmentation works"


def test_semantic_query_prefers_a_sentence_over_a_bag_of_tags() -> None:
    """The query is embedded and compared by meaning, so prose beats keywords."""
    with_description = build_semantic_query(_config())
    assert with_description.startswith("A pipeline that segments")
    assert "chromosome imaging" in with_description

    without = build_semantic_query(_config(description=""))
    assert without == "chromosome imaging, karyotype analysis"


def test_abstract_reconstruction_handles_a_missing_index() -> None:
    """Coverage is partial: roughly half of recent records carry no abstract at all."""
    assert reconstruct_abstract(None) == ""
    assert reconstruct_abstract({}) == ""
    assert reconstruct_abstract({"second": [1], "first": [0]}) == "first second"
    assert reconstruct_abstract({"the": [0, 2], "and": [1]}) == "the and the"


# --- Semantic Scholar --------------------------------------------------------


S2_PAYLOAD = {
    "data": [
        {
            "paperId": "efc45d8a1640db342c2ca1e9701d7d102414a86c",
            "title": "A comprehensive foundation model for cytogenetics",
            "abstract": "We present a foundation model for karyotype analysis.",
            "publicationDate": "2026-03-27",
            "url": "https://www.semanticscholar.org/paper/efc45d8a",
        }
    ]
}


def test_semantic_scholar_uses_its_own_boolean_dialect(monkeypatch: pytest.MonkeyPatch) -> None:
    """`|` for OR and `-` for exclusion, with no five-operator ceiling to budget for."""
    captured = _capture(monkeypatch, S2_PAYLOAD)

    SemanticScholarSource().fetch(_config())

    query = captured["params"]["query"]
    assert '"chromosome imaging" | "karyotype analysis"' in query
    assert '-"wheat"' in query


def test_semantic_scholar_takes_relevance_order_not_newest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sorting by date surfaced case reports published that morning and lost abstracts
    for 8 of 20 results; relevance order surfaced the field's foundation models."""
    captured = _capture(monkeypatch, S2_PAYLOAD)

    SemanticScholarSource().fetch(_config())

    assert "sort" not in captured["params"]
    assert captured["params"]["publicationDateOrYear"].endswith(":")


def test_semantic_scholar_runs_unauthenticated_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keys aren't issued to free-domain addresses or third-party apps any more."""
    captured = _capture(monkeypatch, S2_PAYLOAD)

    candidates = SemanticScholarSource().fetch(_config())

    assert "x-api-key" not in captured["headers"]
    assert candidates[0].id == "s2--efc45d8a1640db342c2ca1e9701d7d102414a86c"
    assert "foundation model" in candidates[0].summary


def test_semantic_scholar_sends_a_key_when_one_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S2_KEY", "rare-key")
    captured = _capture(monkeypatch, S2_PAYLOAD)

    SemanticScholarSource().fetch(
        _config(sources={"semantic_scholar": SourceConfig(token_env="S2_KEY")})
    )

    assert captured["headers"]["x-api-key"] == "rare-key"


@pytest.mark.parametrize(
    "module,attribute",
    [
        (europepmc, "RECENCY_WINDOW_DAYS"),
        (semantic_scholar, "RECENCY_WINDOW_DAYS"),
        (openalex, "RECENCY_WINDOW_YEARS"),
    ],
)
def test_every_research_source_bounds_recency(module, attribute: str) -> None:
    """Papers are slower than commits, but unbounded means "everything ever written"."""
    assert getattr(module, attribute) > 0
