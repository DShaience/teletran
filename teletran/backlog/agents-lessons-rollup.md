---
area: agents
status: blocked — needs roughly 20 completed outcomes before it is worth building
size: small
raised: 2026-09-20, while deciding whether Teletran needs a memory system
---

# A lessons view: what the ledger has actually taught

## Problem

Once POCs start completing, what was learned will be spread across dozens of
ledger entries and their `report.md` files. Reading all of them to answer "how
have we been doing?" costs more context than the answer is worth, and a small
local model has less context to spare than the agents revision 1 relied on.

For a corpus this small, **summarisation beats retrieval**: one modest view that
states the aggregate, rather than machinery for finding individual past records.

## Design sketch

A function in `views.py` that computes, from the ledger alone and with no model
involved:

- Outcomes by status: how many passed, failed, were inconclusive, were killed.
- Outcomes by source venue: which venues have produced work that survived
  selection and evaluation, as opposed to merely producing candidates.
- The most common dismissal and rejection reasons, which is where `exclusions`
  should come from rather than guesswork.
- Score against outcome: did a high `weighted_total` predict a `completed-pass`?
  This is the only honest measure of whether the rubric works, and with no human
  gate it is also the main check on `build_threshold`.
- Time from greenlight to outcome, against `builder_budget_minutes`.

Two consumers: `teletran status` for a human, and a short block in the Reviewer
and Planner prompts.

## Why it is blocked, not merely queued

**`poc-results/` contains zero completed outcomes.** `report_outcome` never ran
across four trial rounds. Phase 13g is the first point at which outcomes can
exist. A lessons view today would print zeros and invite a model to read meaning
into noise.

Small numbers make this worse than useless rather than merely empty:
score-versus-outcome "calibration" over three POCs is not calibration, and a
per-source hit rate over five outcomes could retire a perfectly good venue on one
unlucky run.

**Trigger: roughly 20 completed outcomes**, and even then it should report counts
plainly rather than dressing them as correlations.

## Open questions

- Should it report per-source hit rate at all, given how easily a small sample
  kills a venue that was merely unlucky?
- Should the agents see it at all, or only humans? A model shown "venue X has
  produced no passes" may start scoring X's candidates down, which is a feedback
  loop with no human in it.
