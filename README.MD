# Teletran

Teletran is an attempt at creating a POC-capable MAS (multi-agent system) that
checks on the newest developments relevant for a product or a repo, and
proposes POCs to test their potential impact. It's an autonomous system that
runs each attempt as an isolated, throwaway experiment — its own branch, a
tight budget, and an explicit stop condition — and keeps a durable record of
what was learned, whether the idea panned out or not.

## The idea, in short

Most teams either skim what's new in their field and forget it, or a good
idea to try gets stuck behind "we should get to that eventually." Teletran
automates the noticing and ranking part, and — once a human gives the
go-ahead — automates a cheap, isolated attempt at finding out whether an idea
is actually worth pursuing.

The loop:

1. **Scan** — pull in recent developments relevant to the product: papers
   (Europe PMC, OpenAlex, Semantic Scholar, arXiv), new repositories, the
   product's own backlog, and general discussion. Every run reports which venues
   were searched and which weren't.
2. **Rank** — score each candidate on relevance, impact, feasibility, and how
   fast it could be validated.
3. **Gate** — a human reviews the ranked list and greenlights what's worth
   trying. Nothing gets built without this. Each candidate shows how it was
   found — source, query, that source's own numbers — separately from what the
   agent concluded, and a score citing something that doesn't exist is refused.
4. **Build** — a scoped, budgeted attempt to find "signs of oil": the minimum
   evidence needed to know if the idea holds up, isolated in its own branch.
5. **Report** — the outcome (pass, fail, or inconclusive) is kept as durable
   memory, independent of whatever happens to the experimental code.

## No vendor lock-in

Teletran itself never calls an AI model. It's a small local server (via
[MCP](https://modelcontextprotocol.io)) plus a lightweight, model-free
scheduled scanner — all the actual reasoning (scoring, coding, judging
outcomes) is done by whatever AI agent/subscription you already use (Claude,
ChatGPT/Codex, or anything else that speaks MCP). Teletran supplies the
structure and memory; your own agent supplies the intelligence.

## Status

Working software, not yet published to PyPI. Phases 0-12 of the implementation
plan are complete: the Collector, the MCP server, the build/resume machinery,
the Product Brief and its scoring gate, and seven sources — GitHub, arXiv, your
repo's own issues, Hacker News, Europe PMC, OpenAlex and Semantic Scholar — so a
product whose field publishes in journals is served as well as one whose field
ships code. Install it from a
local checkout — see [`teletran/README.md`](teletran/README.md) for the
quickstart. The full design lives in two documents in [`teletran/`](teletran/):

- [`MultiPOCAgent.prd`](teletran/MultiPOCAgent.prd) — the requirements &
  architecture PRD
- [`ImplementationPlan.prd`](teletran/ImplementationPlan.prd) — tech stack
  and build sequencing

## Getting oriented

If you're picking this up for the first time, the two docs above are the
best starting point — read `MultiPOCAgent.prd` first for the why and how,
then `ImplementationPlan.prd` for the build plan. Then follow the quickstart in
[`teletran/README.md`](teletran/README.md) to run it against a repo.
