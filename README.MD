# Teletran

Teletran is a POC-capable multi-agent system (MAS). It watches for the newest
developments relevant to a product or a repo, ranks them, and builds the most
promising ones as small, isolated experiments, each with its own branch, a tight
budget and an explicit stop condition. It keeps a durable record of what was
learned, whether the idea panned out or not.

## The idea, in short

Most teams either skim what's new in their field and forget it, or a good idea
gets stuck behind "we should get to that eventually." Teletran automates the
noticing, the ranking and a cheap first attempt at finding out whether an idea is
actually worth pursuing.

The loop, run by specialist agents:

1. **Scout**: pull in recent developments relevant to the product: papers
   (Europe PMC, OpenAlex, Semantic Scholar, arXiv), new repositories, the
   product's own backlog, and general discussion. Every run reports which venues
   were searched and which weren't.
2. **Review**: score each candidate on relevance, impact, feasibility and how
   fast it could be validated, grounded in a human-approved Product Brief. A
   score citing something that doesn't exist is refused.
3. **Select**: plain code, not a model, picks what to build, within caps on how
   many builds run per cycle and at once.
4. **Plan**: write the hypothesis and the success test *before* building: the
   commands whose output will show "signs of oil".
5. **Build**: implement the plan in its own branch, inside a Docker sandbox with
   no network. Packages and downloads from trusted hosts are fetched for it by a
   separate container that can't see the repo; anything else waits for a human's
   approval.
6. **Evaluate and report**: run the success test, judge the result against it,
   and keep the outcome (pass, fail or inconclusive) as durable memory,
   independent of the experimental code.

```mermaid
flowchart LR
    C["Collect"] --> R["Review"] --> S["Select"] --> P["Plan"] --> B
    subgraph sandbox["Docker sandbox"]
        B["Build"]
    end
    B --> E["Evaluate"]
    E -->|retry| B
    E --> rep[("Report + ledger")]
```

The full architecture diagram, with the agents, the approvals and where each
output lands, is in the [package README](teletran/README.md).

## Local-first

The agents run on a local model served by [llama.cpp](https://github.com/ggml-org/llama.cpp)
(or anything with an OpenAI-compatible API), so no paid API is required and
nothing leaves your machine except the Collector's searches. Each role can point
at a different model, so a stronger or hosted one can take a single role, such as
the Builder.

Every agent call is recorded: the exact prompt, the model's reasoning, its answer
and every tool call, so you can always find out why something was scored, built
or judged the way it was.

## Status

**Revision 2, the multi-agent system, is complete through Phase 13** on the
`MAS-refactor` branch. Phases 0–12 built Teletran as an MCP server driven by an
external agent; its model-free core (the Collector and its seven sources,
cross-source dedup, the ledger, provenance and citation checks, the Product Brief
and its gate, worktree isolation) carried over, and the MCP layer is gone. Every
role now runs in-process on a local model, and the first POCs have been planned,
built in the sandbox and evaluated end to end. The package README
([`teletran/README.md`](teletran/README.md)) covers installing and running it.

Not yet published to PyPI. The design lives in two documents in
[`teletran/`](teletran/):

- [`MultiPOCAgent.prd`](teletran/MultiPOCAgent.prd): requirements and
  architecture (revision 2, the multi-agent design)
- [`ImplementationPlan.prd`](teletran/ImplementationPlan.prd): tech stack and
  build sequencing, including the Phase 13 migration

## Getting oriented

Read `MultiPOCAgent.prd` first for the why and how, then `ImplementationPlan.prd`
for the build plan. To run what exists today, follow the quickstart in
[`teletran/README.md`](teletran/README.md).
