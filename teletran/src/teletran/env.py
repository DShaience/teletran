"""Where credentials live, and in what order they win.

PRD §18: poc-mas.yaml holds only the *name* of an environment variable, never a value.
Two different kinds of configuration were being conflated, though. What to watch --
tags, exclusions, the brief -- is per repo and belongs in version control. How to reach
the APIs is per person and per machine, and shouldn't be near the repo at all: someone
watching three repos from one install was copying the same token three times and
rotating it in three places.

So credentials resolve in three layers, strongest first:

1. A real environment variable. CI and one-off overrides always win.
2. `<repo_root>/.env`, for when *this* repo genuinely needs a different token.
3. The user config, for the normal case of a personal key used everywhere.

Nothing here ever returns or logs a value -- only names, and where they came from.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ENV_FILENAME = ".env"
ENV_EXAMPLE_FILENAME = ".env.example"

ENV_EXAMPLE_TEMPLATE = """# Teletran secrets for THIS repo. Copy to .env and fill in what you have.
# .env is gitignored; this template is not. Never put real values in here.
#
# For a key you use everywhere, prefer `teletran configure`: it stores one copy per
# user, so rotating it is one edit rather than one per repo. This file is for the
# case where this repo genuinely needs a different value -- it takes precedence.
#
# poc-mas.yaml stores only the NAME of a variable (sources.<name>.token_env),
# never a value. Format: KEY=value, no quotes, no spaces around '='.

# GitHub: raises search from 10 to 30 requests/min. Reading issues from a PRIVATE
# repo needs a token with the full 'repo' scope; 'public_repo' is not enough.
GITHUB_TOKEN=

# OpenAlex: the only source that needs a credential, and the one worth getting.
# It matches on meaning rather than keywords, which is what a narrow research
# domain needs. Free and self-serve at https://openalex.org
OPENALEX_API_KEY=

# Not a secret, and optional. A contact address puts you in the "polite pool" of
# OpenAlex, Crossref and NCBI: higher limits, and a warning email before any block.
# It IS sent to those services in the clear.
TELETRAN_CONTACT_EMAIL=
"""


def ensure_env_ignored(repo_root: Path) -> bool:
    """Make sure .gitignore excludes .env. Returns True if the rule was added.

    A secrets file one `git add -A` away from a public repo is the failure this prevents
    (PRD §18); Teletran's own commits only ever stage explicit paths, but the human's
    don't.
    """
    gitignore = Path(repo_root) / ".gitignore"
    existing = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    if any(line.strip() in {ENV_FILENAME, f"/{ENV_FILENAME}"} for line in existing.splitlines()):
        return False

    addition = f"# Teletran: local secrets, never commit\n{ENV_FILENAME}\n"
    if existing and not existing.endswith("\n"):
        addition = "\n" + addition
    elif existing:
        addition = "\n" + addition
    with gitignore.open("a", encoding="utf-8") as handle:
        handle.write(addition)
    return True


def write_env_example(repo_root: Path) -> bool:
    """Write .env.example if absent. Returns True if it was created."""
    example = Path(repo_root) / ENV_EXAMPLE_FILENAME
    if example.exists():
        return False
    example.write_text(ENV_EXAMPLE_TEMPLATE, encoding="utf-8")
    return True


USER_CONFIG_FILENAME = "credentials.env"


def user_config_dir() -> Path:
    """Per-user config directory, following each platform's convention."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")
        return Path(base) / "teletran"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else Path.home() / ".config") / "teletran"


def user_config_path() -> Path:
    return user_config_dir() / USER_CONFIG_FILENAME


def load_credentials(repo_root: Path) -> dict[str, str]:
    """Load both layers and return {NAME: where it came from}, never a value.

    Strongest first, never overriding, so an earlier layer beats a later one and a real
    environment variable beats both. A name the real environment already set isn't
    reported, because nothing was loaded for it.
    """
    origins: dict[str, str] = {}
    for label, path in (("repo .env", Path(repo_root) / ENV_FILENAME), ("user config", user_config_path())):
        if not path.exists():
            continue
        for name, value in _read_file(path).items():
            current = os.environ.get(name, "")
            if not current.strip():
                os.environ[name] = value
                _LOADED[name] = value
            elif _LOADED.get(name) != current:
                continue  # set by the real environment, which wins
            origins.setdefault(name, label)
    return origins


_LOADED: dict[str, str] = {}
"""What this process put into os.environ, so a second load_credentials call can tell
its own earlier work from a real environment variable."""


def _read_file(path: Path) -> dict[str, str]:
    try:
        from dotenv import dotenv_values
    except ImportError as exc:  # pragma: no cover - depends on the installed env
        raise RuntimeError(
            f"{path} exists but python-dotenv isn't installed, so its variables can't be "
            "loaded. Reinstall Teletran (pip install -e <path>) to pick up the dependency, "
            "or export the variables yourself."
        ) from exc
    return {name: value for name, value in sorted(dotenv_values(path).items()) if value}


def write_user_credential(name: str, value: str) -> Path:
    """Store one credential in the user config, replacing any previous value.

    Written with owner-only permissions where the platform honours them. Windows
    ignores chmod for practical purposes, which is why the command that calls this
    prints the path: a user who cares can lock it down, and one who doesn't should at
    least know where it is.
    """
    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    lines = []
    if path.exists():
        lines = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if not line.strip().startswith(f"{name}=")
        ]
    lines.append(f"{name}={value}")
    path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:  # pragma: no cover - platform dependent
        pass
    return path
