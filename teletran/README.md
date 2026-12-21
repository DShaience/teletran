# teletran

Teletran watches the field around your product (papers, repos, discussions),
decides which new ideas are worth trying, and tries them: it plans a small
experiment (a POC), builds it in a sandbox on its own branch, runs the checks the
plan fixed in advance, and writes up what happened. It runs unattended, on a local
model, as a multi-agent system.

```mermaid
flowchart LR
    src["Papers, repos,<br/>issues, discussion"] --> C["Collector<br/><i>no model</i>"]
    C --> R["Reviewer<br/>scores against the brief"]
    R --> IC["Investigator + Critic<br/>check the top of the ranking"]
    IC -->|objections| R
    IC --> S["Selector<br/><i>plain code</i>"]
    S --> P["Planner<br/>hypothesis + success checks"]
    P --> B

    subgraph sandbox["Docker sandbox, no network"]
        B["Builder"]
    end

    B -->|built| E["Evaluator<br/>runs the checks"]
    E -->|retry, with feedback| B
    E --> rep["report.md"]

    you(["You"]) -.->|approve| brief[/"Product Brief"/]
    brief -.-> R
    fetch["Fetcher container<br/>PyPI + trusted hosts"] -.->|packages, downloads| sandbox
    you -.->|approve anything else| fetch
    B -.->|a commit per step| branch[("POC branch<br/>the code")]
    rep --> ledger[("poc-results/ on the base branch<br/>ledger, plans, reports")]
```

Every role except the Collector and the Selector is an agent on a local model
(llama.cpp by default; each role can use its own). Solid arrows are the cycle;
dotted ones are what feeds it and where its output lands.

- **The Collector** searches the configured sources. It uses no model.
- **The Reviewer** dismisses or scores each new candidate against your Product
  Brief, on a fixed 1-5 rubric. Every reference a score cites is checked.
- **The Investigator and the Critic** check the top of the ranking: the
  Investigator verifies claims, the Critic objects, and the Reviewer re-scores
  what was challenged.
- **The Selector** is plain code: it takes the best-ranked candidates that clear
  `autonomy.build_threshold`, within the POC slots.
- **The Planner** writes the plan, including success checks as shell commands.
  Teletran refuses a check that can't fail.
- **The Builder** implements the plan in a Docker sandbox with no network, on a
  `poc/<id>-<slug>` branch in its own worktree.
- **The Evaluator** runs the plan's checks exactly as written and judges the real
  output and the diff. It can send the POC back to the Builder with feedback, or
  record the outcome: `completed-pass`, `completed-fail`, `inconclusive` or
  `killed-early`.

Everything Teletran learns lands in `poc-results/` on your base branch; the code
lives on the POC branches. Deleting every `poc/*` branch loses no knowledge.

## What it needs

- **Python 3.10+**.
- **A local model behind an OpenAI-compatible endpoint**: llama.cpp by default,
  with structured output and tool calling. Configured under `llm:` in
  `poc-mas.yaml`.
- **Docker**, for the Builder's sandbox. Without it, `teletran run` still collects,
  reviews, selects and plans, and skips building.
- **Git** in the repo you watch. Without it, a POC gets a plain directory copy
  instead of a branch.

## Install

Not yet published to PyPI. In the virtualenv for the repo you want Teletran to
watch:

```
pip install "E:\development\teletran\teletran"
```

Point that at wherever your Teletran checkout lives: it's the directory containing
`pyproject.toml`. From GitHub (the repo is private, so this needs access):

```
pip install "git+https://github.com/DShaience/teletran.git@main#subdirectory=teletran"
```

Either way you get a `teletran` command. Which repo it works on is always the
`--path` you pass it (default: the current directory), so one install can watch
several repos. For working on Teletran itself: `pip install -e ".[dev]"`.

## Quickstart

```
cd /path/to/the/repo/you/want/teletran/to/watch
teletran init --product-name "My Product"
teletran llm check                 # is the model there, and does it work?
teletran brief draft               # the Profiler reads the repo and interviews you
teletran brief approve             # once the draft says what your product is
teletran run                       # one full cycle; schedule this
teletran status                    # what happened
```

