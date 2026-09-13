# Changelog

Dates reflect when each change actually landed on `main` (the commit/merge
that introduced it, referenced in parentheses). Focused on the big blocks —
design docs and phase completions — not every individual commit. Newest
first.

## 2026-09-13

- **Phase 5 — schema-version policy, package docs, distribution polish.**
  Loading a config/ledger entry/run-state file now refuses newer
  `schema_version`s than the install understands. Added `teletran/README.md`
  with real install (local-path and `git+https`), quickstart, and Claude Code
  MCP-registration instructions. Building and installing an actual wheel into
  a fresh venv caught a real bug: a host repo's own `.gitignore` with a
  blanket `*.log` rule silently broke `teletran collect`'s own commits --
  fixed by force-adding Teletran's dedicated `poc-results/` bookkeeping
  (`fc82996`).
- **Phase 4 — branch/build/resume machinery.** `greenlight` now isolates a
  POC in its own git worktree on a `poc/<id>-<slug>` branch (or a
  directory-copy fallback without git), never disturbing the main working
  tree; `start_build_checkpoint` records the introspection self-check and
  flags over-budget/needs-attention as advisory signals; `report_outcome`
  writes the outcome report and commits it on the base branch. Also
  retrofitted the Phase 1/2 Collector to follow the commit protocol that had
  been deferred until this phase existed (`b66d5a9`).
- **Phase 3 — MCP server.** Read-only resources (`config`, `context-docs`,
  `rubric`, `candidates/pending`, `ranked-table`, `ledger`, `poc/{id}`) and the
  Scan → Score → Gate tools (`submit_score`, `greenlight`, `reject`,
  `run_collector`), built against the official `mcp` Python SDK over stdio.
  First phase usable end-to-end with a real driving agent (`650eea1`).

## 2026-09-12

- **Phase 2 — remaining Collector sources.** Added `ArxivSource`,
  `RepoIssuesSource`, and a Hacker News-backed `web` source, all behind the
  same `Source` interface (`4932c19`).
- **Phase 1 — GitHub Collector.** The `Source` protocol, mechanical dedup
  against the ledger, the collection-cycle orchestrator, and `teletran
  collect` wired to a real `GitHubSource` (`23d00ca`).
- **Phase 0 — package scaffolding.** Pydantic data models, `poc-mas.yaml`
  config loading, sharded ledger storage, and the `teletran init` CLI command
  (`a6caf25`).
- Added `ImplementationPlan.prd` (tech stack, module layout, six-phase build
  order) and rewrote `README.MD` (`c2851ef`).
- Reworked the PRD after a deeper architecture pass: sharded ledger storage,
  checkpoint-gated (not enforced) Builder guardrails with an introspection
  self-check, semantic dedup as a driving-agent responsibility, git made
  optional with a workspace-copy fallback, and a security/secrets section
  (`9fe46ae`).
- Added `MultiPOCAgent.prd`: the initial requirements/architecture PRD for a
  POC-capable multi-agent system (`602f352`).
- Initial commit (`a4f7ad1`).
