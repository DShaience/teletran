"""Loading <repo_root>/.env, so token_env indirection works without exporting by hand.

PRD §18: poc-mas.yaml holds only the *name* of an environment variable, never a value.
That leaves the values to the shell, which means remembering to export them in every
session. A .env file next to poc-mas.yaml is the conventional answer; this module loads
it and nothing else reads secrets.
"""

from __future__ import annotations

from pathlib import Path

ENV_FILENAME = ".env"
ENV_EXAMPLE_FILENAME = ".env.example"

ENV_EXAMPLE_TEMPLATE = """# Teletran secrets for this repo. Copy to .env and fill in what you have.
# .env is gitignored; this template is not. Never put real values in here.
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


def load_repo_env(repo_root: Path) -> list[str]:
    """Load repo_root/.env into the environment and return the NAMES it supplied.

    Never returns or logs a value. A variable already set in the real environment wins,
    so CI and one-off overrides beat the file.
    """
    env_path = Path(repo_root) / ENV_FILENAME
    if not env_path.exists():
        return []

    try:
        from dotenv import dotenv_values, load_dotenv
    except ImportError as exc:  # pragma: no cover - depends on the installed env
        raise RuntimeError(
            f"{env_path} exists but python-dotenv isn't installed, so its variables "
            "can't be loaded. Reinstall Teletran (pip install -e <path>) to pick up "
            "the dependency, or export the variables yourself."
        ) from exc

    supplied = [name for name, value in dotenv_values(env_path).items() if value]
    load_dotenv(env_path, override=False)
    return sorted(supplied)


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
