---
area: mcp
status: deferred by decision — revisit only when a trigger below fires
size: medium
raised: 2026-09-19, while deciding how to answer the accountability finding
---

# Second-opinion sampling at the Gate

## The idea

Before greenlighting, re-score the top N candidates in a *fresh* agent session
that hasn't seen the first scores, and keep both passes in `score_history`. A
human comparing them can see whether the ranking is stable or an artefact of one
session's mood. Divergence is the signal: two independent passes agreeing is
weak evidence of care, while two passes disagreeing wildly is strong evidence
that the ranking means little.

## Why it is deferred

Deliberately, not by omission. It roughly doubles the token cost of a triage
pass, and there is no evidence yet that scores *are* unstable — the problem is
so far theoretical. Optimising before the problem is experienced in a
significant way would be building machinery for a failure nobody has measured.

Build `collector-candidate-provenance.md` first and see whether checkable claims
plus visible provenance are enough on their own.

## Revisit when any of these happens

- A human at the Gate disagrees materially with the agent's ranking more than
  occasionally — the ranked order is not one they would have produced.
- A greenlit POC turns out to have been obviously unpromising in hindsight, and
  the score history gives no clue why it ranked highly.
- Two sessions score the same candidate very differently and nobody can say which
  was right.
- Teletran is ever driven unattended, where no human reads the table before a
  build starts.
- Someone other than the author starts relying on the ranked table, so "I know
  how carefully I scored these" stops being available as an answer.

## If it is built

Decide then: sample the top N or a random subset; whether the second pass sees
the first (independence versus cost); whether divergence blocks a greenlight or
merely annotates it; and whether the second pass must come from a different
model, which Teletran cannot verify and would have to take on trust.
