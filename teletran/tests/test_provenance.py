"""Provenance and checkable citations: the answer to the accountability finding.

The trial's highest-severity finding was that nothing in the ledger separated what
the Collector mechanically found from what the driving agent inferred, so a human at
the Gate could not tell careful analysis from plausible-sounding numbers.

Two halves: record how each candidate was found, and verify what a score cites.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from teletran import references
from teletran.collector.run import run_collection_cycle
from teletran.collector.sources.github import GitHubSource
from teletran.config import DEFAULT_CONFIG_FILENAME, ProductConfig, save_config
from teletran.ledger import list_entries, load_entry, save_entry
from teletran.mcp_server.server import build_server
from teletran.models import CURRENT_SCHEMA_VERSION, LedgerEntry, POCStatus
from teletran.references import _probe_url as real_probe_url

from brief_helpers import approve_minimal_brief


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def _call(server, name: str, arguments: dict) -> str:
    async def run() -> str:
        result = await server.call_tool(name, arguments)
        content = result.content if hasattr(result, "content") else result[0]
        return content[0].text if isinstance(content, list) else str(content)

    return asyncio.run(run())


def _read(server, uri: str):
    async def run() -> str:
        contents = list(await server.read_resource(uri))
        return contents[0].content

    return json.loads(asyncio.run(run()))


# --- the Collector records how it found things -------------------------------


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


def test_an_older_entry_says_unknown_rather_than_guessing(tmp_path: Path) -> None:
    """A version-2 entry's query is gone and can't be reconstructed."""
    save_config(ProductConfig(product_name="Widget"), tmp_path / DEFAULT_CONFIG_FILENAME)
    approve_minimal_brief(tmp_path)
    now = datetime.now(timezone.utc)
    save_entry(
        tmp_path,
        LedgerEntry(
            schema_version=2,
            id="gh--old--entry",
            title="An older candidate",
            normalized_title="an older candidate",
            first_seen_at=now,
            last_seen_at=now,
            status=POCStatus.PENDING,
        ),
    )
    entry = load_entry(tmp_path, "gh--old--entry")

    assert entry.provenance is None, "nothing should be invented for an old entry"
    assert entry.schema_version == 2, "an old entry keeps its version until rewritten"


def test_the_ranked_table_marks_unknown_provenance(tmp_path: Path) -> None:
    save_config(ProductConfig(product_name="Widget"), tmp_path / DEFAULT_CONFIG_FILENAME)
    approve_minimal_brief(tmp_path)
    now = datetime.now(timezone.utc)
    entry = LedgerEntry(
        schema_version=2,
        id="gh--old--entry",
        title="An older candidate",
        normalized_title="an older candidate",
        first_seen_at=now,
        last_seen_at=now,
        status=POCStatus.SCORED,
    )
    save_entry(tmp_path, entry)
    server = build_server(tmp_path)

    rows = _read(server, "poc-mas://ranked-table")

    assert rows[0]["provenance"]["status"] == "unknown"
    assert "can't be reconstructed" in rows[0]["provenance"]["note"]


# --- citations are checked ---------------------------------------------------


def _scoring_repo(tmp_path: Path):
    save_config(
        ProductConfig(product_name="Widget", domain_tags=["vision"]),
        tmp_path / DEFAULT_CONFIG_FILENAME,
    )
    approve_minimal_brief(tmp_path)
    now = datetime.now(timezone.utc)
    save_entry(
        tmp_path,
        LedgerEntry(
            id="gh--lab--tool",
            title="A tool",
            normalized_title="a tool",
            first_seen_at=now,
            last_seen_at=now,
            status=POCStatus.PENDING,
        ),
    )
    return build_server(tmp_path)


def _score(server, references_list: list[str], **extra) -> str:
    return _call(
        server,
        "submit_score",
        {
            "candidate_id": "gh--lab--tool",
            "relevance": 4,
            "impact": 4,
            "feasibility": 4,
            "time_to_signal": 4,
            "product_fit": "fits the stated goal",
            "impact_for_product": "would cut manual review",
            "references": references_list,
            **extra,
        },
    )


def test_a_citation_to_a_missing_repo_file_rejects_the_score(tmp_path: Path) -> None:
    server = _scoring_repo(tmp_path)

    message = _score(server, ["src/does_not_exist.py"])

    assert "error" in message
    assert "no such file" in message
    assert load_entry(tmp_path, "gh--lab--tool").score_history == []


def test_a_citation_to_a_real_repo_file_is_accepted(tmp_path: Path) -> None:
    (tmp_path / "pipeline.py").write_text("# real\n", encoding="utf-8")
    server = _scoring_repo(tmp_path)

    message = _score(server, ["pipeline.py"])

    assert "scored" in message
    entry = load_entry(tmp_path, "gh--lab--tool")
    assert entry.score_history[-1].reference_check["pipeline.py"] == references.OK


def test_a_404_url_rejects_the_score(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fabricated citation is exactly the failure the finding is about."""
    monkeypatch.setattr(references, "_probe_url", lambda url: "")
    server = _scoring_repo(tmp_path)

    message = _score(server, ["https://example.test/paper"])

    assert "error" in message
    assert "does not exist" in message
    assert load_entry(tmp_path, "gh--lab--tool").score_history == []


