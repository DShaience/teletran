---
area: docs
status: open
size: small
raised: 2026-09-13, live trial round 1 (the longest friction chain of the trial)
---

# README: lead with `.mcp.json`, and document the reconnect cycle

## Problem

Three separate documentation gaps cost the trial more time than any code defect:

- **`claude mcp add` doesn't work from the VS Code extension.** It writes to
  `~/.claude.json`, which that client appears not to read; only a project-level
  `.mcp.json` was picked up. The README leads with `claude mcp add` and presents
  `.mcp.json` as the alternative, so the documented primary path silently fails
  with no error at any point.
- **An agent's permission mode may block its own setup.** Claude Code's auto mode
  blocked `pip install -e` and `teletran init`, and blocked the agent from
  granting itself permission to run them. A human has to do it.
- **A stdio MCP server subprocess doesn't pick up a new local build** until the
  client restarts the connection.

## Proposed

- Lead the Quickstart with `.mcp.json` as the reliable, editor-agnostic method;
  caveat `claude mcp add` as CLI-only.
- A short callout: if your agent's permission mode blocks `pip install` or
  `teletran init`, run them yourself or add an allow-rule — the agent can't
  unblock itself, by design.
- Document the "picked up a new local build" cycle: reinstall, then restart the
  MCP connection.
