"""Credentials per user, not per repo, and which layer wins.

What to watch is per repo and belongs in version control. How to reach the APIs is
per person and per machine: someone watching three repos from one install was
copying the same token three times and rotating it in three places.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from teletran import env
from teletran.cli import app
from teletran.collector.registry import CREDENTIALS

runner = CliRunner()

NAME = "TELETRAN_TEST_CREDENTIAL"


@pytest.fixture(autouse=True)
def isolated_user_config(tmp_path_factory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No test may read or write the real user's credential file.

    Loading also puts values into os.environ, which outlives the test that loaded them,
    so every known name is cleared first -- otherwise one test's key silently satisfies
    the next test's prompt.
    """
    home = tmp_path_factory.mktemp("user-config")
    monkeypatch.setenv("APPDATA", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    for name in [NAME, "KEEP_ME", *(credential.env for credential in CREDENTIALS)]:
        monkeypatch.delenv(name, raising=False)
    return home


def test_user_config_lives_in_the_platform_location(isolated_user_config: Path) -> None:
    assert env.user_config_path().parent.parent == isolated_user_config
    assert env.user_config_path().name == "credentials.env"


def test_a_user_credential_is_found_from_any_repo(tmp_path: Path) -> None:
    """The whole point: set it once, and every repo you watch sees it."""
    env.write_user_credential(NAME, "from-user-config")

    origins = env.load_credentials(tmp_path)

    assert origins[NAME] == "user config"
    assert os.environ[NAME] == "from-user-config"


def test_a_repo_env_beats_the_user_config(tmp_path: Path) -> None:
    """For when this one repo genuinely needs a different token."""
    env.write_user_credential(NAME, "from-user-config")
    (tmp_path / ".env").write_text(f"{NAME}=from-repo\n", encoding="utf-8")

    origins = env.load_credentials(tmp_path)

    assert origins[NAME] == "repo .env"
    assert os.environ[NAME] == "from-repo"


def test_the_real_environment_beats_both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CI and one-off overrides must always win."""
    env.write_user_credential(NAME, "from-user-config")
    (tmp_path / ".env").write_text(f"{NAME}=from-repo\n", encoding="utf-8")
    monkeypatch.setenv(NAME, "from-shell")

    env.load_credentials(tmp_path)

    assert os.environ[NAME] == "from-shell"


def test_load_credentials_reports_names_never_values(tmp_path: Path) -> None:
    env.write_user_credential(NAME, "a-very-secret-value")

    origins = env.load_credentials(tmp_path)

    assert "a-very-secret-value" not in str(origins)


def test_writing_a_credential_twice_replaces_it(tmp_path: Path) -> None:
    env.write_user_credential(NAME, "first")
    path = env.write_user_credential(NAME, "second")

    contents = path.read_text(encoding="utf-8")
    assert contents.count(NAME) == 1
    assert "second" in contents
    assert "first" not in contents


def test_writing_one_credential_keeps_the_others(tmp_path: Path) -> None:
    env.write_user_credential("KEEP_ME", "kept")
    env.write_user_credential(NAME, "new")

    contents = env.user_config_path().read_text(encoding="utf-8")
    assert "KEEP_ME=kept" in contents
    assert f"{NAME}=new" in contents


def test_missing_layers_are_not_an_error(tmp_path: Path) -> None:
    assert env.load_credentials(tmp_path) == {}


# --- the command -------------------------------------------------------------


def test_configure_show_lists_state_without_prompting(tmp_path: Path) -> None:
    result = runner.invoke(app, ["configure", "--path", str(tmp_path), "--show"])

    assert result.exit_code == 0
    for credential in CREDENTIALS:
        assert credential.env in result.stdout
    assert "not set" in result.stdout
    assert str(env.user_config_path()) in result.stdout


def test_configure_says_what_an_unset_credential_would_buy(tmp_path: Path) -> None:
    """Discoverability at the moment it's relevant, rather than buried in a README."""
    result = runner.invoke(app, ["configure", "--path", str(tmp_path), "--show"])

    assert "openalex.org" in result.stdout
    assert "the openalex source cannot run" in result.stdout


def test_configure_never_prints_a_value(tmp_path: Path) -> None:
    env.write_user_credential("OPENALEX_API_KEY", "super-secret-key")

    result = runner.invoke(app, ["configure", "--path", str(tmp_path), "--show"])

    assert "super-secret-key" not in result.stdout
    assert "set (user config)" in result.stdout


def test_configure_stores_what_you_type(tmp_path: Path) -> None:
    # One line per credential prompted, in registry order; blank skips.
    answers = "typed-openalex\n\n\n"

    result = runner.invoke(app, ["configure", "--path", str(tmp_path)], input=answers)

    assert result.exit_code == 0
    assert "OPENALEX_API_KEY" in result.stdout
    contents = env.user_config_path().read_text(encoding="utf-8")
    assert "OPENALEX_API_KEY=typed-openalex" in contents
    assert "GITHUB_TOKEN" not in contents  # skipped, not stored empty


def test_configure_skipping_everything_changes_nothing(tmp_path: Path) -> None:
    result = runner.invoke(app, ["configure", "--path", str(tmp_path)], input="\n\n\n")

    assert "Nothing changed" in result.stdout
    assert not env.user_config_path().exists()


def test_no_credential_is_ever_required() -> None:
    """The property that keeps Teletran installable and usable in one sitting."""
    assert all(hasattr(credential, "blocks") for credential in CREDENTIALS)
    blocking = [c for c in CREDENTIALS if c.blocks]
    assert len(blocking) == 1 and blocking[0].env == "OPENALEX_API_KEY", (
        "a second source that cannot run without a credential would need a deliberate "
        "decision, not a quiet addition"
    )
