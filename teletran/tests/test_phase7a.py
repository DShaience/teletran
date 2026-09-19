"""Phase 7a: triage states, the relevance gate, and Collector exclusions."""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from teletran.collector.run import run_collection_cycle
from teletran.collector.sources import github as github_source
from teletran.collector.sources.arxiv import ArxivSource
from teletran.collector.sources.github import GitHubSource
from teletran.collector.sources.web import HackerNewsSource
from teletran.config import DEFAULT_CONFIG_FILENAME, ProductConfig, save_config
from teletran.ledger import list_entries, load_entry, save_entry
from teletran.mcp_server.server import build_server
from teletran.models import Candidate, LedgerEntry, POCStatus

from brief_helpers import approve_minimal_brief


def _init_repo(tmp_path: Path, **overrides) -> Path:
    save_config(ProductConfig(product_name="Widget", **overrides), tmp_path / DEFAULT_CONFIG_FILENAME)
    approve_minimal_brief(tmp_path)  # scoring is gated on an approved brief
    return tmp_path


def _entry(entry_id: str, status: POCStatus = POCStatus.PENDING) -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title=f"Candidate {entry_id}",
        normalized_title=f"candidate {entry_id}",
        first_seen_at=now,
        last_seen_at=now,
        status=status,
    )


def _candidate(candidate_id: str, title: str, summary: str = "") -> Candidate:
    now = datetime.now(timezone.utc)
    return Candidate(
        id=candidate_id,
        title=title,
        source="https://example.com",
        summary=summary,
        first_seen_at=now,
        last_seen_at=now,
    )


class _StubSource:
    name = "stub"

    def __init__(self, candidates: list[Candidate]) -> None:
        self._candidates = candidates

    def fetch(self, config: ProductConfig) -> list[Candidate]:
        return self._candidates


class _FakeResponse:
    def __init__(self, payload=None, text: str = "", status_code: int = 200) -> None:
        self._payload = payload
        self.text = text
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self):
        return self._payload


def _call(server, name: str, arguments: dict) -> str:
    return asyncio.run(server.call_tool(name, arguments)).content[0].text


def _read(server, uri: str):
    return json.loads(list(asyncio.run(server.read_resource(uri)))[0].content)


def _score(server, candidate_id: str, relevance: float) -> str:
    return _call(
        server,
        "submit_score",
        {
            "candidate_id": candidate_id,
            "relevance": relevance,
            "impact": 3,
            "feasibility": 3,
            "time_to_signal": 3,
            "product_fit": "Fits the pipeline.",
            "impact_for_product": "Speeds it up.",
            "references": ["https://example.com"],
        },
    )


# --- relevance gate -----------------------------------------------------------


