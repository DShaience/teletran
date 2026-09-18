---
area: collector
status: open
size: tiny
raised: 2026-09-14, live trial round 2 (relevance taxonomy, bucket E)
---

# Drop or deprioritise candidates with no description

## Problem

Two of twenty candidates in the trial's batch had an empty GitHub `description`,
leaving a bare repo name as the only thing to judge relevance from. The driving
agent then spends a scoring round-trip guessing from a title.

## Proposed

Filter or deprioritise them at collection time. This is purely mechanical — no
semantic judgment needed.

## Open questions

Drop, or keep and mark? Dropping is simpler; marking preserves the option of a
human noticing a promising name. A brand-new repo with no description yet is
exactly the kind of early-stage work Teletran is meant to catch, which argues
for deprioritising rather than discarding.
