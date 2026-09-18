---
area: mcp
status: open
size: small
raised: 2026-09-13, live trial round 1 (pre-trial source read, finding 1)
---

# `abandon_poc`, and making `create_poc_branch` idempotent

## Problem

Nothing reverses a `greenlight`. Once a candidate is greenlit, its worktree and
branch exist and its ledger entry sits in `greenlit` / `in-progress` /
`needs-attention` forever unless a human runs `git worktree remove` and
`git branch -D` by hand, outside any tool Teletran exposes. Mid-flight
abandonment is normal — it's the expected outcome of a cheap experiment that
stops looking worthwhile — so the one path Teletran doesn't support is one of
the most common.

Re-greenlighting the same candidate also hard-fails, because
`create_poc_branch` isn't idempotent: the worktree it wants to create is
already there.

## Proposed

- An `abandon_poc` tool that removes the worktree and moves the ledger entry to
  a terminal status with a reason.
- **Never delete the branch.** PRD §13: the code may be worth something later,
  and a branch costs nothing. The worktree is the disposable part.
- Make `create_poc_branch` idempotent, so re-greenlighting reattaches rather
  than failing.

## Open questions

- Which status does an abandoned POC land in — `killed-early`, or a new one?
  `killed-early` currently implies a budget or checkpoint decision, not a human
  changing their mind.
- Should abandonment be a commit point, given triage decisions currently aren't
  (see `mcp-commit-ledger-for-triage.md`)?