def test_score_below_threshold_goes_to_watch_list(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1"))
    server = build_server(repo)

    result = _score(server, "c1", relevance=2)

    assert "watch list" in result
    assert load_entry(repo, "c1").status == POCStatus.WATCHING


def test_score_at_threshold_enters_ranked_table(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1"))
    server = build_server(repo)

    result = _score(server, "c1", relevance=3)

    assert "ranked table" in result
    assert load_entry(repo, "c1").status == POCStatus.SCORED


def test_threshold_comes_from_config(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path, relevance_threshold=4.5)
    save_entry(repo, _entry("c1"))
    server = build_server(repo)

    _score(server, "c1", relevance=4)

    assert load_entry(repo, "c1").status == POCStatus.WATCHING


def test_watch_list_and_ranked_table_are_disjoint(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("low"))
    save_entry(repo, _entry("high"))
    server = build_server(repo)
    _score(server, "low", relevance=1)
    _score(server, "high", relevance=5)

    assert [e["id"] for e in _read(server, "poc-mas://watch-list")] == ["low"]
    assert [e["id"] for e in _read(server, "poc-mas://ranked-table")] == ["high"]


def test_rescoring_a_watched_candidate_can_promote_it(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1"))
    server = build_server(repo)
    _score(server, "c1", relevance=2)

    _score(server, "c1", relevance=4)

    entry = load_entry(repo, "c1")
    assert entry.status == POCStatus.SCORED
    assert len(entry.score_history) == 2


def test_rubric_resource_publishes_the_threshold(tmp_path: Path) -> None:
    server = build_server(_init_repo(tmp_path, relevance_threshold=3.5))

    rubric = _read(server, "poc-mas://rubric")

    assert rubric["relevance_threshold"] == 3.5
    assert "watch-list" in rubric["relevance_gate"]


@pytest.mark.parametrize("bad", [0, 5.5, -1])
def test_relevance_threshold_must_be_on_the_score_scale(bad: float) -> None:
    with pytest.raises(ValidationError):
        ProductConfig(product_name="Widget", relevance_threshold=bad)


@pytest.mark.parametrize(
    "status",
    [POCStatus.GREENLIT, POCStatus.IN_PROGRESS, POCStatus.REJECTED, POCStatus.COMPLETED_PASS],
)
def test_scoring_refuses_candidates_past_the_human_gate(tmp_path: Path, status: POCStatus) -> None:
    """Re-scoring would silently rewrite a human decision -- with the gate, a
    greenlit POC could even be dropped onto the watch list."""
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1", status))
    server = build_server(repo)

    result = _score(server, "c1", relevance=1)

    assert "error" in result
    assert load_entry(repo, "c1").status == status


# --- dismiss ------------------------------------------------------------------


def test_dismiss_records_reason_and_leaves_the_pending_queue(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1"))
    save_entry(repo, _entry("c2"))
    server = build_server(repo)

    result = _call(server, "dismiss", {"candidate_id": "c1", "reason": "interview checklist, not a tool"})

    entry = load_entry(repo, "c1")
    assert "dismissed" in result
    assert entry.status == POCStatus.DISMISSED
    assert entry.decision_reason == "interview checklist, not a tool"
    assert [e["id"] for e in _read(server, "poc-mas://candidates/pending")] == ["c2"]


def test_dismiss_requires_a_reason(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1"))
    server = build_server(repo)

    result = _call(server, "dismiss", {"candidate_id": "c1", "reason": "   "})

    assert "error" in result
    assert load_entry(repo, "c1").status == POCStatus.PENDING


def test_dismiss_only_applies_to_pending(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1", POCStatus.SCORED))
    server = build_server(repo)

    result = _call(server, "dismiss", {"candidate_id": "c1", "reason": "changed my mind"})

    assert "error" in result
    assert load_entry(repo, "c1").status == POCStatus.SCORED


def test_dismiss_validates_candidate_id(tmp_path: Path) -> None:
    server = build_server(_init_repo(tmp_path))

    result = _call(server, "dismiss", {"candidate_id": "../escape", "reason": "x"})

    assert "invalid candidate_id" in result


def test_a_dismissed_candidate_can_still_be_scored(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1", POCStatus.DISMISSED))
    server = build_server(repo)

    _score(server, "c1", relevance=4)

    assert load_entry(repo, "c1").status == POCStatus.SCORED


# --- Collector exclusions: the post-fetch backstop ----------------------------


def test_collector_drops_candidates_matching_an_exclusion(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Widget", exclusions=["face recognition"])
    source = _StubSource(
        [
            _candidate("c1", "kiosk-id", summary="Face Recognition API for kiosks"),
            _candidate("c2", "segmenter", summary="Image segmentation toolkit"),
        ]
    )

    result = run_collection_cycle(tmp_path, config, sources=[source])

    assert result.excluded == 1
    assert result.new == 1
    assert [e.id for e in list_entries(tmp_path)] == ["c2"]
    log = (tmp_path / "poc-results" / "collector.log").read_text(encoding="utf-8")
    assert "matched exclusion 'face recognition'" in log


def test_exclusion_matching_is_whole_word(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Widget", exclusions=["face recognition"])
    source = _StubSource([_candidate("c1", "ui-kit", summary="Interface recognition patterns for UX research")])

    result = run_collection_cycle(tmp_path, config, sources=[source])

    assert result.excluded == 0
    assert result.new == 1


def test_exclusion_matches_terms_that_end_in_a_symbol(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Widget", exclusions=["C++"])
    source = _StubSource([_candidate("c1", "fastcv", summary="A C++ vision library")])

    result = run_collection_cycle(tmp_path, config, sources=[source])

    assert result.excluded == 1


# --- Collector exclusions: query-level negative terms -------------------------


def test_github_query_adds_capped_not_clauses(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured.setdefault("q", params["q"])
        return _FakeResponse({"items": []})

    monkeypatch.setattr(httpx, "get", fake_get)
    cap = github_source.MAX_EXCLUSIONS_PER_QUERY
    config = ProductConfig(
        product_name="Widget",
        domain_tags=["computer vision"],
        exclusions=[f"term {i}" for i in range(cap + 2)],
    )

    GitHubSource().fetch(config)

    q = captured["q"]
    assert '"computer vision" NOT "term 0"' in q
    assert q.count(" NOT ") == cap
    assert q.index(" NOT ") < q.index("in:name,description")


def test_github_query_unchanged_without_exclusions(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured.setdefault("q", params["q"])
        return _FakeResponse({"items": []})

    monkeypatch.setattr(httpx, "get", fake_get)

    GitHubSource().fetch(ProductConfig(product_name="Widget", domain_tags=["computer vision"]))

    assert " NOT " not in captured["q"]


EMPTY_ATOM_FEED = '<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"></feed>'


def test_arxiv_query_parenthesises_the_or_group_before_andnot(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        # The empty feed makes arXiv retry without exclusions, so keep the first query.
        captured.setdefault("q", params["search_query"])
        return _FakeResponse(text=EMPTY_ATOM_FEED)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr("teletran.collector.sources.arxiv.RETRY_DELAY_SECONDS", 0)
    config = ProductConfig(
        product_name="Widget",
        domain_tags=["computer vision", "object detection"],
        exclusions=["face recognition"],
    )

    ArxivSource().fetch(config)

    assert captured["q"] == '(all:"computer vision" OR all:"object detection") ANDNOT all:"face recognition"'


def test_arxiv_query_unchanged_without_exclusions(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["q"] = params["search_query"]
        return _FakeResponse(text=EMPTY_ATOM_FEED)

    monkeypatch.setattr(httpx, "get", fake_get)

    ArxivSource().fetch(ProductConfig(product_name="Widget", domain_tags=["computer vision", "object detection"]))

    assert captured["q"] == 'all:"computer vision" OR all:"object detection"'


def test_hn_query_only_excludes_plain_single_words(monkeypatch: pytest.MonkeyPatch) -> None:
    """Algolia returns nothing at all for a quoted negative phrase, so phrases,
    hyphenated terms and symbols must never reach the query -- they're left to the
    post-fetch filter."""
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["query"] = params["query"]
        return _FakeResponse({"hits": []})

    monkeypatch.setattr(httpx, "get", fake_get)
    config = ProductConfig(
        product_name="Widget",
        domain_tags=["computer vision"],
        exclusions=["face recognition", "drones", "real-time", '"quoted"', "C++"],
    )

    HackerNewsSource().fetch(config)

    assert captured["query"] == "computer vision -drones"
