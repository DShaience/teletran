# Changelog

Dates reflect when each change actually landed on `main` (the commit/merge
that introduced it, referenced in parentheses). Focused on the big blocks —
design docs and phase completions — not every individual commit. Newest
first.

## Unreleased (`MAS-refactor` branch)

- **`teletran revisit`.** The Evaluator's `revisit-later` now has a command behind
  it. A POC that ended inconclusive, completed-fail or killed-early is built again
  from the same plan, on a fresh branch from the base branch, with the full round
  count. The earlier attempt is kept: its branch, its report as
  `report.attempt<n>.md`, and a ledger record the new report lists. The Builder is
  told how the last attempt ended, and gets the person's note.

- **`teletran rebuild` and broken dependencies.** A person can send a
  needs-attention POC back for one fresh Builder round, on a new thread carrying
  their note and the Evaluator's last feedback. The round counts against
  `max_eval_rounds`. The Builder's prompt now covers broken components: prove a
  package imports, try at most two real fixes, never patch around it (seen live:
  symlinks into /deps), still write the parts that don't depend on it, and report
  the evidence.
  - A new round starts from what is committed: links and small uncommitted files
    a crashed round left behind are removed first, and the Builder is told. Seen
    live: round 3's stub `EmbedSeg/` package was still on disk and shadowed the
    installed one in round 4.
  - `list_dir` and `read_file` no longer fail on a link made in the sandbox; it is
    listed as a link and not followed.

- **MCP retired (Phase 13h).** `mcp_server/`, `teletran serve`, the `mcp`
  dependency and its one adapter test are gone, along with the views and the
  helper only its resources used. Every rule was already tested through ops. The
  package README is rewritten around `teletran run`: the cycle, what stays with a
  person, reading the results, and the sandbox. Demo met: a clean install
  ran a full cycle, collect through evaluate. It surfaced one bug: a symlink
  the Builder made in the sandbox failed the POC's commit on a Windows host.
  Symlinks are now left out of POC commits and reported.

- **The Evaluator and reports (Phase 13g; PRD §6, §12.4, §14.4).** A built POC now
  reaches an outcome. `teletran run` and `teletran build` build, evaluate, and build
  again what the Evaluator sends back.
  - Code runs each of the plan's checks in a fresh sandbox, exactly as written.
    The Evaluator sees the real output, the Builder's account and the branch's diff
    (the files the checks name first), and returns one schema-constrained verdict.
  - Ops holds the verdict to the checks: no `completed-pass` over a failed or
    weakened check, `killed-early` only with a kill criterion hit, `promote` only
    after a pass, `retry` only with feedback and a round left. A refused verdict
    gets one retry, then the POC goes `needs-attention`.
  - A retry sends the POC back to the Builder: a new round with a fresh context
    holding the feedback, up to `autonomy.max_eval_rounds`.
  - An outcome writes `report.md` (each check's command, exit code and output,
    weakened checks, kill criteria, earlier rounds, budget, versions), commits what
    the checks wrote to the POC branch, and removes the worktree. The branch stays.
  - The Planner and the Builder are told the sandbox's CPUs, memory and
    per-command limit. Seen live: a check on 20 full-size frames timed out every time.
  - `report_outcome`'s MCP tool is removed (13h retires MCP).

- **Sandbox, Builder and the orchestrator (Phase 13f; PRD §13-15).** `teletran run`
  now builds what it plans; `teletran build` advances POCs alone.
  - The Builder's commands run in a Docker container per build: no network,
    read-only root, only the worktree writable at `/work`, all capabilities
    dropped, memory, CPU and PID limits, a timeout per command. `.deps/`, `.data/`
    and `.git` are read-only inside it. `tests/sandbox` (`-m docker`) checks each
    claim against a real engine.
  - Packages install without asking, after a PyPI check that refuses a name that
    doesn't exist or first appeared under `min_package_age_days` ago, in a
    separate container that has the network and sees only `.deps/`. Torch comes
    from the CPU index. Downloads from `fetch_domains` happen without asking;
    anything else waits for `teletran approve` / `deny` (`teletran approvals`
    lists them).
  - LangGraph owns execution state: a SQLite checkpoint after every model call
    and every tool batch, so a stopped build resumes at its last step;
    `interrupt()` is the approval queue. Step, time and repeated-call limits are
    enforced. The orchestrator commits each changed step to the POC branch, with
    hooks off and the worktree's `.git` link checked first.
  - `teletran replan <id> --reason` writes `plan.v<n>.yaml`. The Planner is now
    told to measure quality against ground truth when the repo has it.
  - Retired: `state.py`, `run-state.json`, `start_build_checkpoint` (and its MCP
    tool), and the unused `tech_stack` and `reviewers` config fields.
  - Live on the T4C clone: 30 Builder steps, five commits on the POC branch, and
    a pause for model weights, after fixing a Hugging Face CDN redirect the
    allow-list didn't cover.

