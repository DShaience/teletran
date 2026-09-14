import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from teletran.config import DEFAULT_CONFIG_FILENAME, ProductConfig, save_config
from teletran.ledger import load_entry, save_entry
from teletran.mcp_server.server import build_server
from teletran.models import LedgerEntry, POCStatus

from brief_helpers import approve_minimal_brief


def _init_repo(tmp_path: Path, **config_overrides) -> Path:
    config = ProductConfig(product_name="Widget", **config_overrides)
    save_config(config, tmp_path / DEFAULT_CONFIG_FILENAME)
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


async def _read_resource(server, uri: str) -> str:
    contents = list(await server.read_resource(uri))
    return contents[0].content


async def _call_tool(server, name: str, arguments: dict) -> str:
    result = await server.call_tool(name, arguments)
    return result.content[0].text


def test_get_config_resource(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path, domain_tags=["computer vision"])
    server = build_server(repo_root)

    payload = json.loads(asyncio.run(_read_resource(server, "poc-mas://config")))

    assert payload["product_name"] == "Widget"
    assert payload["domain_tags"] == ["computer vision"]


def test_get_rubric_resource_reflects_config_weights(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path, rubric_weights={"relevance": 2.0, "impact": 1.0, "feasibility": 1.0, "time_to_signal": 1.0})
    server = build_server(repo_root)

    payload = json.loads(asyncio.run(_read_resource(server, "poc-mas://rubric")))

    assert payload["weights"]["relevance"] == 2.0
    assert "dimensions" in payload


def test_get_context_docs_reads_files_and_reports_missing(tmp_path: Path) -> None:
    doc_path = tmp_path / "strategy.prd"
    doc_path.write_text("Our strategy is...", encoding="utf-8")
    repo_root = _init_repo(tmp_path, context_docs=["strategy.prd", "missing.prd"])
    server = build_server(repo_root)

    payload = json.loads(asyncio.run(_read_resource(server, "poc-mas://context-docs")))

    assert payload["strategy.prd"] == "Our strategy is..."
    assert "could not read" in payload["missing.prd"]


def test_get_pending_candidates_excludes_non_pending(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    save_entry(repo_root, _entry("c1", "Pending one", POCStatus.PENDING))
    save_entry(repo_root, _entry("c2", "Already rejected", POCStatus.REJECTED))
    server = build_server(repo_root)

    payload = json.loads(asyncio.run(_read_resource(server, "poc-mas://candidates/pending")))

    assert [e["id"] for e in payload] == ["c1"]


def test_get_poc_resource_returns_error_for_missing_id(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    server = build_server(repo_root)

    payload = json.loads(asyncio.run(_read_resource(server, "poc-mas://poc/missing")))

    assert "error" in payload


def test_submit_score_updates_status_and_computes_weighted_total(tmp_path: Path) -> None:
    repo_root = _init_repo(
        tmp_path,
        rubric_weights={"relevance": 1.0, "impact": 2.0, "feasibility": 1.0, "time_to_signal": 1.0},
    )
    approve_minimal_brief(repo_root)
    save_entry(repo_root, _entry("c1", "Candidate one"))
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(
            server,
            "submit_score",
            {
                "candidate_id": "c1",
                "relevance": 3.0,
                "impact": 4.0,
                "feasibility": 2.0,
                "time_to_signal": 1.0,
                "product_fit": "Fits the pipeline.",
                "impact_for_product": "Speeds it up.",
                "references": ["https://example.com"],
            },
        )
    )

    assert "weighted_total=14.00" in result  # 3 + 4*2 + 2 + 1
    entry = load_entry(repo_root, "c1")
    assert entry.status == POCStatus.SCORED
    assert entry.score_history[-1].score.product_fit == "Fits the pipeline."
    assert entry.score_history[-1].brief_version == 1


def test_submit_score_unknown_id_returns_error_without_raising(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(
            server,
            "submit_score",
            {
                "candidate_id": "missing",
                "relevance": 1.0,
                "impact": 1.0,
                "feasibility": 1.0,
                "time_to_signal": 1.0,
                "product_fit": "n/a",
                "impact_for_product": "n/a",
                "references": ["n/a"],
            },
        )
    )

    assert "error" in result


def test_greenlight_and_reject_update_status(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    save_entry(repo_root, _entry("c1", "Candidate one", POCStatus.SCORED))
    save_entry(repo_root, _entry("c2", "Candidate two", POCStatus.SCORED))
    server = build_server(repo_root)

    asyncio.run(_call_tool(server, "greenlight", {"candidate_id": "c1", "notes": "worth a shot"}))
    asyncio.run(_call_tool(server, "reject", {"candidate_id": "c2", "reason": "too complex right now"}))

    greenlit = load_entry(repo_root, "c1")
    rejected = load_entry(repo_root, "c2")
    assert greenlit.status == POCStatus.GREENLIT
    assert greenlit.decision_reason == "worth a shot"
    assert greenlit.isolation_mode == "workspace"  # tmp_path isn't a git repo
    assert greenlit.greenlit_at is not None
    assert rejected.status == POCStatus.REJECTED
    assert rejected.decision_reason == "too complex right now"


def test_run_collector_tool_invokes_collection_cycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_root = _init_repo(tmp_path)
    server = build_server(repo_root)

    class _StubResult:
        fetched = 5
        new = 3
        duplicates = 2
        skipped = 0
        excluded = 0
        errors: list[str] = []

    def fake_run_collection_cycle(root, config, sources=None):
        assert root == repo_root
        return _StubResult()

    monkeypatch.setattr("teletran.mcp_server.tools.run_collection_cycle", fake_run_collection_cycle)

    result = asyncio.run(_call_tool(server, "run_collector", {}))

    assert "fetched=5" in result
    assert "new=3" in result
