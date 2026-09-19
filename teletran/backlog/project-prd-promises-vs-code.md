---
area: project
status: open — needs a decision per item, not implementation
size: small per item
raised: 2026-09-14, found while writing the handover; verified against the code 2026-09-19
---

# PRD promises the code doesn't keep

## Problem

Several things the PRD specifies were never built, and a few config fields exist
but are read by nothing. A PRD that promises behaviour the code lacks is worse
than one that never mentioned it: it misleads a new reader, and it quietly makes
the design document untrustworthy.

The decision for each is the same and it is *not* "when do we build this" — it is
**build it, or delete the promise.**

## Verified against the code on 2026-09-19

| Promise | Where | State |
|---|---|---|
| `max_pocs_to_greenlight` | PRD §8 | Not in `config.py`, not anywhere in the code |
| `auto_mode` | PRD §8 | Same — specified, never built |
| Reject cooldown (`cooldown_until`) | PRD, twice | The field exists on `LedgerEntry` and is never written. `reject` sets no cooldown, so a rejected candidate can return on the next run and be re-triaged forever |
| Per-POC PRD | PRD §12.3 | `LedgerEntry.prd_path` exists and is never set. Success and kill criteria per POC — arguably the most substantive of these, since it is what a Builder is supposed to work against |
| `tech_stack` | config | Declared, read by nothing |
| `reviewers` | config | Declared, read by nothing |

## A related gap, real but different in kind

`start_build_checkpoint` computes `over_budget` from `greenlit_at` against
`builder_budget_minutes`, so a *late* checkpoint does flag itself. What nothing
notices is **silence**: an agent that never calls the checkpoint tool at all
leaves a POC sitting in `greenlit` indefinitely with no flag. Teletran can't fix
that without something scheduled — a stale-POC check in the Collector run would
be the cheap version, since the Collector already runs on a timer.

## Suggested disposition (to confirm)

- **Build:** the reject cooldown. It is small, and without it the Gate re-presents
  the same rejected candidates forever, which is exactly the busywork Teletran
  exists to remove.
- **Build:** a stale-POC flag during the Collector run, for the silence case.
- **Decide:** the per-POC PRD. It is real design, not an oversight, and it
  interacts with whatever a Builder session is told to do.
- **Delete from the PRD:** `max_pocs_to_greenlight` and `auto_mode`, unless
  unattended operation is genuinely wanted — both only make sense in a mode that
  was explicitly ruled out at design time.
- **Delete from config:** `tech_stack` and `reviewers`, unless something is about
  to read them. The repo profile already derives the tech stack from the tree.