- **Selector, Planner and the new statuses (Phase 13e; PRD §8, §12.3).** After the
  challenge, `teletran run` selects and plans.
  - The Selector is code: `scored`, not stale, not in cooldown, and a weighted
    *average* at or above `autonomy.build_threshold` (3.5 on the 1-5 scale), taken
    in ranked order within `max_builds_per_cycle` (1) and `max_active_pocs` (2).
    Every POC holding a worktree takes a slot, `needs-attention` included.
  - The Planner, a read-only tool loop over the POC's worktree, stores
    `poc-results/<id>/plan.yaml` through `submit_plan`. Ops refuses a check whose
    exit code can't mean what it says (`||`, `;`, pipes, `&`, commands that can't
    fail) and a dependency that isn't a PyPI name, listing every problem at once.
    Plans are never overwritten; a revision is `plan.v<n>.yaml` with its reason.
  - Statuses `planned` and `awaiting-approval`; `plan_path` replaces `prd_path`;
    schema 4 → 5, and every save writes the current version. `POCRecord`, never
    written, is gone.
  - `teletran greenlight`, `reject --reason [--days N]`, `abandon`, `pause`,
    `resume`; `status` shows autonomy, slots and live POCs. Greenlighting a live
    POC is now refused. `.teletran/` ignores itself, so worktrees don't show in the
    host repo's `git status`.
  - Live on the T4C clone: cellseg_models (average 4.00) selected and planned in
    10 tool calls. The plan's check is runnable but weak: a cell-count comparison
    with the current pipeline rather than accuracy against masks.

- **The Investigator and the Critic (Phase 13d′, part 2; PRD §9.3).** After
  review, the top of the ranking is challenged before anything can be selected.
  - The Investigator, a read-only tool loop, checks each top candidate's claims
    with `fetch_page`, `repo_file` and `search`. A confirmed claim must cite a page
    it fetched, and one confirmed on an independent source counts as corroboration.
    It turns the methods a wrapper builds on into drill-down candidates: one level
    deep, at most three each, and only from URLs a tool returned.
  - `fetch_page` refuses non-http(s) URLs and any hop, redirects included, to a
    private, loopback or link-local address, so a link in a README can't reach the
    local model server or a cloud metadata endpoint.
  - The Critic sees the top candidates and the dismissals together and returns
    typed objections. Each must quote facts it was shown; ops drops one that
    doesn't. `review.critic_rounds` (default 1, or `teletran run --critic-rounds`)
    bounds the Critic ⇄ Investigator loop, which ends early when a round has no
    significant objection or asks for no evidence.
  - Only the Reviewer scores: it reopens each candidate objected to, answers every
    objection, and decides again. Each objection keeps its outcome and the
    standing before and after.
  - Four live runs on the T4C clone shaped it. The Critic's best catch: Tui's score
    claimed a learned mitosis detector, but the Investigator had read its code and
    found geometric rules (16.5 → 12.0). Fixed along the way:
    - `fetch_page` failed on every gzip page.
    - A repo's own README was marked an independent source.
    - Drill-down added a paper's own repo as a method it "builds on".
    - The Critic ran out of tokens while reasoning (budget 6000 → 16000).
    - Two investigations browsed past their step limit and lost their findings; a
      tool loop's last call can now only finish.
    - Read dismissals, the Critic used "no code" dismissals as precedent to argue
      for more of them. Dismissals now need a `dismiss_category`, and none is "no
      code"; the rescore put the wrongly dismissed paper back.
