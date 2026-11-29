"""Inputs Teletran refuses: ids that would escape the ledger, files from a newer
Teletran, config values off the scale, and an init that would clobber a config."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from teletran.cli import app
from teletran.config import DEFAULT_CONFIG_FILENAME, ProductConfig, load_config
from teletran.ledger import entry_path, load_entry
from teletran.models import CURRENT_SCHEMA_VERSION, SchemaVersionError
from teletran.util import InvalidEntryIdError, is_valid_entry_id


@pytest.mark.parametrize("bad_id", ["../escape", "..", "a/b", "a\\b", ".hidden", "", "with space", "-leading-dash"])
def test_ids_that_could_escape_a_path_are_refused(tmp_path: Path, bad_id: str) -> None:
    """Ids become file names, worktree paths and branch names, and arrive from sources
    and, since revision 2, from a model."""
    assert not is_valid_entry_id(bad_id)
    with pytest.raises(InvalidEntryIdError):
        entry_path(tmp_path, bad_id)


@pytest.mark.parametrize("good_id", ["gh--octocat--hello-world", "arxiv--2401.12345", "epmc--MED-42040257", "s2--35b4d2cc"])
def test_real_source_ids_are_accepted(good_id: str) -> None:
    assert is_valid_entry_id(good_id)


@pytest.mark.parametrize("kind", ["config", "entry"])
def test_a_file_from_a_newer_teletran_is_refused_not_misread(tmp_path: Path, kind: str) -> None:
    """An older install would otherwise drop the fields it doesn't know on rewrite."""
    newer = CURRENT_SCHEMA_VERSION + 1
    if kind == "config":
        path = tmp_path / DEFAULT_CONFIG_FILENAME
        path.write_text(yaml.safe_dump({"schema_version": newer, "product_name": "W"}), encoding="utf-8")
        load = lambda: load_config(path)  # noqa: E731
    else:
        path = tmp_path / "poc-results" / "ledger" / "c1.yaml"
        path.parent.mkdir(parents=True)
        now = datetime.now(timezone.utc).isoformat()
        path.write_text(yaml.safe_dump({"schema_version": newer, "id": "c1", "title": "t", "normalized_title": "t",
                                        "first_seen_at": now, "last_seen_at": now}), encoding="utf-8")
        load = lambda: load_entry(tmp_path, "c1")  # noqa: E731

    with pytest.raises(SchemaVersionError):
        load()


@pytest.mark.parametrize("bad", [0, 5.5, -1])
def test_the_relevance_threshold_must_be_on_the_score_scale(bad: float) -> None:
    with pytest.raises(ValidationError):
        ProductConfig(product_name="Widget", relevance_threshold=bad)


def test_init_never_overwrites_an_existing_config(tmp_path: Path) -> None:
    config_path = tmp_path / DEFAULT_CONFIG_FILENAME
    config_path.write_text("product_name: Existing\n", encoding="utf-8")

    CliRunner().invoke(app, ["init", "--path", str(tmp_path), "--product-name", "Widget"])

    assert config_path.read_text(encoding="utf-8") == "product_name: Existing\n"
