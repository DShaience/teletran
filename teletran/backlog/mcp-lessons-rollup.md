---
area: mcp
status: blocked — needs roughly 20 completed outcomes before it is worth building
size: small
raised: 2026-09-20, while deciding whether Teletran needs a memory system
---

# `poc-mas://lessons`: what the ledger has actually taught

## Problem

Once POCs start completing, what was learned will be spread across dozens of
ledger entries and their `report.md` files. Reading all of them to answer "how
have we been doing?" costs more context than the answer is worth, and nobody will
do it.

For a corpus this small, **summarisation beats retrieval**: one modest resource
that states the aggregate, rather than machinery for finding individual past
records.

## Design sketch

A resource that computes, from the ledger alone and with no model involved:

- Outcomes by status: how many passed, failed, were inconclusive, were abandoned.
- Outcomes by source venue — which venues have produced work that survived the
  Gate, as opposed to merely producing candidates.
- The most common rejection and dismissal reasons, which is where `exclusions`
  should come from rather than guesswork.
- Score against outcome: did a high `weighted_total` predict a
  `completed-pass`? This is the only honest measure of whether the rubric works.
- Time from greenlight to outcome, against `builder_budget_minutes`.

## Why it is blocked, not merely queued

**`poc-results/` currently contains zero completed outcomes.** `report_outcome`
has never run, across four trial rounds. A lessons resource today would print
zeros and invite an agent to read meaning into noise.

Small numbers make this worse than useless rather than merely empty: score-versus-
outcome "calibration" over three POCs is not calibration, and a per-source hit
rate over five outcomes could retire a perfectly good venue on one unlucky run.

**Trigger: roughly 20 completed outcomes**, and even then it should report counts
plainly rather than dressing them as correlations.

## The prerequisite

Running a POC to completion. Until then, this item — and any other memory
feature — is a design for data that does not exist.

## Open questions

- Should it report per-source hit rate at all, given how easily a small sample
  kills a venue that was merely unlucky?
- Does it belong in the ranked table's context (where scoring happens) or stay a
  separate read, given the aim is fewer tokens rather than more?
- Does a human ever need this as a rendered markdown summary in `poc-results/`,
  for reading outside an agent session?
