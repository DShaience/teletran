# Backlog

One file per item. Nothing here is scheduled; the phased plan lives in
[`../ImplementationPlan.prd`](../ImplementationPlan.prd) §3.

## Naming

`<area>-<slug>.md`, where area is one of `agents`, `cli`, `collector`, `docs`,
`project` or `sandbox`. No numbers: they collide across branches and say nothing about the
item.

Each file opens with `area`, `status`, `size` and `raised` — where the item came
from, so a reader can tell a live-trial finding from a design-time deferral.
Sizes are rough: tiny is under an hour, small is an afternoon, medium is a day
or two, large is its own phase.

**When an item lands, delete its file in the same commit.** The CHANGELOG is the
permanent record. This directory is a queue, not a history.

## Open items

| Item | Area | Size | Why it's here |
|---|---|---|---|
| [`agents-symbol-outlines`](agents-symbol-outlines.md) | agents | medium | The repo profile can't say what the code contains, and a local model's context can't afford to find out by reading |
| [`agents-second-opinion-sampling`](agents-second-opinion-sampling.md) | agents | medium | Its "runs unattended" trigger fired with revision 2; scheduled with Phase 14 |
| [`agents-lessons-rollup`](agents-lessons-rollup.md) | agents | small | Blocked: needs ~20 completed outcomes, and there are none |
| [`agents-feedback-aggregation`](agents-feedback-aggregation.md) | agents | medium | Critic objections, Evaluator verdicts and your overrides, rolled up to find systematic agent errors; waits for real objections |
| [`collector-sourcing-expansion`](collector-sourcing-expansion.md) | collector | medium | Agent-proposed queries moved into the PRD; brief-chosen venues and arXiv feeds remain |
| [`collector-prior-decision-links`](collector-prior-decision-links.md) | collector | small | Nothing surfaces "we decided about this before"; keyword links, computed at collection |
| [`project-prd-promises-vs-code`](project-prd-promises-vs-code.md) | project | small | Resolved through 13f; a re-check after Phase 13 remains |
| [`sandbox-runtime-network`](sandbox-runtime-network.md) | sandbox | medium | An approved runtime-network request can't be granted yet: needs an egress proxy for one host |
| [`project-choose-a-license`](project-choose-a-license.md) | project | small | Blocks the repo ever going public |

Removed with revision 2 (MCP retired): `docs-mcp-registration-and-reconnect` and
`docs-companion-mcp-servers`.
