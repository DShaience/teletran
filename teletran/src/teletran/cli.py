"""Teletran CLI entrypoints: init / serve / collect (PRD §17)."""

from __future__ import annotations

import os
from pathlib import Path

import typer

from .collector.run import run_collection_cycle
from .config import DEFAULT_CONFIG_FILENAME, ProductConfig, load_config, save_config
from .collector.registry import CREDENTIALS
from .env import (
    ensure_env_ignored,
    load_credentials,
    user_config_path,
    write_env_example,
    write_user_credential,
)
from .ledger import ledger_dir

app = typer.Typer(help="Teletran -- a POC-capable multi-agent system.")


@app.command()
def init(
    path: Path = typer.Option(Path("."), "--path", help="Repo root to scaffold Teletran into."),
    product_name: str = typer.Option(..., "--product-name", help="Name of the product Teletran will watch."),
) -> None:
    """Scaffold poc-mas.yaml, poc-results/, and the ledger directory."""
    repo_root = path.resolve()
    repo_root.mkdir(parents=True, exist_ok=True)
    config_path = repo_root / DEFAULT_CONFIG_FILENAME

    if config_path.exists():
        typer.echo(f"{config_path} already exists -- leaving it untouched.")
    else:
        config = ProductConfig(product_name=product_name)
        save_config(config, config_path)
        typer.echo(f"Created {config_path}")

    ledger_directory = ledger_dir(repo_root)
    ledger_directory.mkdir(parents=True, exist_ok=True)
    keep_file = ledger_directory / ".gitkeep"
    if not keep_file.exists():
        keep_file.touch()

    if ensure_env_ignored(repo_root):
        typer.echo("Added .env to .gitignore")
    if write_env_example(repo_root):
        typer.echo("Created .env.example -- copy it to .env and fill in any API keys")

    collector_log = repo_root / "poc-results" / "collector.log"
    collector_log.parent.mkdir(parents=True, exist_ok=True)
    if not collector_log.exists():
        collector_log.touch()

    typer.echo(f"Teletran scaffolded at {repo_root}")


@app.command()
def serve(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Run the Teletran MCP server over stdio for a driving agent to connect to."""
    from .mcp_server.server import serve as run_server

    repo_root = path.resolve()
    # Silently: stdout is the MCP transport, so anything printed here corrupts the
    # protocol stream.
    load_credentials(repo_root)
    run_server(repo_root)


@app.command()
def collect(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Run one Collector cycle: fetch candidates from configured sources and update the ledger."""
    repo_root = path.resolve()
    config_path = repo_root / DEFAULT_CONFIG_FILENAME
    if not config_path.exists():
        typer.echo(f"No {DEFAULT_CONFIG_FILENAME} found at {repo_root} -- run 'teletran init' first.")
        raise typer.Exit(code=1)

    origins = load_credentials(repo_root)
    if origins:
        # Names and sources only. A value must never reach a terminal, a log, or an
        # agent's context.
        loaded = ", ".join(f"{name} ({where})" for name, where in sorted(origins.items()))
        typer.echo(f"Loaded {len(origins)} credential(s): {loaded}")

    config = load_config(config_path)
    result = run_collection_cycle(repo_root, config)
    typer.echo(
        f"Collected: fetched={result.fetched} new={result.new} "
        f"duplicates={result.duplicates} skipped={result.skipped} "
        f"excluded={result.excluded} thin={result.thin} "
        f"errors={len(result.errors)} warnings={len(result.warnings)}"
    )
    if result.no_summary:
        typer.echo(
            f"  i {result.no_summary} candidate(s) arrived with no description. Set "
            "sources.<name>.min_summary_chars to drop them."
        )
    for error in result.errors:
        typer.echo(f"  ! {error}")
    for warning in result.warnings:
        typer.echo(f"  ~ {warning}")

    if result.source_status:
        typer.echo("")
        typer.echo("Sources:")
        for status in result.source_status:
            typer.echo(status.line())


@app.command()
def configure(
    path: Path = typer.Option(Path("."), "--path", help="Repo root, for reading the current state."),
    show: bool = typer.Option(False, "--show", help="List what's configured and stop."),
) -> None:
    """Store credentials once per user, instead of once per repo.

    Prompts for each credential that isn't set yet, hiding what you type so a key never
    lands in shell history or a terminal buffer. Nothing here is required: every source
    runs without a credential, or reports itself unconfigured.
    """
    repo_root = path.resolve()
    origins = load_credentials(repo_root)

    typer.echo("Credentials")
    typer.echo("")
    for credential in CREDENTIALS:
        where = origins.get(credential.env)
        if os.environ.get(credential.env, "").strip():
            state = f"set ({where or 'environment'})"
        else:
            state = "not set"
        typer.echo(f"  {credential.env}: {state}")
        if where is None:
            typer.echo(f"      {credential.buys}")
        if credential.blocks and not os.environ.get(credential.env, "").strip():
            typer.echo(f"      without it, the {credential.blocks} source cannot run")
    typer.echo("")

    if show:
        typer.echo(f"Stored in {user_config_path()}")
        raise typer.Exit()

    written = []
    for credential in CREDENTIALS:
        if os.environ.get(credential.env, "").strip():
            continue
        prompt = f"{credential.env} (press Enter to skip)"
        value = typer.prompt(prompt, default="", hide_input=credential.secret, show_default=False)
        if value.strip():
            write_user_credential(credential.env, value.strip())
            written.append(credential.env)

    if not written:
        typer.echo("Nothing changed.")
        return
    # The path, not the values: someone who wants to lock the file down needs to know
    # where it is, and Windows largely ignores the permissions we set on it.
    typer.echo(f"Wrote {', '.join(written)} to {user_config_path()}")
    typer.echo("A real environment variable, or a repo .env, still overrides it.")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
