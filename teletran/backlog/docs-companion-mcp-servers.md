---
area: docs
status: open
size: tiny
raised: PRD §20 (deferred at design time)
---

# Document which companion MCP servers pair well with Teletran

## Problem

Teletran supplies structure and memory; the driving agent supplies reasoning and
reach. Which *other* MCP servers are worth having connected alongside it — a
GitHub server, a paper-search server, a web-search server — is currently
tribal knowledge.

## Proposed

A short README section naming a few, with what each adds and what it costs (keys,
money, data leaving the machine). Recommendations only; Teletran must not depend
on any of them.

## Related

`collector-sourcing-expansion.md` — a `propose_candidates` tool makes companion
servers genuinely useful rather than merely adjacent, so this is best written
once that exists.
