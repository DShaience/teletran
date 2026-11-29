---
area: project
status: open — mostly resolved by PRD revision 2; two items remain
size: small per item
raised: 2026-09-14, found while writing the handover; verified against the code 2026-09-19; re-sorted 2026-11-29
---

# PRD promises the code doesn't keep

## Problem

A PRD that promises behaviour the code lacks misleads a new reader and quietly
makes the design document untrustworthy. The decision for each item is **build
it, or delete the promise.**

## Disposition under revision 2 (2026-11-29)

| Promise (revision 1) | Disposition |
|---|---|
| `max_pocs_to_greenlight`, `auto_mode` | **Replaced.** Unattended operation is now the design; the caps are `autonomy.max_builds_per_cycle`, `max_active_pocs` and `enabled` (PRD §8), built in Phase 13e |
| Per-POC PRD, `prd_path` | **Replaced** by the Planner's `plan.yaml` and `plan_path` (PRD §12.3), Phase 13e |
| `tech_stack`, `reviewers` | **Deleted** from the PRD. The config fields go in 13e with the schema bump |
| Advisory build guardrails, the "silent POC" gap | **Replaced** by enforced budgets in the orchestrator (PRD §14.4); a POC can't go silent when Teletran runs the loop itself |
| Reject cooldown (`cooldown_until`) | **Still open.** The field exists and is never written. The Selector must honour it (PRD §8), so `reject` has to set it: build in 13e |

## Check again after Phase 13

Revision 2 makes many new promises. When 13h lands, re-verify the PRD against the
code the same way this file did on 2026-09-19, and record what doesn't match.