## The cycle

`teletran run` is one unattended cycle, and it's what a scheduler should call:

1. **Collect** new candidates from every configured source.
2. **Review** every pending candidate, and re-score any whose score is stale
   because the brief changed.
3. **Challenge** the top of the ranking (`review.critic_top_n`, default 5).
4. **Select** what to build (`autonomy.max_builds_per_cycle`, default 1), if a POC
   slot is free (`autonomy.max_active_pocs`, default 2).
5. **Plan** each greenlit candidate.
6. **Build and evaluate** every POC that is planned, interrupted, or waiting on a
   decided approval, and build again what the Evaluator sends back (up to
   `autonomy.max_eval_rounds`, default 2).
7. **Commit** the ledger on the base branch.

A run that stops halfway (a crash, a reboot, the model going away) resumes on the
next run: every Builder step is checkpointed. `teletran build` runs only step 6.

## What stays with you

**The Product Brief.** Nothing is scored until you approve one. `teletran brief
draft` runs the Profiler: it reads the repo, asks you about what the repo leaves
unclear (`brief.interview`: `adaptive`, `always` or `off`), and drafts what your
product does, how, where it's heading and what limits it. Away from a terminal?
`--questions-only` writes its questions to a file; answer them and run again with
`--answers that-file`. `teletran brief approve` writes the brief's search terms
into `poc-mas.yaml`. Approving a revised brief makes every earlier score stale, and
the next run re-scores them.

**Anything that reaches outside the sandbox**, except what's routine:

- Packages from PyPI install without asking, after a check that refuses a name
  that doesn't exist or is newer than `sandbox.min_package_age_days` (models
  invent plausible package names, and attackers register them).
- Downloads from `sandbox.fetch_domains` (Hugging Face, GitHub, Zenodo, figshare,
  arXiv) happen without asking.
- Anything else waits for you:

```
teletran approvals                     # what's waiting
teletran approve <id> --note "..."     # the next run performs it and resumes the POC
teletran deny <id> --reason "..."      # the next run resumes the POC with your reason
```

**Vetoes and overrides:**

```
teletran greenlight <id>               # build this, whatever the Selector would pick
teletran reject <id> --reason "..." [--days N]   # never, or not for N days
teletran abandon <id> --reason "..."   # stop a live POC; its branch is kept
teletran rebuild <id> --note "..."     # one fresh Builder round for a needs-attention POC
teletran revisit <id> --note "..."     # build a finished POC's plan again, from the base branch
teletran replan <id> --reason "..."    # a revised plan for a POC that hasn't started building
teletran pause / teletran resume       # the kill switch: runs stop after review
```

## Reading the results

- **`teletran status`** shows the brief, the ledger by status, the ranked table,
  and each live POC and its round.
- **`poc-results/<id>/report.md`** is the outcome. It lists:
  - each check's command, exit code and output;
  - any check the Evaluator judged weakened, and why;
  - the kill criteria, and every earlier round's feedback;
  - the budget used, the branch, and the package versions.
- **The POC branch** holds the code, one commit per Builder step. Read its diff
  before promoting anything: the Builder writes the code its checks run, so a
  check can pass without the idea working. The Evaluator looks for that, but
  can't rule it out.
- **`teletran trace <run-id>`** (or `last`) shows every model call, tool call and
  refusal in a run, in order; `--full` includes the prompts. Traces live in
  `poc-results/traces/` and are never committed.

## Safety

- **The sandbox:**
  - no network;
  - a read-only root, with all capabilities dropped and no privilege escalation;
  - memory, CPU and process limits, and a time limit on every command;
  - only the POC's worktree is writable.
- **Installs and downloads** happen outside the sandbox, in a container that has
  the network and sees no repo code. The sandbox sees both only read-only.
- **Git runs on your machine**, so the POC's `.git` is read-only in the sandbox,
  checked before every commit, and commits run with hooks off.
