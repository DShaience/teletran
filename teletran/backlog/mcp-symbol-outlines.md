---
area: mcp
status: open
size: medium
raised: PRD §20 (deferred at design time)
---

# Symbol outlines in the repo profile, behind a `teletran[structure]` extra

## Problem

`poc-mas://repo-profile` describes a repo by its files, languages, manifests and
docs. It can't say what the code *contains* — the classes and functions a
candidate would have to touch — so the driving agent has to read files to find
out, spending context on discovery before it can judge relevance.

## Proposed

Per-file symbol outlines (top-level classes and functions, no bodies), behind an
optional install extra so the base install stays dependency-light.

## Open questions

- Which parser: `ast` for Python only (free, stdlib, one language), or
  tree-sitter (many languages, a real dependency and per-grammar builds)?
- Size. An outline of a large repo can dwarf the rest of the profile, and the
  profile is read into the agent's context on every session.
