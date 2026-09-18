---
area: collector
status: open
size: tiny
raised: 2026-09-13, live trial rounds 1-3 (hit every round)
---

# A `repo_issues` 404 that says what's actually wrong

## Problem

Pointing `repo_issues` at a private repo without a token produces a bare
`Client error '404 Not Found'` in the Collector's error list. GitHub returns 404
rather than 403 for a repo the requester can't see, so the message reads as "that
repo doesn't exist" when the truth is "you aren't authenticated to see it". The
trial hit this in all three rounds, and the cycle still reports overall success,
so `errors=2` is easy to skim past.

## Proposed

Catch the 404 on this source and say: not found, **or** private with no
`token_env` configured — and note that a private repo's issues need a token with
the full `repo` scope, since `public_repo` is not enough.

## Related

`cli-per-user-credential-config.md` — the underlying "where do tokens live"
question.
