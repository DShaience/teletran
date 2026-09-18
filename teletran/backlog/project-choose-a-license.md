---
area: project
status: open — blocks going public
size: small
raised: 2026-09-13, at the user's request
---

# Choose a license before the repo is ever made public

## Problem

The repo is deliberately unlicensed, which means all rights reserved by default.
That is a fine state for a private repo and a bad one for a public repo, where
it produces ambiguity rather than protection.

Note that making a repo public on GitHub grants other users the right to view and
fork it under GitHub's Terms of Service, even with no license present.

## Direction

The stated preference is "as restrictive as can be", which points toward a
proprietary or source-available license (e.g. BUSL, PolyForm) rather than an OSI
open-source one.

## Constraint

Decide **before** the repo goes public, not after. Relicensing is easy while
there's one author and no external contributors, and hard afterwards.