- **Secrets:** `poc-mas.yaml` names environment variables and never holds values.
  Teletran prints only the names it loaded.

## Credentials

**Teletran needs no API keys.** Every source works without one, except OpenAlex. A
credential only buys headroom, or access to something private:

| Source | Without a key | With one |
|---|---|---|
| GitHub repos | Works — 10 searches/min | 30 searches/min |
| arXiv, Hacker News, Europe PMC | Works | No key exists |
| Semantic Scholar | Works | Keys are no longer issued to third-party apps |
| Your repo's issues | Works for a **public** repo | Required for a **private** one |
| **OpenAlex** | **Cannot run** | Required — free and self-serve at openalex.org |

OpenAlex is the one worth getting: it matches on meaning rather than keywords,
which is what a narrow research domain needs.

```
teletran configure          # prompts, hiding what you type
teletran configure --show   # what's set, where it came from, what's missing
```

That writes to a per-user file (`%APPDATA%\teletran` on Windows,
`~/.config/teletran` elsewhere). Credentials resolve from a real environment
variable first, then `<repo>/.env`, then the user file. A private repo's issues
need a token with the full `repo` scope; GitHub answers 404 rather than 403 for a
repo it can't see.

## Where Teletran looks

`teletran collect` runs the Collector alone. Every run ends with a table of every
source, marked ready (`+`), disabled (`-`) or unconfigured (`?`), so you can see
what *wasn't* searched. Tune each source in `poc-mas.yaml`:

```yaml
sources:
  web:
    enabled: false        # Hacker News is noise for this product
  github:
    min_stars: 0          # a niche field has no 25-star repos
    recency_days: 365
  europepmc:
    max_results: 10       # the first run backfills a whole window
```

The same paper often arrives from several venues. Candidates carry normalised
identifiers (DOI, arXiv id, PMID), and dedup matches on a shared one before
falling back to the title. Matching is exact, never fuzzy, because a wrong merge
can't be undone. For entries collected before identifiers existed,
`teletran reindex` (with `--dry-run` first) fills them in offline.

## Config reference (`poc-mas.yaml`)

| Field | Meaning |
|---|---|
| `product_name`, `description`, `base_branch` | What this install watches, and where its commits land (default `main`). |
| `domain_tags`, `known_gaps`, `known_constraints`, `exclusions` | Written by approving a brief. `exclusions` drops matching candidates at collection. |
| `context_docs` | Documents the Profiler reads in full. |
| `relevance_threshold`, `rubric_weights` | The relevance gate (1-5, default 3) and the rubric's weights. |
| `sources.<name>` | Per-source tuning, and the *name* of a credential variable. |
| `llm` | `base_url`, `model`, `api_key_env`, `timeout_seconds`, and per-role `thinking`, `max_tokens`, `max_steps`. |
| `review` | `critic_rounds`, `critic_top_n`, `drill_down_per_candidate`. |
| `autonomy` | `enabled`, `build_threshold` (a weighted average, default 3.5), `max_builds_per_cycle`, `max_active_pocs`, `max_eval_rounds`. |
| `builder_budget_minutes` | The most a plan may budget for one Builder round (default 60). |
| `sandbox` | `image`, `memory`, `cpus`, `command_timeout_seconds` (checks run under it too), `packages` (`auto` or `ask`), `min_package_age_days`, `fetch_domains`, `max_download_mb`. |
| `brief.interview` | `adaptive` (default), `always` or `off`. |

## Status

Revision 2, the multi-agent system, is complete through Phase 13: every role
above runs on a local model, and the first POCs have been built and evaluated
end to end. Phase 14, evaluating the agents themselves, waits for enough recorded
outcomes to measure. Earlier revisions ran as an MCP server driven by an external
agent; that's gone. The design is in [`MultiPOCAgent.prd`](MultiPOCAgent.prd), and
the history in [`ImplementationPlan.prd`](ImplementationPlan.prd) and the
repository's `CHANGELOG.md`.
