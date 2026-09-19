"""Loading .env so token_env indirection works without exporting by hand (PRD §18)."""

from __future__ import annotations

import os

import pytest
from pathlib import Path

from typer.testing import CliRunner

from teletran.cli import app
from teletran.env import ensure_env_ignored, load_credentials, write_env_example

runner = CliRunner()


# --- .env loading ------------------------------------------------------------


def test_loading_returns_names_and_sets_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("TELETRAN_TEST_KEY=abc123\nEMPTY_ONE=\n", encoding="utf-8")
    monkeypatch.delenv("TELETRAN_TEST_KEY", raising=False)

    supplied = load_credentials(tmp_path)

    assert supplied == {"TELETRAN_TEST_KEY": "repo .env"}  # the blank one isn't reported
    assert os.environ["TELETRAN_TEST_KEY"] == "abc123"


def test_the_real_environment_wins_over_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So a one-off export or a CI secret beats a stale checked-out file."""
    (tmp_path / ".env").write_text("TELETRAN_TEST_KEY=from-file\n", encoding="utf-8")
    monkeypatch.setenv("TELETRAN_TEST_KEY", "from-shell")

    load_credentials(tmp_path)

    assert os.environ["TELETRAN_TEST_KEY"] == "from-shell"


def test_missing_env_file_is_a_no_op(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "no-user-config"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "no-user-config"))

    assert load_credentials(tmp_path) == {}


# --- keeping .env out of git -------------------------------------------------


def test_ensure_env_ignored_adds_the_rule_once(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")

    assert ensure_env_ignored(tmp_path) is True
    assert ensure_env_ignored(tmp_path) is False

    contents = (tmp_path / ".gitignore").read_text(encoding="utf-8")
    assert contents.count(".env") == 1
    assert contents.startswith("__pycache__/")


def test_ensure_env_ignored_creates_gitignore_when_absent(tmp_path: Path) -> None:
    assert ensure_env_ignored(tmp_path) is True
    assert ".env" in (tmp_path / ".gitignore").read_text(encoding="utf-8")


def test_ensure_env_ignored_respects_an_existing_rule(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("# Environments\n.env\n.venv\n", encoding="utf-8")

    assert ensure_env_ignored(tmp_path) is False


def test_write_env_example_never_clobbers(tmp_path: Path) -> None:
    assert write_env_example(tmp_path) is True
    (tmp_path / ".env.example").write_text("MINE=1\n", encoding="utf-8")

    assert write_env_example(tmp_path) is False
    assert (tmp_path / ".env.example").read_text(encoding="utf-8") == "MINE=1\n"


def test_init_protects_and_documents_env(tmp_path: Path) -> None:
    result = runner.invoke(app, ["init", "--path", str(tmp_path), "--product-name", "Widget"])

    assert result.exit_code == 0
    assert ".env" in (tmp_path / ".gitignore").read_text(encoding="utf-8")
    assert (tmp_path / ".env.example").exists()
    assert "OPENALEX_API_KEY" in (tmp_path / ".env.example").read_text(encoding="utf-8")
