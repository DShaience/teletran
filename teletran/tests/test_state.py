from pathlib import Path

from teletran.models import RunState, SelfCheck
from teletran.state import load_run_state, record_checkpoint, save_run_state


def test_load_run_state_returns_none_when_missing(tmp_path: Path) -> None:
    assert load_run_state(tmp_path, "POC-1") is None


def test_record_checkpoint_creates_and_appends(tmp_path: Path) -> None:
    record_checkpoint(
        tmp_path, "POC-1", "step-1", SelfCheck(on_track=True, resource_trend="fine")
    )
    state = record_checkpoint(
        tmp_path, "POC-1", "step-2", SelfCheck(on_track=False, deviation="reading raw images")
    )

    assert state.poc_id == "POC-1"
    assert [c.step for c in state.checkpoints] == ["step-1", "step-2"]
    assert state.checkpoints[-1].self_check.deviation == "reading raw images"


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    state = RunState(poc_id="POC-2")
    save_run_state(tmp_path, state)

    loaded = load_run_state(tmp_path, "POC-2")

    assert loaded is not None
    assert loaded.poc_id == "POC-2"
