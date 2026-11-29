"""The MCP adapter, kept until Phase 13h. Rules are tested through ops in rules/; this
checks only what the adapter itself adds: a refusal becomes an 'error:' reply instead
of an exception, and resources serialise the views."""

import asyncio
import json
from pathlib import Path

from helpers import GROUNDING, approve_minimal_brief, config, entry
from teletran.mcp_server.server import build_server


def _call(server, name: str, arguments: dict) -> str:
    return asyncio.run(server.call_tool(name, arguments)).content[0].text


def test_tools_reply_with_errors_and_resources_serialise_views(tmp_path: Path) -> None:
    config(tmp_path)
    approve_minimal_brief(tmp_path)
    entry(tmp_path, "c1")
    server = build_server(tmp_path)
    args = {"candidate_id": "c1", "relevance": 4, "impact": 4, "feasibility": 3, "time_to_signal": 3, **GROUNDING}

    refused = _call(server, "submit_score", {**args, "relevance": 9})
    accepted = _call(server, "submit_score", args)
    ranked = json.loads(list(asyncio.run(server.read_resource("poc-mas://ranked-table")))[0].content)

    assert refused.startswith("error: every score must be between 1 and 5")
    assert accepted.startswith("scored c1 against brief v1")
    assert [row["id"] for row in ranked] == ["c1"]