def test_an_unreachable_url_is_recorded_unverified_not_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing a score because someone is offline would teach agents to cite nothing."""
    monkeypatch.setattr(references, "_probe_url", lambda url: references.UNVERIFIED)
    server = _scoring_repo(tmp_path)

    message = _score(server, ["https://example.test/paper"])

    assert "scored" in message
    entry = load_entry(tmp_path, "gh--lab--tool")
    assert entry.score_history[-1].reference_check == {
        "https://example.test/paper": references.UNVERIFIED
    }


def test_a_path_outside_the_repo_is_rejected(tmp_path: Path) -> None:
    server = _scoring_repo(tmp_path)

    message = _score(server, ["../../etc/passwd"])

    assert "error" in message
    assert "outside this repo" in message


def test_scored_by_is_stored_as_self_reported(tmp_path: Path) -> None:
    (tmp_path / "pipeline.py").write_text("# real\n", encoding="utf-8")
    server = _scoring_repo(tmp_path)

    _score(server, ["pipeline.py"], scored_by="claude-opus-5, session 3")

    entry = load_entry(tmp_path, "gh--lab--tool")
    assert entry.score_history[-1].scored_by == "claude-opus-5, session 3"


def test_scored_by_is_optional(tmp_path: Path) -> None:
    (tmp_path / "pipeline.py").write_text("# real\n", encoding="utf-8")
    server = _scoring_repo(tmp_path)

    _score(server, ["pipeline.py"])

    assert load_entry(tmp_path, "gh--lab--tool").score_history[-1].scored_by is None


# --- the raw probe rules -----------------------------------------------------


@pytest.mark.parametrize(
    "status_code,expected",
    [(200, references.OK), (301, references.OK), (403, references.UNVERIFIED),
     (404, ""), (410, ""), (500, references.UNVERIFIED)],
)
def test_only_a_definite_absence_fails(
    monkeypatch: pytest.MonkeyPatch, status_code: int, expected: str
) -> None:
    class _Resp:
        def __init__(self) -> None:
            self.status_code = status_code

    monkeypatch.setattr(httpx, "head", lambda *a, **k: _Resp())
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp())

    # The autouse offline fixture replaces references._probe_url, so call the real one.
    assert real_probe_url("https://example.test/x") == expected


def test_a_network_failure_is_not_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args, **kwargs):
        raise httpx.ConnectError("no route to host")

    monkeypatch.setattr(httpx, "head", boom)

    assert real_probe_url("https://example.test/x") == references.UNVERIFIED
