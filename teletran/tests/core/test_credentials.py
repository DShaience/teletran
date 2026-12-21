"""Credentials (PRD §21): which layer wins, values never shown, secrets kept out of git."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from teletran import env
from teletran.cli import app
from teletran.collector.registry import CREDENTIALS

NAME = "TELETRAN_TEST_CREDENTIAL"


@pytest.fixture(autouse=True)
def isolated_user_config(tmp_path_factory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No test may touch the real user's credential file. Loading also writes to
    os.environ, which outlives a test, so every known name is cleared first."""
    home = tmp_path_factory.mktemp("user-config")
    monkeypatch.setenv("APPDATA", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    for name in [NAME, "KEEP_ME", *(credential.env for credential in CREDENTIALS)]:
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.mark.parametrize(
    ("layers", "wins", "origin"),
    [
        ({"user"}, "from-user", "user config"),
        ({"user", "repo"}, "from-repo", "repo .env"),
        ({"user", "repo", "shell"}, "from-shell", None),
    ],
)
def test_the_strongest_layer_wins(tmp_path: Path, monkeypatch, layers, wins, origin) -> None:
    """Shell (CI, one-off overrides) beats the repo's .env, which beats the user config."""
    if "user" in layers:
        env.write_user_credential(NAME, "from-user")
    if "repo" in layers:
        (tmp_path / ".env").write_text(f"{NAME}=from-repo\n", encoding="utf-8")
    if "shell" in layers:
        monkeypatch.setenv(NAME, "from-shell")

    origins = env.load_credentials(tmp_path)

    assert os.environ[NAME] == wins
    assert origins.get(NAME) == origin


def test_a_value_is_never_reported_or_printed(tmp_path: Path) -> None:
    env.write_user_credential("OPENALEX_API_KEY", "super-secret-key")

    origins = env.load_credentials(tmp_path)
    shown = CliRunner().invoke(app, ["configure", "--path", str(tmp_path), "--show"]).stdout

    assert "super-secret-key" not in str(origins)
    assert "super-secret-key" not in shown and "set (user config)" in shown


def test_writing_a_credential_replaces_it_and_keeps_the_others(tmp_path: Path) -> None:
    env.write_user_credential("KEEP_ME", "kept")
    env.write_user_credential(NAME, "first")
    env.write_user_credential(NAME, "second")

    contents = env.user_config_path().read_text(encoding="utf-8")
    assert "KEEP_ME=kept" in contents
    assert contents.count(NAME) == 1 and f"{NAME}=second" in contents


def test_env_is_gitignored_once_and_an_existing_rule_is_respected(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    assert env.ensure_env_ignored(tmp_path) is True
    assert env.ensure_env_ignored(tmp_path) is False
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8").count(".env") == 1

    other = tmp_path / "other"
    other.mkdir()
    (other / ".gitignore").write_text("# Environments\n.env\n", encoding="utf-8")
    assert env.ensure_env_ignored(other) is False


def test_env_example_never_overwrites_a_users_file(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text("MINE=1\n", encoding="utf-8")

    assert env.write_env_example(tmp_path) is False
    assert (tmp_path / ".env.example").read_text(encoding="utf-8") == "MINE=1\n"


def test_no_credential_is_ever_required() -> None:
    blocking = [c for c in CREDENTIALS if c.blocks]
    assert [c.env for c in blocking] == ["OPENALEX_API_KEY"], (
        "a second source that can't run without a credential needs a deliberate decision"
    )
