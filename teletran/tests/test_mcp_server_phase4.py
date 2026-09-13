import asyncio
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from teletran.config import DEFAULT_CONFIG_FILENAME, ProductConfig, save_config
from teletran.ledger import load_entry, save_entry
from teletran.mcp_server.server import build_server
from teletran.models import LedgerEntry, POCStatus


def _init_repo(tmp_path: Path, **config_overrides) -> Path:
    config = ProductConfig(product_name="Widget", **config_overrides)
    save_config(config, tmp_path / DEFAULT_CONFIG_FILENAME)
    return tmp_path


def _init_git_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=path, check=True)
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=path, check=True)


def _entry(entry_id: str, title: str, status: POCStatus, **overrides) -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title=title,
        normalized_title=title.lower(),
        first_seen_at=now,
        last_seen_at=now,
        status=status,
        **overrides,
    )


async def _call_tool(server, name: str, arguments: dict) -> str:
    result = await server.call_tool(name, arguments)
    return result.content[0].text


def test_greenlight_creates_real_worktree_branch_in_git_repo(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    repo_root = _init_repo(tmp_path)
    save_entry(repo_root, _entry("c1", "My Great Idea", POCStatus.SCORED))
    server = build_server(repo_root)

    result = asyncio.run(_call_tool(server, "greenlight", {"candidate_id": "c1"}))

    assert "isolation=branch" in result
    entry = load_entry(repo_root, "c1")
    assert entry.isolation_mode == "branch"
    assert entry.branch == "poc/c1-my-great-idea"
    assert Path(entry.isolation_path).exists()

    current = subprocess.run(
        ["git", "branch", "--show-current"], cwd=repo_root, capture_output=True, text=True, check=True
    )
    assert current.stdout.strip() == "main"  # main working tree untouched


def test_start_build_checkpoint_requires_greenlit(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    save_entry(repo_root, _entry("c1", "Candidate", POCStatus.PENDING))
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(server, "start_build_checkpoint", {"candidate_id": "c1", "step": "step-1", "on_track": True})
    )

    assert "error" in result


def test_start_build_checkpoint_on_track_moves_to_in_progress(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    save_entry(repo_root, _entry("c1", "Candidate", POCStatus.GREENLIT, greenlit_at=datetime.now(timezone.utc)))
    server = build_server(repo_root)

    asyncio.run(
        _call_tool(
            server,
            "start_build_checkpoint",
            {"candidate_id": "c1", "step": "wrote a spike script", "on_track": True, "data_handling_note": "sampled 20 images"},
        )
    )

    entry = load_entry(repo_root, "c1")
    assert entry.status == POCStatus.IN_PROGRESS
    assert entry.over_budget is False


def test_start_build_checkpoint_deviation_flags_needs_attention(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    save_entry(repo_root, _entry("c1", "Candidate", POCStatus.GREENLIT, greenlit_at=datetime.now(timezone.utc)))
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(
            server,
            "start_build_checkpoint",
            {
                "candidate_id": "c1",
                "step": "reading dataset",
                "on_track": False,
                "deviation": "reading full image set directly instead of sampling",
            },
        )
    )

    assert "needs-attention" in result
    entry = load_entry(repo_root, "c1")
    assert entry.status == POCStatus.NEEDS_ATTENTION


def test_start_build_checkpoint_flags_over_budget(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path, builder_budget_minutes=1)
    stale_greenlit_at = datetime.now(timezone.utc) - timedelta(minutes=10)
    save_entry(repo_root, _entry("c1", "Candidate", POCStatus.GREENLIT, greenlit_at=stale_greenlit_at))
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(server, "start_build_checkpoint", {"candidate_id": "c1", "step": "still going", "on_track": True})
    )

    assert "over-budget" in result
    entry = load_entry(repo_root, "c1")
    assert entry.over_budget is True
    assert entry.status == POCStatus.NEEDS_ATTENTION


def test_report_outcome_writes_report_and_updates_ledger(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    save_entry(repo_root, _entry("c1", "Candidate", POCStatus.IN_PROGRESS))
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(
            server,
            "report_outcome",
            {
                "candidate_id": "c1",
                "status": "completed-pass",
                "evidence": "The spike worked on a 20-sample batch.",
                "summary": "Signs of oil found.",
                "recommendation": "promote to a real feature",
            },
        )
    )

    assert "completed-pass" in result
    entry = load_entry(repo_root, "c1")
    assert entry.status == POCStatus.COMPLETED_PASS
    assert entry.outcome_summary == "Signs of oil found."
    assert entry.recommendation == "promote to a real feature"

    report_path = repo_root / "poc-results" / "c1" / "report.md"
    assert report_path.exists()
    assert "Signs of oil found." in report_path.read_text(encoding="utf-8")


def test_report_outcome_rejects_invalid_status(tmp_path: Path) -> None:
    repo_root = _init_repo(tmp_path)
    save_entry(repo_root, _entry("c1", "Candidate", POCStatus.IN_PROGRESS))
    server = build_server(repo_root)

    result = asyncio.run(
        _call_tool(
            server,
            "report_outcome",
            {
                "candidate_id": "c1",
                "status": "greenlit",  # not a terminal outcome status
                "evidence": "n/a",
                "summary": "n/a",
                "recommendation": "n/a",
            },
        )
    )

    assert "error" in result


def test_report_outcome_commits_on_base_branch_in_git_repo(tmp_path: Path) -> None:
    _init_git_repo(tmp_path)
    repo_root = _init_repo(tmp_path)
    save_entry(repo_root, _entry("c1", "Candidate", POCStatus.IN_PROGRESS))
    server = build_server(repo_root)

    asyncio.run(
        _call_tool(
            server,
            "report_outcome",
            {
                "candidate_id": "c1",
                "status": "inconclusive",
                "evidence": "n/a",
                "summary": "n/a",
                "recommendation": "revisit later",
            },
        )
    )

    log = subprocess.run(
        ["git", "log", "--oneline", "-1"], cwd=repo_root, capture_output=True, text=True, check=True
    )
    assert "c1" in log.stdout
