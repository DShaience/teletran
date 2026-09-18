"""Regression tests for the issues surfaced by the first live trial (TRIAL_FINDINGS)."""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from teletran.collector.run import run_collection_cycle
from teletran.collector.sources.github import GitHubSource
from teletran.config import DEFAULT_CONFIG_FILENAME, ProductConfig, save_config
from teletran.ledger import entry_path, list_entries, load_entry, save_entry
from teletran.mcp_server.server import build_server
from teletran.models import Candidate, LedgerEntry, POCStatus
from teletran.state import run_state_path
from teletran.util import InvalidEntryIdError, is_valid_entry_id

from brief_helpers import approve_minimal_brief


def _init_repo(tmp_path: Path, **overrides) -> Path:
    save_config(ProductConfig(product_name="Widget", **overrides), tmp_path / DEFAULT_CONFIG_FILENAME)
    return tmp_path


def _entry(entry_id: str, title: str, status: POCStatus = POCStatus.PENDING) -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title=title,
        normalized_title=title.lower(),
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

    def __init__(self, candidates):
        self._candidates = candidates

    def fetch(self, config):
        return self._candidates


async def _call_tool(server, name: str, arguments: dict) -> str:
    result = await server.call_tool(name, arguments)
    return result.content[0].text


async def _read_resource(server, uri: str) -> str:
    return list(await server.read_resource(uri))[0].content


GROUNDING = {
    "product_fit": "Addresses the pipeline's slow inputs.",
    "impact_for_product": "Halves processing time.",
    "references": ["https://example.com"],
}


# --- the Collector's raw signal must survive into the ledger ------------------


def test_collector_summary_is_retained_in_the_ledger(tmp_path: Path) -> None:
    """The human reviewing a ranked table needs the source's own description, not
    just a title and whatever score the agent wrote."""
    config = ProductConfig(product_name="Widget")
    source = _StubSource([_candidate("c1", "Some repo", summary="A tool for chromosome imaging")])

    run_collection_cycle(tmp_path, config, sources=[source])

    entry = list_entries(tmp_path)[0]
    assert entry.summary == "A tool for chromosome imaging"


# --- score scale --------------------------------------------------------------


def test_rubric_resource_declares_the_scale_and_direction(tmp_path: Path) -> None:
    server = build_server(_init_repo(tmp_path))

    payload = json.loads(asyncio.run(_read_resource(server, "poc-mas://rubric")))

    assert payload["scale"]["min"] == 1
    assert payload["scale"]["max"] == 5
    assert "Higher is better" in payload["scale"]["direction"]


@pytest.mark.parametrize("bad_value", [0, 10, -1, 5.5])
def test_submit_score_rejects_out_of_range_scores(tmp_path: Path, bad_value: float) -> None:
    repo_root = _init_repo(tmp_path)
    approve_minimal_brief(repo_root)
    save_entry(repo_root, _entry("c1", "Candidate"))
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(
            server,
            "submit_score",
            {
                "candidate_id": "c1",
                "relevance": bad_value,
                "impact": 3,
                "feasibility": 3,
                "time_to_signal": 3,
                **GROUNDING,
            },
        )
    )

    assert "between 1 and 5" in result
    assert load_entry(repo_root, "c1").status == POCStatus.PENDING  # unchanged


def test_submit_score_accepts_in_range_scores(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    approve_minimal_brief(repo_root)
    save_entry(repo_root, _entry("c1", "Candidate"))
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(
            server,
            "submit_score",
            {
                "candidate_id": "c1",
                "relevance": 1,
                "impact": 5,
                "feasibility": 3,
                "time_to_signal": 2.5,
                **GROUNDING,
            },
        )
    )

    assert "error" not in result
    # relevance 1 is in range, but below the default relevance gate
    assert load_entry(repo_root, "c1").status == POCStatus.WATCHING


# --- entry id validation ------------------------------------------------------


@pytest.mark.parametrize(
    "bad_id",
    ["../escape", "..", "a/b", "a\\b", ".hidden", "", "with space", "-leading-dash"],
)
def test_invalid_entry_ids_are_rejected(bad_id: str) -> None:
    assert not is_valid_entry_id(bad_id)


@pytest.mark.parametrize("good_id", ["gh--octocat--hello-world", "arxiv--2401.12345", "hn--123", "POC-1"])
def test_real_source_ids_are_accepted(good_id: str) -> None:
    assert is_valid_entry_id(good_id)


def test_path_builders_refuse_traversal_ids(tmp_path: Path) -> None:
    with pytest.raises(InvalidEntryIdError):
        entry_path(tmp_path, "../../escape")
    with pytest.raises(InvalidEntryIdError):
        run_state_path(tmp_path, "../../escape")


def test_tools_reject_traversal_candidate_id_without_touching_disk(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(
            server,
            "report_outcome",
            {
                "candidate_id": "../../../escaped",
                "status": "completed-pass",
                "evidence": "x",
                "summary": "x",
                "recommendation": "x",
            },
        )
    )

    assert "invalid candidate_id" in result
    assert not (tmp_path.parent / "escaped").exists()


def test_collector_skips_candidates_with_unusable_ids(tmp_path: Path) -> None:
    config = ProductConfig(product_name="Widget")
    source = _StubSource([_candidate("../evil", "Bad"), _candidate("good-1", "Fine")])

    result = run_collection_cycle(tmp_path, config, sources=[source])

    assert result.skipped == 1
    assert result.new == 1
    assert [e.id for e in list_entries(tmp_path)] == ["good-1"]


# --- GitHub query shape -------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def test_github_query_quotes_phrases_and_filters_for_new_traction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unquoted tags ANDed every bare word, which matched almost nothing and
    returned incidental junk (see TRIAL_FINDINGS finding 6)."""
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured.setdefault("params", params)
        return _FakeResponse({"items": []})

    monkeypatch.setattr(httpx, "get", fake_get)

    config = ProductConfig(
        product_name="Widget", domain_tags=["computer vision", "aneuploidy detection"]
    )
    GitHubSource().fetch(config)

    query = captured["params"]["q"]
    assert '"computer vision" OR "aneuploidy detection"' in query
    assert "in:name,description" in query
    assert "in:name,description,readme" not in query  # readme matching pulls in awesome-lists
    assert "created:>" in query
    assert "stars:>=" in query
    assert captured["params"]["sort"] != "updated"
