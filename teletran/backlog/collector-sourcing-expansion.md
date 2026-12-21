---
area: collector
status: partly shipped in Phase 8b; one part now in PRD revision 2 §12.8
size: medium
raised: 2026-09-18, after researching how other agent systems find new work
---

# Agent-proposed queries, and a brief that chooses its own venues

## Shipped in Phase 8b

Europe PMC, OpenAlex and Semantic Scholar as sources; a registry that reports
every known source as ready, disabled or unconfigured; shared pacing and retry;
GitHub's progressive relaxation.

## Moved into the design

Revision 1 proposed a `propose_candidates` MCP tool so the driving agent could
submit what its own search tools found. With MCP retired, the equivalent is the
Scout's optional query step (PRD §12.8): the model proposes extra search phrases
from the brief and the Collector runs them, recording `provenance.origin: agent`.
It has no phase yet; it fits after 13c, once traces show what the Reviewer makes
of the baseline. The rule carries over unchanged: it **complements** the
model-free baseline and never replaces it, because agent-generated ideas cluster
near their starting point.

## Still open

- **The Product Brief proposes its own venues**: which sources, and which arXiv
  categories, approved at the same gate as the tags. Phase 8b made venues
  configurable; nothing yet proposes them. A disabled source stays visible with
  its reason, so a blind spot can't form silently.
- **arXiv via its daily category feeds** instead of the query API, which would
  remove the timeouts that hit every trial round at the cost of filtering
  locally.

## Stays optional

- Third-party search backends are an optional, flagged source, never a hard
  dependency.
- Paid vendors (Exa, Parallel, Valyu) are opt-in only and documented as such:
  they cost money, send the brief's terms to a third party, and put a model in
  the loop on their side.

## Constraint

No key ever becomes required beyond OpenAlex's, which the source degrades around
by reporting itself unconfigured. The Collector itself stays model-free; any
model use is in the Scout's optional step, outside it.
