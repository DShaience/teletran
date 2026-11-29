"""MCP read-only resources: thin adapters over views.py (PRD §16).

The views are shared with the agents' prompt builders and the CLI; this module only
serialises them for MCP clients during the Phase 13 migration. Deleted in Phase 13h.
"""

from __future__ import annotations

import json
from pathlib import Path

from mcp.server import MCPServer

from .. import views
from ..config import DEFAULT_CONFIG_FILENAME, load_config


def register(server: MCPServer, repo_root: Path) -> None:
    @server.resource("poc-mas://config")
    def get_config() -> str:
        return load_config(repo_root / DEFAULT_CONFIG_FILENAME).model_dump_json(indent=2)

    @server.resource("poc-mas://context-docs")
    def get_context_docs() -> str:
        return json.dumps(views.context_docs(repo_root), indent=2)

    @server.resource("poc-mas://rubric")
    def get_rubric() -> str:
        return json.dumps(views.rubric(repo_root), indent=2)

    @server.resource("poc-mas://sources")
    def get_sources() -> str:
        return json.dumps(views.sources(repo_root), indent=2)

    @server.resource("poc-mas://candidates/pending")
    def get_pending_candidates() -> str:
        return json.dumps(views.pending(repo_root), indent=2)

    @server.resource("poc-mas://ranked-table")
    def get_ranked_table() -> str:
        return json.dumps(views.ranked_table(repo_root), indent=2)

    @server.resource("poc-mas://watch-list")
    def get_watch_list() -> str:
        return json.dumps(views.watch_list(repo_root), indent=2)

    @server.resource("poc-mas://repo-profile")
    def get_repo_profile() -> str:
        return json.dumps(views.repo_profile(repo_root), indent=2)

    @server.resource("poc-mas://product-brief")
    def get_product_brief() -> str:
        return json.dumps(views.product_brief(repo_root), indent=2)

    @server.resource("poc-mas://ledger")
    def get_ledger() -> str:
        return json.dumps(views.ledger(repo_root), indent=2)

    @server.resource("poc-mas://poc/{entry_id}")
    def get_poc(entry_id: str) -> str:
        found = views.poc(repo_root, entry_id)
        if found is None:
            return json.dumps({"error": f"no ledger entry with id {entry_id!r}"})
        return json.dumps(found, indent=2)
