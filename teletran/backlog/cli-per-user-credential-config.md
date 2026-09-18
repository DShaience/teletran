---
area: cli
status: open
size: medium
raised: 2026-09-18, while setting up keys for the sourcing work
---

# `teletran configure`: credentials per user, not per repo

## Problem

Two different kinds of configuration are currently conflated:

- **What to watch** — `domain_tags`, exclusions, the brief, the base branch. Per
  repo, belongs in `poc-mas.yaml`, and should be committed so a team shares it.
- **How to reach the APIs** — tokens. Per person and per machine, and shouldn't
  be near the repo at all.

Today both sit side by side. One person watching three repos from a single
install copies the same token three times, rotates it in three places, and keeps
three secret files that only a `.gitignore` rule stands between and disclosure.

## Proposed

A precedence chain:

1. **Real environment variable** — always wins, so CI and one-off overrides keep
   working.
2. **Repo `.env`** — for when *this* repo genuinely needs a different token.
3. **User config** (`%APPDATA%\teletran` / `~/.config/teletran`) — the normal
   home for personal keys.

Plus a `teletran configure` command that prompts without echoing, so a key never
lands in shell history or a terminal buffer; writes with restrictive
permissions; and lists which sources are configured and what each unconfigured
one would buy.

## Constraint

**No key is ever required.** Every source degrades without one, or Teletran stops
being installable-and-usable in one sitting.

## Open questions

- OS keyring versus a plain file. A keyring breaks headless and CI use, so at
  most an option, never the only path.
- What restrictive permissions mean meaningfully on Windows.
- Whether `serve` should tell the driving agent which useful keys are missing —
  names and payoffs only, never values.
