import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from teletran.config import DEFAULT_CONFIG_FILENAME, load_config
from teletran.ledger import entry_path, load_entry, save_entry
from teletran.models import CURRENT_SCHEMA_VERSION, LedgerEntry, POCStatus, SchemaVersionError
from teletran.models import RunState
from teletran.state import load_run_state, run_state_path, save_run_state


def test_load_config_rejects_newer_schema_version(tmp_path: Path) -> None:
    path = tmp_path / DEFAULT_CONFIG_FILENAME
    path.write_text(
        yaml.safe_dump({"schema_version": CURRENT_SCHEMA_VERSION + 1, "product_name": "Widget"}),
        encoding="utf-8",
    )

    with pytest.raises(SchemaVersionError):
        load_config(path)


def test_load_config_accepts_current_schema_version(tmp_path: Path) -> None:
    path = tmp_path / DEFAULT_CONFIG_FILENAME
    path.write_text(
        yaml.safe_dump({"schema_version": CURRENT_SCHEMA_VERSION, "product_name": "Widget"}),
        encoding="utf-8",
    )

    config = load_config(path)

    assert config.product_name == "Widget"


def test_load_entry_rejects_newer_schema_version(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    entry = LedgerEntry(
        id="c1", title="x", normalized_title="x", first_seen_at=now, last_seen_at=now, status=POCStatus.PENDING
    )
    save_entry(tmp_path, entry)

    path = entry_path(tmp_path, "c1")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["schema_version"] = CURRENT_SCHEMA_VERSION + 1
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    with pytest.raises(SchemaVersionError):
        load_entry(tmp_path, "c1")


def test_load_run_state_rejects_newer_schema_version(tmp_path: Path) -> None:
    state = RunState(poc_id="c1")
    save_run_state(tmp_path, state)

    path = run_state_path(tmp_path, "c1")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["schema_version"] = CURRENT_SCHEMA_VERSION + 1
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(SchemaVersionError):
        load_run_state(tmp_path, "c1")
