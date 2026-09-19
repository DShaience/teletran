---
area: collector
status: agreed, not built
size: medium
raised: 2026-09-14, live trial (the "no accountability" finding, severity high)
---

# Candidate provenance, and checkable score claims

## Problem

A ledger entry records **what was found** (title, URL, summary) and **what the
agent concluded** (four scores, `product_fit`, `impact_for_product`,
`references`, `brief_version`). It records nothing about **why the Collector
surfaced it**, and nothing that lets anyone check the agent's claims.

The Gate — a human reviewing the ranked table — is the control point the whole
architecture rests on. The table looks identical whether it reflects careful
analysis or an agent producing plausible numbers in four seconds. In the tester's
words: no field captures "the Collector's raw signal" separately from "the
driving agent's inference".

Phase 7 (grounding fields, the brief gate) and Phase 8b (`poc-mas://sources`,
which shows what was and wasn't searched) addressed parts of this. The
per-candidate half is what remains.

## The honest limit

An agent's reasoning cannot be verified by any amount of schema. What is
achievable is **auditable inputs and checkable claims**: record the mechanical
facts, verify what is verifiable without a model, and make the gaps visible.
Anything promising more than that is theatre.

## Agreed design (decided 2026-09-19)

1. **Provenance recorded at collection time**: which source, the exact query,
   rank within the results, the source's own score (OpenAlex returns a relevance
   score, GitHub a star count), which relaxation tier answered, and whether the
   candidate was Collector-found or agent-proposed.
2. **Signals stay raw and per-source — never normalised.** A cosine similarity
   and a star count are not comparable, and flattening them into one number
   invents a comparability that doesn't exist.
3. **Display only; a tiebreak at most.** The signal must not drive the ranking.
   The moment Teletran ranks on it, Teletran has an opinion, and it is supposed
   to have none.
4. **Old entries show "provenance unknown".** They cannot be backfilled — the
   query that found them is gone — and saying so is honest and informative.
5. **`references` are verified mechanically, and a bad one fails the score.**
   A URL must resolve; a cited repo path must exist. A fabricated citation is the
   exact failure mode this finding is about, and it is checkable without a model,
   so it should be a hard failure rather than a flag.
6. **`scored_by` is stored, labelled self-reported.** It cannot be verified, but
   "all eight scores, one session, forty seconds" tells a human something real.

Needs a schema bump (2 → 3).

## Open questions

- Where verification runs: inside `submit_score` (fails immediately, costs a
  network call per reference) or as a separate audit pass over the ledger.
- Whether a reference pointing at something unrelated to the candidate should
  also fail, or only an unresolvable one. Resolvability is mechanical; relevance
  is not.
- Whether `propose_candidates` (see `collector-sourcing-expansion.md`) lands in
  the same change, since it needs the same provenance fields.

## Related

`mcp-second-opinion-sampling.md` — deliberately deferred until this proves
insufficient.
