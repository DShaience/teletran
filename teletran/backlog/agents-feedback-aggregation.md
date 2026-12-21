---
area: agents
status: future; revisit once the Critic has run on a few cycles
size: medium
raised: 2026-11-30, while adding the Critic (PRD §9.3)
---

# Aggregate critic feedback to improve the agents

## The idea

Every Critic objection is recorded with its type, the candidate, the fact it
cited, and what happened to it (accepted, rejected, withdrawn, and the score
change). One objection fixes one score. Many of them, aggregated, say where an
agent is systematically wrong:

- "`rubric_violation` on no-code dismissals, 2 of every 10 reviews" is a Reviewer
  prompt problem, not ten separate mistakes.
- "`duplicate` objections on GitHub forks" says dedup needs a rule.
- "`evidence_mismatch`, mostly accepted, on papers with self-reported benchmarks"
  says the caps or the prompt are off.

The same shape applies beyond the Critic: the Evaluator's verdicts on Builder
work, refused ops calls per agent, and your own overrides (`reject`, a dismissed
brief draft) are all corrections with a type and a target.

## What it might become

- A periodic roll-up per agent and per objection type: counts, acceptance rate,
  and examples. Read by a human first.
- Then proposals: a prompt change, a new ops rule, a cap adjusted, with the
  objections that motivate each. Applied only after a human agrees, and checked
  against the Phase 14 evaluation set so a fix for one pattern doesn't break
  another.

## Related

- `agents-lessons-rollup.md`: lessons from completed POCs. The same "aggregate
  corrections into improvements" loop, for the build half.
- `agents-second-opinion-sampling.md`: score stability, Phase 14.

## Why not now

There is nothing to aggregate yet. A roll-up is worth designing once a few cycles
of real objections show what the common patterns actually are.
