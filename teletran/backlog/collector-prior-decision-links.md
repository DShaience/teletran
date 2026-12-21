---
area: collector
status: open — design deliberately conservative, see the risk section
size: small
raised: 2026-09-20, while deciding whether Teletran needs a memory system
---

# Show what was decided about similar candidates before

## Problem

Nothing surfaces prior decisions. If a near-identical candidate was rejected
eight months ago, or a similar POC was built and failed, the Reviewer has no
way to know short of reading the entire ledger — which nothing does, and which
would cost more context than the triage itself.

So the same judgement gets made repeatedly, and the outcome of the last attempt —
the thing `poc-results/` exists to preserve — informs nothing.

## Design sketch

Compute the link **at collection time**, and store it on the entry. That is the
whole trick: the agent never runs a search, it just reads a field that is already
there.

For each new candidate, find the few most similar prior entries by keyword
similarity over title and summary (TF-IDF, or BM25; no model, deterministic,
trivially fast at this corpus size), and record for each: the entry id, its
status, its `decision_reason`, and **how long ago** that decision was made.

## Ruled out: embeddings and RAG

- Embeddings need a model. Revision 2 changed half of this argument: Teletran now
  calls a local model, but a chat model is a poor embedder, so this would mean
  serving a second, embedding model next to it, which on one GPU has a real
  cost. The other two
  arguments below were always the stronger ones, and they still hold.
- The corpus is far too small to justify it. A year of daily runs is a few
  thousand short records — territory where keyword ranking is not a compromise
  but the better tool.
- Phase 10 made "why is this here" mechanically checkable and reproducible.
  "The index thought these were similar" is neither, and it changes when the
  model version changes.

Revisit only if the ledger passes several thousand entries *and* keyword linking
demonstrably misses things people care about.

## The risk this must be designed around

Memory entrenches. "We rejected this before" is exactly how a team misses a
technology that matured since, and Teletran already leans toward the familiar —
agent-generated ideas cluster near their starting point.

Two rules follow, and they are the point of the feature rather than caveats on it:

- **Show the age, always.** "Rejected 14 months ago, reason: too slow to matter"
  invites a re-look. "Already rejected" ends the thought.
- **Never act on it.** No auto-dismiss, no score adjustment, no filtering. The
  link is context for a human and an agent, not a decision.

There is a third, subtler reason for restraint: what would be retrieved is a past
*agent's* judgement, and Phase 10 exists precisely because agent judgement is not
self-certifying. A prior `decision_reason` deserves the same scepticism as a
fresh one, and should be presented as "what was concluded then", not as fact.

## Open questions

- How many links, and above what similarity — better to show nothing than three
  weak matches that imply a connection.
- Links are asymmetric and go stale: a candidate collected today can't know about
  one collected tomorrow. Recompute periodically, or accept the asymmetry?
- Does a completed-fail outcome deserve more prominence than a dismissal? The
  argument for yes is that it cost something to learn.
