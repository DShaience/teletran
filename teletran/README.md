# teletran

The Teletran package: a stateful [MCP](https://modelcontextprotocol.io) server
plus a model-free scheduled Collector. It never calls an AI model itself --
the reasoning (scoring candidates, judging outcomes, writing code) is done by
whatever MCP-capable agent you already run (Claude Code, etc.) against your
own subscription.

> **This README documents the MCP version, which is being replaced.** Revision 2
> of [`MultiPOCAgent.prd`](MultiPOCAgent.prd) redesigns Teletran as an
> in-process multi-agent system on a local model, and Phase 13 of
> [`ImplementationPlan.prd`](ImplementationPlan.prd) migrates to it in steps.
> Everything below stays accurate until Phase 13h removes `teletran serve`; each
> sub-phase updates the sections it changes.

## The local model (Phase 13, in progress)

Agents run on any OpenAI-compatible endpoint, llama.cpp by default. Configure it in
`poc-mas.yaml` (every field is optional; these are the defaults):

```yaml
llm:
  base_url: http://localhost:8080/v1
  model: teletran-gemma26
  roles:
    reviewer: { thinking: false, max_tokens: 1500 }
```

Then check that it works:

```
teletran llm check --path .
```

That confirms the model is served and that structured output and tool calling both
work, with timings. Inside a Teletran repo it also writes a trace to
`poc-results/traces/`, which is gitignored.

## Install

Not yet published to PyPI. In the virtualenv for the repo you want Teletran
to watch (requires Python 3.10+):

**From a local checkout of this repo** -- the reliable path, and the one to
use unless you know you have GitHub access to this repo:

```
pip install "E:\development\teletran\teletran"
```

(Point that at wherever your Teletran checkout lives; it's the directory
containing `pyproject.toml`.)

**From GitHub** -- only works if you can authenticate to the repo, which is
**private today**, so an unauthenticated `pip install` from it will fail:

```
pip install "git+https://github.com/DShaience/teletran.git@main#subdirectory=teletran"
```

Replace `@main` with a specific branch, tag, or commit to pin a version.
`#subdirectory=teletran` is required because the package lives in a
subdirectory of the repo, not at its root.

Either way, this installs a `teletran` command on your `PATH` inside that
virtualenv. The source location above has nothing to do with which repo
Teletran operates on -- that's always whatever `--path` you pass it (default:
the current directory), so one install can be pointed at any number of repos.

For working on Teletran itself (editable install, with test deps):

```
pip install -e ".[dev]"
```

## Quickstart

```
cd /path/to/the/repo/you/want/teletran/to/watch
pip install "/path/to/your/teletran/checkout/teletran"
teletran init --path . --product-name "My Product"
# edit poc-mas.yaml: at least set domain_tags
teletran configure                 # optional: store API keys once per machine
teletran collect --path .          # populate the ledger once, manually
teletran serve --path .            # then point your MCP-capable agent at this
```

## Set up a repo

```
teletran init --path . --product-name "My Product"
```

