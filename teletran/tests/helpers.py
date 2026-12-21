"""Setup shared across test files. Fixtures that every test needs live in conftest.py;
these are the builders individual tests call."""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path

import yaml

from teletran import ops
from teletran.brief import ProposedConfig, approve, save_draft
from teletran.config import DEFAULT_CONFIG_FILENAME
from teletran.ledger import entry_path
from teletran.models import LedgerEntry, POCStatus

GROUNDING = {
    "product_fit": "Targets the CPU-only constraint named in the brief.",
    "impact_for_product": "Halves inference time on the edge box.",
    "references": ["https://example.com/paper"],
}


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


def git_repo(root: Path, branch: str = "main") -> Path:
    git(root, "init", "-q", "-b", branch)
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "Test")
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    git(root, "add", "README.md")
    git(root, "commit", "-q", "-m", "initial")
    return root


def config(root: Path, text: str = "product_name: Widget\n") -> Path:
    (root / DEFAULT_CONFIG_FILENAME).write_text(text, encoding="utf-8")
    return root


def approve_minimal_brief(repo_root: Path, domain_tags: list[str] | None = None) -> None:
    save_draft(
        repo_root,
        what_it_does="A widget pipeline.",
        current_approach="Python, rules-based.",
        direction="Adding learned models.",
        limitations="Slow on large inputs.",
        constraints="Runs on CPU only.",
        interview_notes="",
        sources=["README.md"],
        proposed_config=ProposedConfig(domain_tags=domain_tags or ["widgets"]),
    )
    approve(repo_root)


def entry(root: Path | None = None, entry_id: str = "c1", status: POCStatus = POCStatus.PENDING, **fields) -> LedgerEntry:
    """A ledger entry, saved under root when one is given."""
    now = datetime.now(timezone.utc)
    made = LedgerEntry(
        id=entry_id,
        title=fields.pop("title", f"Candidate {entry_id}"),
        normalized_title=f"candidate {entry_id}",
        first_seen_at=now,
        last_seen_at=now,
        status=status,
        **fields,
    )
    if root is not None:
        # Written as given, not through save_entry, so a test can make an older-version file.
        path = entry_path(root, made.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(made.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    return made


def score(root: Path, entry_id: str = "c1", **overrides) -> ops.ScoreResult:
    args = {"relevance": 4, "impact": 4, "feasibility": 3, "time_to_signal": 3, **GROUNDING, **overrides}
    return ops.submit_score(root, entry_id, **args)
