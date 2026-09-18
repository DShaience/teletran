---
area: mcp
status: open
size: small
raised: 2026-09-14, found while smoke-testing Phase 7 (not from the trial)
---

# A `commit_ledger` tool, so triage decisions aren't left uncommitted

## Problem

`submit_score`, `dismiss`, `greenlight` and `reject` all write ledger files, but
none of them is a commit point (PRD §13.1). Nothing is lost — the files are on
disk, and the next Collector run commits them — but without a *scheduled*
Collector, a triage session's decisions can sit uncommitted indefinitely, until
someone switches branches or cleans the tree and wonders what these changes are.

## Proposed

- A `commit_ledger` tool the driving agent calls once at the end of a triage
  pass: one commit per session, not per action.
- An uncommitted-changes count in `poc-mas://ranked-table`, so the state is
  visible to whoever reads it next.

## Ruled out

Committing on every action. It produces noisy history, and it would trip the
base-branch guard every time triage happens to run from a feature branch.

## Open questions

Whether the agent can be relied on to call it at all. Nothing forces the call,
which is the same weakness as the advisory Builder budget (PRD §14).