- **Evidence before scores (Phase 13d′, part 1).** The first live run's top three
  were zero-star repos the owner dismissed on sight: a portfolio piece ("integration,
  not independent authorship"), a Kaggle archive ("not runnable by third parties"),
  and a one-day code dump that wraps the tracker the product already uses. The
  Reviewer had seen one-line descriptions. Now:
  - `collector/evidence.py` gathers, without a model, each candidate's repo facts
    (traction, activity, notebook share, top-level files, README, dependencies; for
    a paper, the code it links to) and whether a paper is peer-reviewed.
  - The Reviewer classifies `kind`, `underlying_methods` and `evidence_level`, and
    ops caps impact and feasibility by what the evidence supports (PRD §9.2),
    recording each cap on the score. Peer review alone is not corroboration.
  - The GitHub source never drops its star floor; it widens the window instead.
  - Both GitHub sources default to `GITHUB_TOKEN`. A loaded token used to be
    ignored unless the config named it, so runs searched at a third of the rate.
  - `TELETRAN_CONTACT_EMAIL` is gone: nothing read it.
- **Tests cut from 362 to 271, kept by necessity rather than coverage.** A test now
  earns its place by protecting a rule of ours, a bug that happened, an API quirk we
  encoded, or a security boundary (ImplementationPlan §4). Removed: tests of library
  behaviour (YAML and pydantic round trips, dotenv, typer output), trivial plumbing,
  the retired checkpoint mechanism, MCP formatting, and the same rule tested in up to
  seven places through the MCP adapter. Each remaining rule is one table-driven test
  called through ops, in folders by contract (`core`, `rules`, `collector`,
  `agents`) rather than by the phase that added it. `tests/live/` holds two
  `-m llm` checks against the real model, skipped by default. Coverage went from 86%
  to 80%; every line no longer reached is MCP-only, retired, or a pass-through.
  - Writing one test per rule found a bug: with a shell variable overriding a
    `.env` value, `load_credentials` still reported the name as loaded from
    "repo .env". It now reports only what it actually loaded, and tells its own
    earlier loads from a real environment variable by the value.
- **Phase 13c — the Reviewer, `teletran run` and `teletran status`.** `run`
  collects, then reviews every pending candidate and every score that predates
  the current brief, unattended, and commits the ledger once at the end. Each
  review is one schema-constrained call whose analysis field comes before the
  numbers, because with thinking off that field is the only reasoning the model
  does. The result goes through ops; a refusal, such as a citation that doesn't
  resolve, is shown to the model once, and a second refusal leaves the candidate
  pending for the next run. Re-scores don't offer dismissal, since ops allows
  dismissal only from pending. Candidate text is fenced and labelled untrusted.
  `status` shows the brief, the ledger by status and the ranked table.
  LangGraph is deferred to 13f: collect → review is a straight line whose resume
  point is the ledger, so a graph would add nothing yet.
  - Smoke run on a shallow copy of the T4C clone: 21 fetched, 14 new, 8 reviewed in
    2 min 11 s with no failures (4 dismissed with sensible reasons, 3 scored, 1
    watched). The top pick, a lineage tracker with expert-correctable divisions,
    was matched to the repo's own "heuristic false-mitosis filter" gap. The run
    also showed model calls weren't tagged with their candidate, so
    `trace --candidate` missed them; fixed.
- **Phase 13d — the Profiler, and `teletran trace`.** `teletran brief draft`
  runs the first agent: a bounded tool loop over read-only repo tools (`list_dir`,
  `read_file`, `search`, all held inside the repo, with `.git` and secrets files
  refused), `ask_human` for a terminal interview per `brief.interview`, and
  `submit_brief`, which goes through ops and is refused if it cites a source the
  Profiler never opened. Interview answers are recorded verbatim. `brief show`
  and `brief approve` complete the gate. The tool loop, which the Builder will
  reuse, caps steps, nudges a model that answers in prose, warns on three
  identical calls in a row and near the context or step limit, and holds every
  note until the tool results are in, because a message wedged between a tool
  call and its result breaks the chat template. `teletran trace` prints a run as a
  timeline, or with `--full`, every prompt, reasoning trace and tool result.
  - First live run, on a local clone of the T4C aneuploidy repo with no
    interview: 13 steps in 2 min 42 s, 10 files read, peak context 38k of 64k
    tokens, and a draft naming the actual stack (Cellpose-SAM, Trackastra, AWS
    Batch on A10G) and the repo's own open problems. Its exclusions were too broad
    ("deep learning for medical imaging" would have filtered out the most
    relevant work), so the prompt now explains that exclusions are a hard filter.
- **Phase 13b — the LLM client and run traces.** `llm/client.py` calls any
  OpenAI-compatible endpoint with `httpx` directly, so the traced request is the
  request sent. It sends a Pydantic model's schema as `response_format` and
  validates the reply against the same model, retrying once with the validation
  error; sets thinking per role; retries transient failures, including the empty
  body a llama.cpp router returns while loading; and turns a reply that thinking
  cut off at `max_tokens` into an error naming the setting to change. `trace.py`
  writes one JSONL file per run under `poc-results/traces/`, gitignored from
  inside its own directory so `commit_ledger` can never stage it. Config gains an
  `llm:` section with per-role overrides; configs without one load unchanged.
  `teletran llm check` verifies the model, structured output and tool calling.
  Against the reference server, all three passed; a first call after idle took
  39 s while the router reloaded the model.
- **Phase 13a — the operations layer.** Every rule the MCP tools enforced (the
  brief gate, the 1–5 scale, the relevance gate, reference checks, scoreable
  statuses, id validation, the base-branch commit guard) now lives in `ops.py` as
  plain functions that return typed results and raise `OpsError` with a message fit
  to show a model. The read side moved the same way into `views.py`. The MCP tools
  and resources are now adapters of a few lines each, kept until Phase 13h so
  revision-1 clients keep working. Behaviour is unchanged: the existing 321 tests
  pass, with one monkeypatch retargeted, and `test_ops.py` adds 12 tests that call
  ops directly.
- **PRD revision 2: a multi-agent system on a local model replaces MCP.**
  Teletran stops being a server an external agent drives and becomes the agent
  system itself, with Profiler, Scout, Reviewer, Planner, Builder and Evaluator
  roles running on a local model through any OpenAI-compatible endpoint
  (llama.cpp by default). Four trial rounds showed the costs of revision 1:
  nothing happened unattended past collection, and `report_outcome` never ran
  once; a wrong score couldn't be traced, because prompts and reasoning lived in
  a third-party client; and guardrails were advisory, because Teletran had no
  control over the agent's process.
  - *Pattern:* a code-driven state machine over the ledger, with specialist
    agents and LangGraph routing on `status`. Group chat and LLM-supervisor
    designs were considered and rejected for a small local model.
  - *No per-candidate human gate.* Deterministic selection, throughput caps,
    enforced budgets and a kill switch replace it. The Product Brief stays a
    human gate.
  - *Two kinds of state, two owners:* the ledger stays the committed domain
    record; LangGraph's checkpointer holds execution state only and replaces
    `run-state.json`, its `interrupt()` is the approval queue, and its state
    history is replay.
  - *An enforced sandbox:* the Builder runs in Docker with no network, a
    read-only root and only its worktree mounted, and has no git tool. Verified on
    the reference machine. Packages and downloads from listed hosts come through a
    second container that has a network but can't see the repo, so routine
    installs need no approval; anything else asks.
  - *Observability as a requirement:* every prompt, response, reasoning trace and
    tool call goes to a JSONL trace per run.
  - Verified against the reference backend (Gemma 4 26B-A4B on llama.cpp):
    schema-constrained output and tool calling both work, and thinking has to be
    budgeted in `max_tokens`. With 400 tokens it consumed the whole budget and
    returned nothing.
  - The implementation plan sequences the migration as Phase 13a–h, Reviewer
    first and Builder last, with agent evaluation (G-Eval/DeepEval) deferred to
    Phase 14 until traces show what to measure.
  - Backlog: the two MCP documentation items are removed; `mcp-*` items are
    renamed `agents-*` and updated; second-opinion scoring's "runs unattended"
    trigger is recorded as fired.

## 2026-09-20

- **Phase 12 — one work, one candidate.** Four paper venues can return the same
  study, and titles diverge between them: retitled preprints, subtitles present in
  one record and not another, bracketed translations, LaTeX against Unicode. So
  candidates now carry normalised identifiers — DOI, arXiv id, PMID — and dedup
  joins on a shared one before falling back to the title it used before.
  Normalisation is the whole game: four spellings of a DOI reduce to one, and
  `v1`/`v3` of a preprint reduce to one work rather than re-triaging every
  revision. Matching is exact equality, never similarity, because a wrong merge is
  unrecoverable in a way a missed one isn't.
  - *A merge folds rather than discards.* Identity is frozen — the id is a
    filename, a worktree path and part of a branch name, and the title is the
    fallback dedup key — while two things improve narrowly: an empty summary takes
    a later venue's abstract, and a preprint URL upgrades to a DOI link. The other
    venue's sighting is kept in `also_seen`, where a duplicate previously vanished
    into a counter, and `canonical` names the work independently of which venue
    found it first.
  - *`teletran reindex`* fills identifiers into older entries offline — every id
    encodes one, and a stored URL is frequently the DOI itself. `collect` offers it
    only when it would change something, so a ledger of GitHub and Hacker News
    entries doesn't nag about DOIs they will never have. Entries that already share
    an identifier are reported and never merged: collapsing two existing entries
    means deleting one, along with any score history or POC attached to it.
  - Schema 3 → 4. The bump isn't because new files break old readers — unknown
    fields are ignored — but the reverse: an old reader would drop them on rewrite
    and lose data silently.
  - **Recorded rather than buried: the identifier join has not fired once in live
    use.** Two runs of 46 candidates each; every repeat was caught by entry id (45)
    or title (2), none by an identifier. The premise that one paper occupies four
    ledger rows was inferred from an earlier run and never measured. Measured, the
    venues return near-disjoint sets — four different ranking functions over partly
    different corpora, a dozen results each — and repeats were already handled,
    because a source mints the same id for the same work every time. The claim that
    dedup was "the actual token problem" was wrong; the real cost is the volume of
    *distinct* candidates, which this doesn't touch. Kept as cheap insurance for
    the cross-venue case and for canonical naming, with the justification corrected
    rather than retold. (`44d015c`)

## 2026-09-19 (Phase 11)

- **Credentials belong to you, not to the repo.** Two kinds of configuration had
  been conflated: what to watch (tags, exclusions, the brief — per repo, and
  rightly committed) and how to reach the APIs (per person, per machine). Anyone
  watching three repos from one install was copying the same token three times,
  rotating it in three places, and keeping three secret files that only a
  `.gitignore` rule stood between and disclosure.
  - Credentials now resolve strongest-first: **a real environment variable**, then
    **the repo's `.env`**, then **a per-user config**. CI and one-off exports
    still win; a repo can still override when it genuinely needs a different
    token; and the normal case — one personal key, every repo — is finally the
    easy one.
  - **`teletran configure`** prompts for what isn't set, hiding what you type so a
    key never lands in shell history or a terminal buffer, and writes owner-only
    where the platform honours that. It prints the file's path afterwards
    precisely because Windows largely doesn't honour it: someone who cares can
    lock the file down, and someone who doesn't should at least know where it is.
  - **`teletran configure --show`** lists what is set, which layer it came from,
    and what each unset credential would buy. That is the discoverability we
    decided on when paid vendors were made opt-in, applied at the moment it's
    relevant rather than buried in a README.
  - **No credential is ever required**, and a test now asserts that exactly one
    source can be blocked by a missing one — so a second would take a deliberate
    decision rather than arriving quietly. That property is what keeps Teletran
    installable and usable in a single sitting. (`3775c04`)

## 2026-09-19 (later still)

- **Phase 10 — provenance, and citations that are checked.** The live trial's
  highest-severity finding was that nothing in the ledger separated what the
  Collector mechanically found from what the driving agent inferred: the ranked
  table looked identical whether it reflected careful analysis or an agent
  producing plausible numbers in four seconds. That undermines the Gate, which is
  the human review the rest of the architecture rests on.
  - *Provenance.* Each candidate now records which source found it, the exact
    query, its rank in that source's results, and the source's own numbers —
    GitHub's stars and whether the traction floor had to be relaxed, OpenAlex's
    relevance score, Semantic Scholar's admission that rank is the only signal it
    gives, arXiv's that its order is recency rather than relevance. Signals stay
    **raw and per-source**: a star count and a cosine similarity measure different
    things, and flattening them into one number would invent a comparability that
    doesn't exist. None of it affects ranking — the moment Teletran sorts on its
    own signal, Teletran has an opinion, and it is supposed to have none. Entries
    collected earlier report provenance *unknown* rather than being backfilled
    from a query that no longer exists.
  - *Citations are verified, and this half has teeth.* A cited repo path that
    doesn't exist, or a URL the server answers 404 for, **rejects the score**. A
    fabricated citation is precisely the failure the finding is about, and it is
    checkable without a model. The distinction that matters is between "this isn't
    there" and "we couldn't check": a 404 is evidence, a DNS failure on a train is
    not, so an unreachable URL is recorded `unverified` rather than failing —
    otherwise being offline would teach agents to cite nothing.
  - *`scored_by`*, self-reported and labelled as such. Teletran cannot know who
    called the tool, but "eight scores, one session, forty seconds" tells a human
    something real.
  - Schema 3. Versions 1 and 2 load unchanged.
  - Verified live across five sources, including OpenAlex returning a 0.91
    relevance score and GitHub recording that it had to drop its star floor to
    find anything at all. (`9ed8ef9`)

## 2026-09-19 (later)

- **Phase 9 — triage tools.** Three gaps the live trial found, all on the path
  the next round has to walk.
  - *Nothing reversed a greenlight.* Once a POC was isolated, its worktree and
    branch existed and its ledger entry stayed `greenlit` forever unless a human
    ran `git worktree remove` by hand, outside any tool Teletran exposes — flagged
    in the very first trial read as "likely to come up often once real POCs get
    abandoned". `abandon_poc` removes the worktree and **keeps the branch**, since
    the code may be worth something later and a branch costs nothing. It refuses
    while uncommitted changes sit in the worktree, naming them: that work exists
    nowhere else, and the surviving branch is exactly where it should go first.
    A workspace copy always needs the explicit discard, having no branch behind
    it. `create_poc_branch` is now idempotent, so re-greenlighting reattaches
    instead of failing on "already exists".
  - *Triage decisions stayed uncommitted.* Scoring, dismissing, greenlighting and
    rejecting write ledger files but are not commit points (PRD §13.1), so without
    a scheduled Collector a session's decisions sat on disk until someone switched
    branches and wondered what the changes were. `commit_ledger` commits a pass
    once, at its end, through the same base-branch guard as every other commit
    point. The reminder appears in the triage tools' own replies rather than in
    the ranked table: that resource is a JSON array, and wrapping it in an object
    would break the driving agent mid-trial.
  - *Candidates with nothing to read.* Every run now reports how many arrived with
    no description. Dropping them takes an explicit per-source
    `min_summary_chars`, and per-source is the point — a GitHub repo with no
    description can't be scored at all, while a paper's title carries meaning even
    when its abstract is missing, and OpenAlex has no abstract for roughly half
    its recent records. Off by default, because a brand-new project with no
    description yet is exactly the early work Teletran exists to catch.
- **Two gaps moved out of conversation and into the backlog**: the PRD's unbuilt
  promises (`max_pocs_to_greenlight`, `auto_mode`, the reject cooldown, the
  per-POC PRD, plus `tech_stack` and `reviewers` read by nothing), each needing
  "build it or delete the promise" rather than a schedule; and the agreed design
  for candidate provenance, with second-opinion sampling deliberately deferred
  and its revival triggers written down.
- **Correction:** arXiv's `ANDNOT` was described here and in the plan as never
  live-verified, and I claimed during this session that exclusions weren't
  reaching arXiv at all. Both wrong: excluding a word present in every hit empties
  the result set, and excluding an unrelated word changes nothing. The fallback
  stays regardless, because an empty result is ambiguous. (`66f1a04`)

## 2026-09-19

- **Phase 8c — retry coverage. Correction to yesterday's entry: the retry item
  was not closed.** Phase 8b
  said every source had gained pacing and one retry. Four of seven had. arXiv,
  Hacker News and `repo_issues` were never migrated and still called `httpx`
  directly with a bare timeout — arXiv being the source that timed out in all
  three live trial rounds, so the one that most needed the retry was the one that
  didn't get it. All three now use the shared layer, and arXiv gets the
  three-second pacing its terms of use ask for outside its own fallback.
- **A test that stops it drifting again.** Every network source is now checked,
  parametrised, for two things: a timeout is retried rather than losing the
  cycle, and the retry is reported as a warning. A new source will fail these
  until it uses the shared layer.
- **`repo_issues` explains its 404 instead of repeating GitHub's.** GitHub answers
  404 rather than 403 for a repo it can't see, so an authentication problem reads
  as a typo; the trial hit this every round. The message names the repo, says it
  may be private, mentions `token_env` only when none is configured, and states
  the trap outright: a private repo's issues need a token with the full `repo`
  scope, and `public_repo` is not enough. (`aea651d`)

## 2026-09-18 (later)

- **Phase 8b — research sources.** The beta tester's candidates had been
  "generically on-topic" for three rounds, and after the Phase 8a fix they were
  still zero. Two causes, neither of them the 422.
  - *Wrong venues.* A biomedical imaging product's field publishes in PubMed and
    the preprint servers; Teletran was searching GitHub, arXiv and Hacker News.
    Three sources now cover that ground. **Europe PMC** needs no key at all and
    aggregates PubMed, PMC, bioRxiv and medRxiv, returning full abstracts, so
    candidates arrive with real text to score rather than a bare title.
    **OpenAlex** matches on *meaning* rather than keywords across 250M+ works —
    the one source that needs a credential, free and self-serve, and the one
    worth going to get for a narrow domain. **Semantic Scholar** runs
    unauthenticated by design, since keys are no longer issued to third-party
    apps, and takes results in relevance order: sorting by date surfaced case
    reports published that morning and lost abstracts for 8 of 20 results, while
    relevance order surfaced the field's actual foundation models.
  - *A starvation filter.* The GitHub source demanded a repo be created in the
    last 180 days **and** already have 25+ stars. That is a fine guess for a busy
    field and fatal for a narrow one, where a tool published last month will
    never qualify — verified live: the strict search returns 0 for the tester's
    tags, dropping the star floor returns 5 on-topic repos. The source now walks
    progressively looser searches and stops at the first that finds anything,
    relaxing only when the strict one comes back empty, and reporting which tier
    answered so the human scoring the results knows they are newer and less
    established than usual.
  - Measured end to end with the tester's own domain tags: **0 candidates before,
    85 after**, across five sources, 71 of them carrying a full abstract.
- **Every run says where it looked.** A registry replaces the hardcoded source
  list, and reports every venue Teletran knows about as ready, disabled, or
  unconfigured — an unconfigured one saying what configuring it would add. It
  appears both in the `collect` output and as a new `poc-mas://sources` resource,
  because an agent that can't tell "this field produced nothing" from "this field
  was never searched" will score whatever is in front of it as though it were the
  whole field. Sources are now tunable per product: `enabled`, `min_stars`,
  `recency_days`, `max_results`.
- **Shared HTTP for every source.** One place for per-host pacing (arXiv wants one
  request per three seconds, OpenAlex's semantic search one per second) and one
  retry with backoff that honours `Retry-After` from a header or a JSON body,
  while never retrying a 4xx that means we asked wrongly. A retry that happens is
  reported, because a run that limped is not a clean one. It earned itself on its
  first live outing by recovering an OpenAlex 504. This closes the retry item that
  arXiv's timeouts had earned in every trial round.
- **Working documents are now gitignored**, not merely kept untracked by hand.
  (`5977c81`)

## 2026-09-18

- **Phase 8a — source hardening.** The second live trial found the GitHub source
  returning nothing at all once a real Product Brief was approved. Root cause:
  GitHub allows five `AND`/`OR`/`NOT` operators per query in total, and Teletran
  capped tag `OR`s and exclusion `NOT`s as two independent lists. Three tags plus
  five exclusions is seven operators, so the search 422'd and the source went
  silent exactly when the brief was specific enough to be useful. Tags now claim
  operators first and exclusions take what is left, which costs nothing: the
  Collector filters every excluded term out of the results afterwards regardless,
  so a query negative only ever saved result slots. The obvious shortcut —
  `-"phrase"` instead of `NOT "phrase"` — is ruled out and tested against,
  because GitHub answers 200 and matches nothing, failing silently where the 422
  at least announced itself. Also honours the documented 256-character limit on
  query text, trimming exclusions before tags and never below one tag. Verified
  against the live API: the exact shape that produced three errors and zero
  candidates in the trial now returns thirty candidates and no errors.
- **Sources can report degrading without failing.** A source may now record
  warnings that the collection cycle drains, logs and surfaces, separately from
  the errors that kill a source for a run. First user: GitHub's
  `incomplete_results`, which means the search timed out server-side and the run
  saw only part of the field — previously indistinguishable from a quiet week.
- **`.env` support.** `poc-mas.yaml` still holds only the *name* of an
  environment variable, never a value, but the values no longer have to be
  exported by hand in every terminal: Teletran reads `<repo_root>/.env` on
  `collect` and `serve`. A variable already set in the real environment wins, so
  a one-off export or a CI secret beats a stale checked-out file, and only the
  names a file supplied are ever echoed or logged. `teletran init` now adds
  `.env` to the repo's `.gitignore` and writes a `.env.example`, closing a PRD
  §18 gap where init was specified to do this and never did.
- **Documentation.** The root README no longer claims the project is pre-code.
  The package README gains a Credentials section, including the two things that
  actually bite: private-repo issues need a token with the full `repo` scope
  rather than `public_repo`, and GitHub answers 404 rather than 403 for a repo it
  can't see. The implementation plan records the agreed sourcing direction for
  the next phase — agent-proposed candidates with provenance, OpenAlex, Europe
  PMC, Semantic Scholar unauthenticated, arXiv category feeds, a brief that
  proposes its own sources, and a per-run table of which sources were used and
  which supported ones aren't configured. (`db11bbf`)

## 2026-09-14

- **Phase 7 — the Product Brief.** Scores are now grounded in an understanding
  of the product that a human has approved. Before, each scoring session
  inferred what the product was, and nobody reviewed that inference.
  - *Repo profile.* `poc-mas://repo-profile` gives the agent a map of the repo
    without calling a model: tracked files, languages, manifests, docs and
    recent activity. It never includes file contents, and it leaves out
    Teletran's own bookkeeping.
  - *Brief and gate.* The agent drafts a structured Product Brief
    (`submit_product_brief`), asking the human about anything the repo leaves
    unclear. `submit_score` refuses until the human approves the brief.
    Approval writes the brief's `domain_tags`, `exclusions`, `known_gaps` and
    `known_constraints` into `poc-mas.yaml`, keeping its comments, and commits
    the brief and the config change together. This adds `ruamel.yaml` as a
    dependency.
  - *Grounded scores.* Every score now requires `product_fit`,
    `impact_for_product` and `references`, and records which brief version it
    was made against. Scoring can no longer overwrite a greenlit or rejected
    entry.
  - *Relevance gate and triage.* A candidate scored below
    `relevance_threshold` (default 3) goes to `poc-mas://watch-list` instead of
    the ranked table, so high feasibility can no longer carry an irrelevant
    candidate up the table. `dismiss(id, reason)` records candidates set aside
    without scoring.
  - *Exclusions.* The Collector now uses `exclusions`, both in each source's
    query and as a filter on the results. We checked each source's query
    syntax against its live API:
    - GitHub's `NOT` works.
    - HN silently returns nothing for quoted negative phrases, so only single
      words are sent.
    - arXiv's `ANDNOT` couldn't be checked because the API kept rate-limiting
      us. If a query with exclusions returns nothing, it retries once without
      them.
  - *Staleness and drift.* Scores made against an earlier brief are flagged
    stale. The repo profile reports product commits since the approved brief,
    which shows when the brief needs a refresh.
  - `schema_version` is now 2. Version-1 files still load (`a490223`).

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
