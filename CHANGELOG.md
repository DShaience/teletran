# Changelog

Dates reflect when each change actually landed on `main` (the commit/merge
that introduced it, referenced in parentheses). Focused on the big blocks —
design docs and phase completions — not every individual commit. Newest
first.

## 2026-09-13

- **Product Brief design and Phase 7 plan.** The first live trial's
  recommendations were technically valid but not grounded in the product: the
  scoring agent had understood the product by exploring the repo, but nothing
  captured that understanding, let a human verify it, or fed it back into what
  the Collector searched for. The PRD now designs a human-approved Product Brief
  as a gate before any scoring (§8.1), a model-free repo profile to build it
  from (§12.7), relevance as a gate rather than one term in a weighted sum, and
  required product-grounded score fields. The implementation plan sequences the
  work as Phase 7 and resolves its open decisions, including `ruamel.yaml` for
  comment-preserving config write-back, chosen after vetting (`a10ad3a`).
- **Phase 6 — fixes from the first live trial.** Six issues found by running
  Teletran against a real repo for the first time, each verified against live
  behaviour rather than mocks:
  - *GitHub source returned noise.* Domain tags were joined unquoted, which
    ANDs every bare word — three tags became six required words, matching six
    incidental repos. Now each tag is quoted as a phrase and OR'd, searches
    `in:name,description` (readme matching pulled in "awesome list" repos), and
    filters for recently-created work that already has traction instead of
    sorting by last-pushed. The same tags that produced 6 junk results now
    return 20 topical ones.
  - *The Collector's `summary` was silently discarded* when writing a ledger
    entry, so a human reviewing the ranked table saw a title and a score but
    not the description the Collector actually fetched.
  - *No declared score scale.* `submit_score` took unbounded floats and the
    rubric never stated a range, so each session invented one — and since the
    ranked table sorts on the weighted total, entries scored on different
    scales were silently incomparable. Now 1-5, higher-is-better on every
    dimension, published in `poc-mas://rubric` and enforced in the tool.
  - *`candidate_id` was unvalidated* before being used as a filesystem path
    component, despite arriving from external API responses and from MCP tool
    arguments. Now allowlisted; the Collector skips unusable ids rather than
    aborting the cycle.
  - *`commit_base_branch` committed to whatever branch happened to be checked
    out.* It now refuses unless HEAD is on `base_branch`, says so, and leaves
    the files on disk to be committed deliberately.
  - *README led with the `git+https://` install*, which cannot work while the
    repo is private. Local-path install is now the primary documented path.

  (`59fcf71`)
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
