---
area: collector
status: open
size: small
raised: 2026-09-13, live trial rounds 1-3 (arXiv timed out in each)
---

# One retry with backoff, so a slow response doesn't lose a source

## Problem

A source that raises is logged and skipped for the whole cycle. arXiv timed out
in every trial round, which means that source silently contributed nothing that
day. The Phase 7d zero-result fallback doesn't help: it covers an *empty*
result, not a timeout or a 429.

## Proposed

One retry with backoff per source, respecting each API's stated pace — arXiv asks
for no more than one request every three seconds on a single connection, and
OpenAlex's semantic search returns a clean 429 carrying `retryAfter`.

## Related

`collector-sourcing-expansion.md` — retry logic wants to be shared across the
new sources rather than written per source, so these are best done together.
