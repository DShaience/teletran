---
area: collector
status: partly shipped in Phase 8b
size: medium
raised: 2026-09-18, after researching how other agent systems find new work
---

# Agent-proposed candidates, and a brief that chooses its own venues

## Shipped in Phase 8b

Europe PMC, OpenAlex and Semantic Scholar as sources; a registry that reports
every known source as ready, disabled or unconfigured, in the CLI and as
`poc-mas://sources`; shared pacing and retry; GitHub's progressive relaxation.

## Still open

- **`propose_candidates`**, an MCP tool that lets the driving agent submit what it
  found using whatever search tools it already has, recording provenance (tool,
  query, raw fields) and verified mechanically by Teletran. It must *complement*
  the Collector's unattended baseline rather than replace it: agent-generated
  ideas cluster near their starting point, so the baseline must not itself be
  agent-generated.
- **A Collector-side relevance signal** stored on each candidate — OpenAlex
  returns a `relevance_score`, GitHub a star count, and which tier of the
  relaxation ladder answered is itself a signal. Storing it separately from the
  agent's inferred score is the structural answer to the trial's accountability
  finding: the ledger should distinguish what was found mechanically from what an
  agent concluded. Needs a schema bump.
- **The Product Brief proposes its own venues** — which sources, and which arXiv
  categories — approved at the same gate as the tags. Phase 8b made venues
  configurable; nothing yet proposes them. A disabled source stays visible with
  its reason, so a blind spot can't form silently.
- **arXiv via its daily category feeds** instead of the query API, which would
  remove the timeouts that hit every trial round at the cost of filtering
  locally.

## Stays optional

- Third-party search backends (an MCP server or CLI that already wraps 20+ paper
  sources) are an optional, flagged source, never a hard dependency.
- Paid vendors (Exa, Parallel, Valyu) are opt-in only and documented as such:
  they cost money, send the brief's terms to a third party, and put a model in
  the loop on their side.

## Constraint

No key ever becomes required beyond OpenAlex's, which the source degrades around
by reporting itself unconfigured. Teletran still never calls a model.
