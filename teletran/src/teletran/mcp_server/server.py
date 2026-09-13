"""Builds and runs the Teletran MCP server (PRD §5, §18: stdio only, no network exposure)."""

from __future__ import annotations

from pathlib import Path

from mcp.server import MCPServer

from ..config import DEFAULT_CONFIG_FILENAME
from . import resources, tools


def build_server(repo_root: Path) -> MCPServer:
    server = MCPServer(name="teletran")
    resources.register(server, repo_root)
    tools.register(server, repo_root)
    return server


def serve(repo_root: Path) -> None:
    config_path = repo_root / DEFAULT_CONFIG_FILENAME
    if not config_path.exists():
        raise SystemExit(f"No {DEFAULT_CONFIG_FILENAME} found at {repo_root} -- run 'teletran init' first.")

    server = build_server(repo_root)
    server.run()  # defaults to stdio -- local/loopback only, per PRD §18.
