# Backlog

One file per item. Nothing here is scheduled; the phased plan lives in
[`../ImplementationPlan.prd`](../ImplementationPlan.prd) §3.

## Naming

`<area>-<slug>.md`, where area is one of `cli`, `collector`, `mcp`, `docs` or
`project`. No numbers: they collide across branches and say nothing about the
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
| [`collector-sourcing-expansion`](collector-sourcing-expansion.md) | collector | medium | Partly shipped in 8b; agent-proposed candidates and brief-chosen venues remain |
| [`collector-candidate-provenance`](collector-candidate-provenance.md) | collector | medium | The Gate can't tell careful analysis from plausible numbers; design agreed |
| [`cli-per-user-credential-config`](cli-per-user-credential-config.md) | cli | medium | Tokens are per repo today; they're per person. Worth doing before the new sources |
| [`mcp-abandon-poc`](mcp-abandon-poc.md) | mcp | small | Nothing reverses a `greenlight` |
| [`mcp-commit-ledger-for-triage`](mcp-commit-ledger-for-triage.md) | mcp | small | Triage decisions can sit uncommitted indefinitely |
| [`collector-empty-description-filter`](collector-empty-description-filter.md) | collector | tiny | A bare repo name is nothing to score against |
| [`docs-mcp-registration-and-reconnect`](docs-mcp-registration-and-reconnect.md) | docs | small | The documented registration path silently fails in VS Code |
| [`docs-companion-mcp-servers`](docs-companion-mcp-servers.md) | docs | tiny | Which other MCP servers pair well with Teletran |
| [`mcp-symbol-outlines`](mcp-symbol-outlines.md) | mcp | medium | The repo profile can't say what the code contains |
| [`project-prd-promises-vs-code`](project-prd-promises-vs-code.md) | project | small each | Specified but never built; each needs "build it or delete the promise" |
| [`project-choose-a-license`](project-choose-a-license.md) | project | small | Blocks the repo ever going public |
| [`mcp-second-opinion-sampling`](mcp-second-opinion-sampling.md) | mcp | medium | Deferred by decision — the file lists the triggers that should revive it |
