---
area: agents
status: open — priority raised by revision 2
size: medium
raised: PRD §20 (deferred at design time); re-prioritised 2026-11-29
---

# Symbol outlines in the repo profile

## Problem

The repo profile describes a repo by its files, languages, manifests and docs. It
can't say what the code *contains* (the classes and functions a candidate would
have to touch), so an agent has to read files to find out, spending context on
discovery before it can judge relevance or plan a change.

Revision 1 left that discovery to a frontier agent with a large context and its
own file tools. Revision 2's agents run on a local model with a 64k window shared
between the prompt, the thinking and the answer, so the cost of discovery is now
paid in Teletran's own budget. The Planner and the Builder feel it most.

## Proposed

Per-file symbol outlines (top-level classes and functions with signatures, no
bodies), exposed as a view the Planner's context and the Builder's tools can use.

## Open questions

- Which parser: `ast` for Python only (stdlib, one language), or tree-sitter (many
  languages, a real dependency). The 2026-09 vetting in PRD revision 1 ruled out
  `tree-sitter-language-pack` because it downloads native libraries at runtime;
  per-language grammar wheels remain acceptable.
- Size. An outline of a large repo can dwarf the rest of the profile. Probably
  per-directory on request rather than whole-repo.
- An extra (`teletran[structure]`) or core? `ast`-only could be core, since it
  adds no dependency.
