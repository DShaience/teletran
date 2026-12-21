---
area: agents
status: trigger fired 2026-11-29 (unattended operation); scheduled with Phase 14
size: medium
raised: 2026-09-19, while deciding how to answer the accountability finding
---

# Second-opinion scoring

## The idea

Re-score the top N candidates in a fresh context that hasn't seen the first
scores, and keep both passes in `score_history`. Divergence is the signal: two
independent passes agreeing is weak evidence of care, while two passes disagreeing
wildly is strong evidence that the ranking means little.

## Why it was deferred, and why that has changed

It was deferred on 2026-09-19 because it roughly doubled the token cost of a
triage pass to address a problem nobody had measured.

Both halves of that changed with revision 2 of the PRD:

- **A listed trigger fired.** "Teletran is ever driven unattended, where no human
  reads the table before a build starts" is now the design: the per-candidate
  gate is gone, and the Selector builds from the ranked table directly.
- **The cost argument mostly went away.** On a local model, tokens are free and
  the cost is wall-clock time: about one to thirteen seconds per score on the
  reference setup, depending on whether thinking is on.

It is still not built yet, on purpose: it belongs with the agent evaluation
harness (ImplementationPlan Phase 14), as the cheapest stability measure, once
there are unattended runs to measure.

## The remaining triggers, still worth watching

- A human reading `report.md` finds a built POC was obviously unpromising, and
  the score history gives no clue why it ranked highly.
- Two runs score the same candidate very differently.
- Someone other than the author starts relying on the ranked table.

## Decide when building it

- Top N only, or a random sample across the table too.
- Whether the second pass may see the first (independence against wall time).
- Whether divergence blocks selection or only annotates it. With no human gate,
  blocking is the stronger argument: the Selector is the only reader.
- Whether the second pass should use a different model or sampling temperature.
  On one GPU, a different temperature is the practical option, and it is weaker
  evidence than a different model.
