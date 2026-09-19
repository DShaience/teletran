"""Teletran CLI entrypoints: init / serve / collect (PRD §17)."""

from __future__ import annotations

from pathlib import Path

import typer

from .collector.run import run_collection_cycle
from .config import DEFAULT_CONFIG_FILENAME, ProductConfig, load_config, save_config
from .env import ensure_env_ignored, load_repo_env, write_env_example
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
    load_repo_env(repo_root)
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

    supplied = load_repo_env(repo_root)
    if supplied:
        # Names only. A value must never reach a terminal, a log, or an agent's context.
        typer.echo(f"Loaded {len(supplied)} variable(s) from .env: {', '.join(supplied)}")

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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