This scaffolds `poc-mas.yaml` (the product config), `poc-results/` (the
durable ledger and outcome reports -- kept separate from any POC's code so
discarding a POC's branch never loses what was learned from it), and adds a
`.gitkeep` under the ledger directory. It also adds `.env` to the repo's
`.gitignore` and writes a `.env.example`, so credentials have an obvious home
that git won't pick up.

Edit `poc-mas.yaml` to add at least `domain_tags` (what the Collector
searches for) and, if you want the `repo_issues` source, a
`sources.repo_issues.repo: owner/name` entry.

## Credentials

**Teletran needs no API keys at all.** Every source works unauthenticated, and
the reasoning half runs on the agent subscription you already pay for. A
credential only ever buys headroom, or access to something private:

| Source | Without a key | With one |
|---|---|---|
| GitHub repos | Works — 10 searches/min | 30 searches/min |
| arXiv | Works | No key exists |
| Hacker News | Works | No key exists |
| Europe PMC | Works | No key exists |
| Semantic Scholar | Works | Keys are no longer issued to third-party apps |
| Your repo's issues | Works for a **public** repo | Required for a **private** one |
| **OpenAlex** | **Cannot run** | Required — free and self-serve at openalex.org |

OpenAlex is the one source that needs a credential, and the only one worth going
to get: it matches on *meaning* rather than keywords, which is what a narrow
research domain needs. Everything else runs out of the box.

When you do use one, `poc-mas.yaml` holds only the *name* of the environment
variable to read it from (`sources.github.token_env: GITHUB_TOKEN`), never the
value. The values themselves are yours, not the repo's, so the simplest way to
set them is once per machine:

```
teletran configure          # prompts, hiding what you type
teletran configure --show   # what's set, where it came from, what's missing
```

That writes to a per-user file (`%APPDATA%\teletran` on Windows,
`~/.config/teletran` elsewhere), so one key serves every repo you watch and
rotating it is one edit rather than three. Nothing is echoed, so a key never
lands in shell history or a terminal buffer.

Credentials resolve in three layers, strongest first:

1. **A real environment variable** — CI and one-off overrides always win.
2. **`<repo>/.env`** — for when *this* repo genuinely needs a different token.
3. **The user config** — the normal home for a personal key.

Teletran only ever prints the *names* it loaded and which layer they came from,
never the values.

Two details that cost people time:

- A **private** repo's issues need a token with the full `repo` scope.
  `public_repo` is not enough, and GitHub answers 404 rather than 403 for a repo
  it can't see — so the failure looks like a missing repo, not a permissions
  problem.
- `TELETRAN_CONTACT_EMAIL` isn't a secret. Several scholarly APIs put requests
  carrying a contact address in a "polite pool": higher limits, and a warning
  email before any block. The cost is that the address appears in their logs.

## Run the Collector

```
teletran collect --path .
```

Fetches from every configured source -- GitHub, arXiv, your repo's issues,
Hacker News, Europe PMC, OpenAlex and Semantic Scholar -- then
dedupes mechanically against the ledger; logs every run to
`poc-results/collector.log` (including per-source failures, which don't abort
the cycle, and warnings from a source that degraded without failing -- a
server-side search timeout, say, where you saw only part of the field). This is what you'd put on a cron job / scheduled task / CI
schedule -- it needs no AI credentials at all.

Every run ends with a table of every source Teletran knows about, marked ready
(`+`), disabled (`-`), or unconfigured (`?`), so you can see what *wasn't*
searched as easily as what was:

```
Sources:
  + europepmc: biomedical literature: PubMed, PMC, bioRxiv and medRxiv
  - web: disabled in poc-mas.yaml -- Hacker News discussion
  ? openalex: no OPENALEX_API_KEY set -- the strongest source for a narrow
    research domain, where keyword search returns only generic work
```

## Stopping and tidying up

Abandoning a POC mid-flight is the expected outcome of a cheap experiment, not a
failure, so it's a first-class action:

```
abandon_poc(candidate_id, reason)
```

It removes the worktree and **keeps the branch** — the code may be worth
something later and a branch costs nothing. It refuses if the worktree holds
uncommitted changes, naming them, since that work exists nowhere else; commit
them onto the branch that survives, or pass `discard_uncommitted` to throw them
away. Re-greenlighting afterwards reattaches to the same branch.

Triage decisions (scoring, dismissing, greenlighting, rejecting) write to disk
but are not commit points, so call `commit_ledger` once at the end of a pass.
Without a scheduled Collector, decisions otherwise sit uncommitted until someone
switches branches and wonders what these changes are.

## Choosing venues

Where Teletran looks decides what it can find. A product whose field publishes in
journals sees little from GitHub and Hacker News; a developer-tooling product is
the reverse. Tune per source in `poc-mas.yaml`:

```yaml
sources:
  web:
    enabled: false        # Hacker News is noise for this product
  github:
    min_stars: 0          # a niche field has no 25-star repos
    recency_days: 365
    min_summary_chars: 1  # a repo with no description can't be scored
  europepmc:
    max_results: 10       # the first run backfills a whole window
```

Every run reports how many candidates arrived with no description at all.
Dropping them is opt-in and per source on purpose: a bare repo name can't be
scored, while a paper's title still carries meaning when its abstract is missing
— and OpenAlex has no abstract for roughly half its recent records.

`min_stars` deserves a note. GitHub's default asks for repos created recently
*and* already carrying 25 stars, which is right for a busy field and starves a
narrow one -- a chromosome-imaging tool published last month will never qualify.
Rather than lowering the bar for everyone, the source retries progressively
looser searches when the strict one comes back empty, and says which tier
answered. Set `min_stars: 0` to skip the strict tier entirely.

## One work, one candidate

Four paper venues can return the same work, so candidates carry normalised
identifiers — DOI, arXiv id, PMID — and dedup matches on a shared one before
falling back to the title. Matching is exact after normalisation, never
similarity: a wrong merge is unrecoverable in a way a missed one isn't.

A merge folds rather than discards. The entry id never changes (it's a filename,
a worktree path and part of a branch name), nor does the title (it's the fallback
dedup key). Only two things improve: an empty summary takes a later venue's
abstract, and the source URL upgrades to a DOI link. The other venue's sighting is
kept in `also_seen`, and `canonical` names the work independently of which venue
found it first.

For entries collected before this existed:

```
teletran reindex --path . --dry-run   # what would change
teletran reindex --path .             # fill them in
```

It works offline — every entry id encodes an identifier, and a stored URL is
often the DOI itself — and `collect` offers it only when it would actually change
something. Entries that already share an identifier are reported, never merged:
collapsing two existing entries would delete one, along with any score history or
POC attached to it.

## Connect an agent

```
teletran serve --path .
```

Runs the MCP server over stdio (local only -- see PRD §18). Point an
MCP-capable agent (e.g. Claude Code) at this command to drive the actual
loop: it reads `poc-mas://candidates/pending`, `poc-mas://ledger`,
`poc-mas://rubric`, and `poc-mas://config`/`context-docs` to reason, then
calls `submit_score`, `dismiss`, `greenlight`, `reject`,
`start_build_checkpoint`, `report_outcome`, `abandon_poc` and `commit_ledger` to
record what it decided and did. Candidates scored below `relevance_threshold` go to `poc-mas://watch-list`
instead of the ranked table. `greenlight` isolates the
POC in its own git worktree on a `poc/<id>-<slug>` branch (or a directory
copy if git isn't available) -- either way, the main working tree is never
disturbed.

Each candidate carries **provenance**: which source found it, the exact query,
its rank, and that source's own numbers (GitHub's stars, OpenAlex's relevance
score, whether GitHub had to relax its traction floor). These are kept raw and
never normalised — a star count and a cosine similarity measure different things
— and they never affect ranking. They exist so you can see what was mechanically
found separately from what the agent inferred. Candidates collected before this
existed say `provenance: unknown` rather than inventing an answer.

**Every reference a score cites is checked.** A repo path that doesn't exist, or
a URL the server answers 404 for, rejects the score outright. A reference that
*can't* be checked — no network, or a server refusing unauthenticated requests —
is recorded as `unverified` rather than rejected, because being offline shouldn't
teach an agent to cite nothing.

**Scoring is locked until you approve a Product Brief.** The agent first reads
`poc-mas://repo-profile` (a map of your repo), explores what it points at, asks
you about anything the repo doesn't make clear (`brief.interview`: `adaptive`,
`always` or `off`), and submits a draft with `submit_product_brief`. Review it via
`poc-mas://product-brief`, and tell the agent to approve it once you agree.
Approval writes the brief's search terms and exclusions into `poc-mas.yaml`
(keeping your comments) and commits the brief and that change together. If you
later approve a revised brief, scores made against the earlier one are flagged
`stale` in the ranked table and watch list, and `poc-mas://repo-profile` reports
how much the product has changed since the approved brief, so you can tell when a
refresh is worth it.

