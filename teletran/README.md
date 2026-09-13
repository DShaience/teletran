# teletran

The Teletran package: a stateful [MCP](https://modelcontextprotocol.io) server
plus a model-free scheduled Collector. It never calls an AI model itself --
the reasoning (scoring candidates, judging outcomes, writing code) is done by
whatever MCP-capable agent you already run (Claude Code, etc.) against your
own subscription. See [`../MultiPOCAgent.prd`](../MultiPOCAgent.prd) for the
full design and [`../ImplementationPlan.prd`](../ImplementationPlan.prd) for
how it's built.

## Install

Not yet published. From this directory, in a virtualenv:

```
pip install -e ".[dev]"
```

## Set up a repo

```
teletran init --path . --product-name "My Product"
```

This scaffolds `poc-mas.yaml` (the product config), `poc-results/` (the
durable ledger and outcome reports -- kept separate from any POC's code so
discarding a POC's branch never loses what was learned from it), and adds a
`.gitkeep` under the ledger directory.

Edit `poc-mas.yaml` to add at least `domain_tags` (what the Collector
searches for) and, if you want the `repo_issues` source, a
`sources.repo_issues.repo: owner/name` entry.

## Run the Collector

```
teletran collect --path .
```

Fetches from GitHub, arXiv, your configured repo's issues, and Hacker News;
dedupes mechanically against the ledger; logs every run to
`poc-results/collector.log` (including per-source failures, which don't abort
the cycle). This is what you'd put on a cron job / scheduled task / CI
schedule -- it needs no AI credentials at all.

## Connect an agent

```
teletran serve --path .
```

Runs the MCP server over stdio. Point an MCP-capable agent (e.g. Claude Code)
at this command to drive the actual loop: it reads `poc-mas://candidates/pending`,
`poc-mas://ledger`, `poc-mas://rubric`, and `poc-mas://config`/`context-docs`
to reason, then calls `submit_score`, `greenlight`, `reject`,
`start_build_checkpoint`, and `report_outcome` to record what it decided and
did. `greenlight` isolates the POC in its own git worktree on a
`poc/<id>-<slug>` branch (or a directory copy if git isn't available) --
either way, the main working tree is never disturbed.

## Config reference (`poc-mas.yaml`)

| Field | Meaning |
|---|---|
| `product_name`, `description` | What this install is watching. |
| `domain_tags` | Search terms for the Collector's GitHub/arXiv/HN sources. |
| `context_docs` | Paths to PRD/strategy docs the agent reads in full for judgment calls a tag can't carry. |
| `base_branch` | Where Teletran's own bookkeeping commits land (default `main`). |
| `rubric_weights` | Per-dimension weights for `submit_score`; default favors impact. |
| `sources.<name>.token_env` | Env var name holding a credential -- never the credential itself. |
| `sources.repo_issues.repo` | `owner/name` for the repo-issues source. |
| `builder_budget_minutes` | Advisory Builder budget (PRD §14) -- flags over-budget, can't force a stop. |

## Status

Phases 0-5 of the implementation plan are complete: data layer, all four
Collector sources, the MCP server, branch/build/resume machinery, and this
polish pass (schema-version checking, this README).
