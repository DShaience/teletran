"""Builder checkpoint + resume state (PRD §14, §15)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .models import Checkpoint, RunState, SelfCheck


def run_state_path(repo_root: Path, poc_id: str) -> Path:
    return repo_root / "poc-results" / poc_id / "run-state.json"


def load_run_state(repo_root: Path, poc_id: str) -> RunState | None:
    path = run_state_path(repo_root, poc_id)
    if not path.exists():
        return None
    return RunState.model_validate_json(path.read_text(encoding="utf-8"))


def save_run_state(repo_root: Path, state: RunState) -> None:
    path = run_state_path(repo_root, state.poc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(state.model_dump_json(indent=2), encoding="utf-8")


def record_checkpoint(repo_root: Path, poc_id: str, step: str, self_check: SelfCheck) -> RunState:
    """Always writes to disk immediately, regardless of git commit cadence (PRD §15's
    durability note: resume depends on the file existing, not on it being committed)."""
    state = load_run_state(repo_root, poc_id) or RunState(poc_id=poc_id)
    state.checkpoints.append(Checkpoint(step=step, at=datetime.now(timezone.utc), self_check=self_check))
    save_run_state(repo_root, state)
    return state
