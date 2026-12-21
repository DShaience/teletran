---
area: sandbox
status: open
size: medium
raised: 2026-11-30, Phase 13f: the approval path exists, the grant doesn't
---

# Runtime network access for one approved host

## Problem

A POC that has to call an API while it runs (a hosted model, a dataset service)
asks with `request_external_action`, and a person can approve it. The approval
is answered "approved, but unavailable": the sandbox runs with `--network none`,
and there is nothing yet that lets one host through.

## Direction

An egress proxy container on an internal Docker network, allowing exactly the
approved host for that POC (PRD §14.3), with the sandbox's `HTTPS_PROXY` pointed
at it. The proxy's log is the audit trail. Only build it when a real plan needs
it: no POC so far has.