**Registering it with Claude Code**, from inside the repo Teletran is
watching:

```
claude mcp add teletran -- teletran serve --path .
```

Or, as a project-level `.mcp.json` (checked into the repo, so anyone opening
it in Claude Code gets it automatically):

```json
{
  "mcpServers": {
    "teletran": {
      "command": "teletran",
      "args": ["serve", "--path", "."]
    }
  }
}
```

Once connected, just ask the agent to check Teletran's pending candidates and
work through the ranked list -- it has the resources and tools to do the
rest.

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
| `exclusions` | Out-of-bounds areas. The Collector drops candidates whose title or description matches one (whole words, case-insensitive), and excludes them in source queries where the source's search syntax allows. |
| `relevance_threshold` | Minimum relevance (1-5, default 3) for a scored candidate to enter the ranked table; below it, the candidate goes to the watch list. |
| `brief.interview` | How the agent interviews you while drafting the Product Brief: `adaptive` (default; only about what the repo leaves unclear), `always`, or `off`. |

## Status

Phases 0-12 of the implementation plan are complete: data layer, the first
four Collector sources (GitHub, arXiv, repo issues, Hacker News), the MCP server, branch/build/resume machinery, a polish pass
(schema-version checking, this README), fixes from the first live trial, and
the Product Brief (repo profile, approval gate, relevance gate, grounded
scores, staleness and drift), and source hardening (GitHub's operator budget,
source warnings, `.env` loading), and research sources (Europe PMC, OpenAlex,
Semantic Scholar, a source registry and per-run source reporting), every source
retrying rather than losing a cycle to one slow response, and the triage tools
(`abandon_poc`, `commit_ledger`, thin-candidate reporting), candidate provenance
with verified citations, credentials stored per user, and identifier-based dedup.
