"""The Teletran CLI (PRD §20): `teletran run` is the cycle; the rest set it up, steer
it, and show what it did."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import typer

from .collector.run import run_collection_cycle
from .config import DEFAULT_CONFIG_FILENAME, ProductConfig, load_config, save_config
from .collector.registry import CREDENTIALS
from .env import (
    ensure_env_ignored,
    load_credentials,
    user_config_path,
    write_env_example,
    write_user_credential,
)
from .ledger import ledger_dir, list_entries
from . import reindex as reindex_module

app = typer.Typer(help="Teletran -- a POC-capable multi-agent system.")


@app.command()
def init(
    path: Path = typer.Option(Path("."), "--path", help="Repo root to scaffold Teletran into."),
    product_name: str = typer.Option(..., "--product-name", help="Name of the product Teletran will watch."),
) -> None:
    """Scaffold poc-mas.yaml, poc-results/, and the ledger directory."""
    repo_root = path.resolve()
    repo_root.mkdir(parents=True, exist_ok=True)
    config_path = repo_root / DEFAULT_CONFIG_FILENAME

    if config_path.exists():
        typer.echo(f"{config_path} already exists -- leaving it untouched.")
    else:
        config = ProductConfig(product_name=product_name)
        save_config(config, config_path)
        typer.echo(f"Created {config_path}")

    ledger_directory = ledger_dir(repo_root)
    ledger_directory.mkdir(parents=True, exist_ok=True)
    keep_file = ledger_directory / ".gitkeep"
    if not keep_file.exists():
        keep_file.touch()

    if ensure_env_ignored(repo_root):
        typer.echo("Added .env to .gitignore")
    if write_env_example(repo_root):
        typer.echo("Created .env.example -- copy it to .env and fill in any API keys")

    collector_log = repo_root / "poc-results" / "collector.log"
    collector_log.parent.mkdir(parents=True, exist_ok=True)
    if not collector_log.exists():
        collector_log.touch()

    typer.echo(f"Teletran scaffolded at {repo_root}")


@app.command()
def collect(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Run one Collector cycle: fetch candidates from configured sources and update the ledger."""
    repo_root = path.resolve()
    config_path = repo_root / DEFAULT_CONFIG_FILENAME
    if not config_path.exists():
        typer.echo(f"No {DEFAULT_CONFIG_FILENAME} found at {repo_root} -- run 'teletran init' first.")
        raise typer.Exit(code=1)

    origins = load_credentials(repo_root)
    if origins:
        # Names and sources only. A value must never reach a terminal, a log, or an
        # agent's context.
        loaded = ", ".join(f"{name} ({where})" for name, where in sorted(origins.items()))
        typer.echo(f"Loaded {len(origins)} credential(s): {loaded}")

    config = load_config(config_path)
    result = run_collection_cycle(repo_root, config)
    typer.echo(
        f"Collected: fetched={result.fetched} new={result.new} "
        f"duplicates={result.duplicates} skipped={result.skipped} "
        f"excluded={result.excluded} thin={result.thin} "
        f"errors={len(result.errors)} warnings={len(result.warnings)}"
    )
    if result.no_summary:
        typer.echo(
            f"  i {result.no_summary} candidate(s) arrived with no description. Set "
            "sources.<name>.min_summary_chars to drop them."
        )
    for error in result.errors:
        typer.echo(f"  ! {error}")
    for warning in result.warnings:
        typer.echo(f"  ~ {warning}")

    if result.source_status:
        typer.echo("")
        typer.echo("Sources:")
        for status in result.source_status:
            typer.echo(status.line())

    # Offered, never run: reindex rewrites many ledger files, which belongs in a
    # deliberate commit. Silent when it would change nothing, so a ledger of GitHub and
    # Hacker News entries -- which will never have a DOI -- doesn't nag forever.
    pending_reindex = reindex_module.plan(repo_root)
    if pending_reindex:
        typer.echo("")
        typer.echo(
            f"  i {len(pending_reindex)} ledger entry(s) could gain identifiers "
            "(arXiv ids, PMIDs, DOIs already in their stored URLs)."
        )
        typer.echo(
            "    Identifiers let the same paper from several venues collapse into one "
            "candidate. Run `teletran reindex --path .` to fill them in."
        )


@app.command()
def reindex(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
    dry_run: bool = typer.Option(False, "--dry-run", help="List what would change, and stop."),
) -> None:
    """Fill in identifiers for entries collected before Teletran recorded them.

    Offline: every source encodes an identifier in the id it mints, and a stored source
    URL is frequently the DOI itself, so most of an old ledger can be joined without a
    single request. Identifiers are what let the same paper arriving from four venues
    collapse into one candidate instead of four.
    """
    repo_root = path.resolve()
    changes = reindex_module.plan(repo_root)

    if not changes:
        typer.echo("Nothing to do: no ledger entry can gain an identifier offline.")
    elif dry_run:
        typer.echo(f"{len(changes)} entry(s) would gain identifiers:")
        for change in changes:
            typer.echo(change.line())
        typer.echo("")
        typer.echo("Run without --dry-run to write them.")
    else:
        written = reindex_module.apply(repo_root)
        typer.echo(f"Updated {len(written)} entry(s):")
        for change in written:
            typer.echo(change.line())

    collisions = reindex_module.existing_collisions(repo_root)
    if collisions:
        # Reported, never merged: collapsing two entries that already exist means
        # deleting one, and with it any score history or POC attached to it.
        typer.echo("")
        typer.echo(f"{len(collisions)} pair(s) in the ledger now share an identifier:")
        for first, second, key in collisions[:10]:
            typer.echo(f"  {first} and {second} ({key})")
        typer.echo("These were collected separately and are left alone; future sightings")
        typer.echo("of the same work will fold into whichever entry is found first.")


@app.command()
def configure(
    path: Path = typer.Option(Path("."), "--path", help="Repo root, for reading the current state."),
    show: bool = typer.Option(False, "--show", help="List what's configured and stop."),
) -> None:
    """Store credentials once per user, instead of once per repo.

    Prompts for each credential that isn't set yet, hiding what you type so a key never
    lands in shell history or a terminal buffer. Nothing here is required: every source
    runs without a credential, or reports itself unconfigured.
    """
    repo_root = path.resolve()
    origins = load_credentials(repo_root)

    typer.echo("Credentials")
    typer.echo("")
    for credential in CREDENTIALS:
        where = origins.get(credential.env)
        if os.environ.get(credential.env, "").strip():
            state = f"set ({where or 'environment'})"
        else:
            state = "not set"
        typer.echo(f"  {credential.env}: {state}")
        if where is None:
            typer.echo(f"      {credential.buys}")
        if credential.blocks and not os.environ.get(credential.env, "").strip():
            typer.echo(f"      without it, the {credential.blocks} source cannot run")
    typer.echo("")

    if show:
        typer.echo(f"Stored in {user_config_path()}")
        raise typer.Exit()

    written = []
    for credential in CREDENTIALS:
        if os.environ.get(credential.env, "").strip():
            continue
        prompt = f"{credential.env} (press Enter to skip)"
        value = typer.prompt(prompt, default="", hide_input=credential.secret, show_default=False)
        if value.strip():
            write_user_credential(credential.env, value.strip())
            written.append(credential.env)

    if not written:
        typer.echo("Nothing changed.")
        return
    # The path, not the values: someone who wants to lock the file down needs to know
    # where it is, and Windows largely ignores the permissions we set on it.
    typer.echo(f"Wrote {', '.join(written)} to {user_config_path()}")
    typer.echo("A real environment variable, or a repo .env, still overrides it.")


@app.command()
def run(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
    collect_first: bool = typer.Option(True, "--collect/--no-collect", help="Run the Collector before reviewing."),
    limit: int = typer.Option(0, "--limit", help="Review at most this many candidates (0 = all due)."),
    critic_rounds: Optional[int] = typer.Option(
        None, "--critic-rounds",
        help="Investigator -> Critic rounds over the top of the ranking (default: review.critic_rounds; 0 = skip)."),
) -> None:
    """One unattended cycle: collect, review every pending candidate (and any whose score
    predates the current brief), challenge the top of the ranking, select within the
    autonomy caps, plan what was selected, then build and evaluate every POC that can
    move. This is what a scheduler calls."""
    from . import ops
    from .agents.reviewer import review_pending
    from .llm import LLMClient
    from .trace import TRANSITION, Tracer

    repo_root = path.resolve()
    _require_config(repo_root)
    load_credentials(repo_root)
    config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
    tracer = Tracer.for_run(repo_root)
    typer.echo(f"Run {tracer.run_id}")

    if collect_first:
        tracer.event(TRANSITION, stage="collect_start")
        collected = ops.run_collector(repo_root)
        tracer.event(TRANSITION, stage="collect_end", fetched=collected.fetched, new=collected.new,
                     errors=collected.errors, warnings=collected.warnings)
        typer.echo(f"Collected: {collected.new} new of {collected.fetched} fetched"
                   + (f", {len(collected.errors)} source error(s)" if collected.errors else ""))
        for error in collected.errors:
            typer.echo(f"  ! {error}")

    from .agents.reviewer import candidates_to_review
    from .collector.evidence import gather_for

    tracer.event(TRANSITION, stage="evidence_start")
    gathered, evidence_warnings = gather_for(repo_root, candidates_to_review(repo_root))
    tracer.event(TRANSITION, stage="evidence_end", gathered=gathered, warnings=evidence_warnings)
    typer.echo(f"Evidence: gathered for {gathered} candidate(s)")
    for warning in evidence_warnings:
        typer.echo(f"  ! {warning}")

    client = LLMClient(config.llm, tracer)
    marks = {"scored": "+", "watching": "~", "dismissed": "-", "failed": "!"}

    def show(outcome) -> None:
        typer.echo(f"  {marks[outcome.action]} {outcome.action:9} {outcome.candidate_id}: {outcome.detail}")

    try:
        result = review_pending(repo_root, client, tracer, limit=limit or None, on_outcome=show)
    except ops.OpsError as exc:
        typer.echo(f"! {exc}")
        raise typer.Exit(code=1)

    typer.echo(
        f"Reviewed {len(result.outcomes)}: {result.count('scored')} scored, "
        f"{result.count('watching')} to the watch list, {result.count('dismissed')} dismissed, "
        f"{result.count('failed')} failed" + (f"; {result.remaining} still due" if result.remaining else "")
    )

    from .agents.critic import challenge_ranking

    typer.echo("Challenging the top of the ranking:")
    challenge = challenge_ranking(repo_root, client, tracer, rounds=critic_rounds,
                                  on_event=lambda text: typer.echo(f"  {text}"))
    typer.echo(f"Challenge: {challenge.stopped}; {len(challenge.objections)} objection(s), "
               f"{len(challenge.rescored)} rescored")
    drilled = [c for o in challenge.investigated for c in o.drill_down]
    if drilled:
        # Drill-down candidates are reviewed now, and investigated next run.
        gather_for(repo_root, candidates_to_review(repo_root))
        typer.echo(f"Reviewing {len(drilled)} drill-down candidate(s):")
        review_pending(repo_root, client, tracer, on_outcome=show)

    from .agents.planner import plan_greenlit

    selection = ops.select_for_build(repo_root)
    tracer.event(TRANSITION, stage="select", stopped=selection.stopped, active=selection.active,
                 slots=selection.slots, eligible=selection.eligible,
                 chosen=[c.entry.id for c in selection.chosen], passed_over=selection.passed_over,
                 released=selection.released)
    typer.echo(f"Selection: {selection.stopped}")
    for released in selection.released:
        typer.echo(f"  cooldown ended: {released}")
    for chosen in selection.chosen:
        typer.echo(f"  > greenlit {chosen.entry.id}: {chosen.entry.decision_reason}")
    if not selection.chosen:
        for entry_id, why in selection.passed_over:
            typer.echo(f"  - {entry_id}: {why}")
    if config.autonomy.enabled:
        def planned(outcome) -> None:
            typer.echo(f"  {'+' if outcome.planned else '!'} {outcome.candidate_id}: {outcome.detail}")

        outcomes = plan_greenlit(repo_root, client, tracer, on_outcome=planned)
        if outcomes:
            typer.echo(f"Planned {sum(o.planned for o in outcomes)} of {len(outcomes)} greenlit POC(s)")
        ops.commit_ledger(repo_root, f"run {tracer.run_id}: plans")  # a plan is a commit point (PRD §13)

        from .sandbox.docker import docker_available

        if any(e.status.value in ("planned", "in-progress", "awaiting-approval") for e in list_entries(repo_root)):
            if not docker_available():
                typer.echo("Build: skipped, Docker isn't running (the Builder only runs in its sandbox)")
            else:
                typer.echo("Building and evaluating:")
                _build_and_evaluate(repo_root, client, tracer)
    commit = ops.commit_ledger(repo_root, f"run {tracer.run_id}")
    if commit.committed_anything:
        typer.echo(f"Ledger: {commit.commit_status}")
    typer.echo(f"Trace: teletran trace --path {path} {tracer.run_id}")


@app.command()
def status(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
    top: int = typer.Option(10, "--top", help="How many ranked candidates to show."),
) -> None:
    """Where things stand: the brief, the ledger by status, and the ranked table."""
    from collections import Counter

    from . import views
    from .brief import current_draft, latest_approved
    from .ledger import list_entries
    from .trace import list_runs

    repo_root = path.resolve()
    _require_config(repo_root)
    approved, draft = latest_approved(repo_root), current_draft(repo_root)
    typer.echo(f"Brief: {'v%d approved' % approved.brief_version if approved else 'none approved'}"
               + (f"; draft v{draft.brief_version} awaiting review" if draft else ""))
    counts = Counter(entry.status.value for entry in list_entries(repo_root))
    typer.echo("Ledger: " + (", ".join(f"{n} {s}" for s, n in counts.most_common()) or "empty"))

    ranked = views.ranked_table(repo_root)
    if ranked:
        typer.echo("")
        typer.echo(f"Ranked ({len(ranked)}):")
        for row in ranked[:top]:
            score = row["score_history"][-1]["score"]
            stale = " (stale)" if row["stale"] else ""
            typer.echo(f"  {score['weighted_total']:5.2f}  r{score['relevance']:g} i{score['impact']:g} "
                       f"f{score['feasibility']:g} t{score['time_to_signal']:g}  {row['id']}{stale}")
            typer.echo(f"         {row['title'][:90]}")
            if score.get("evidence_level"):
                typer.echo(f"         {score.get('kind')}, evidence {score['evidence_level']}"
                           + (f"; capped: {'; '.join(score['caps'])}" if score.get("caps") else ""))
    watching = views.watch_list(repo_root)
    if watching:
        typer.echo(f"Watch list: {len(watching)} below the relevance gate")
    from .ops import LIVE_POC_STATUSES

    config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
    live = [e for e in list_entries(repo_root) if e.status in LIVE_POC_STATUSES]
    typer.echo("")
    typer.echo(f"Autonomy: {'on' if config.autonomy.enabled else 'PAUSED'}; build threshold "
               f"{config.autonomy.build_threshold:g}; {len(live)} of {config.autonomy.max_active_pocs} POC slot(s) used")
    for entry in live:
        state = entry.status.value
        if entry.status.value == "in-progress":
            state = "built, to evaluate" if entry.built_at else f"building, round {entry.eval_round + 1}"
        typer.echo(f"  {state:19} {entry.id}" + (f"  {entry.plan_path}" if entry.plan_path else ""))
        if entry.status.value == "needs-attention" and entry.decision_reason:
            typer.echo(f"                    {entry.decision_reason[:110]}")
    runs = list_runs(repo_root)
    if runs:
        typer.echo(f"Last run: {runs[-1].stem}  (teletran trace --path {path} last)")


def _ops_call(action):
    """Runs one ops call for a control command, printing a refusal instead of a traceback."""
    from . import ops

    try:
        return action(ops)
    except ops.OpsError as exc:
        typer.echo(f"Refused: {exc}")
        raise typer.Exit(code=1)


@app.command()
def greenlight(
    candidate_id: str = typer.Argument(..., help="The candidate to build."),
    notes: str = typer.Option("", "--notes", help="Why, for the ledger."),
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Build this candidate whatever the Selector would choose (PRD §8). The next
    `teletran run` plans it."""
    repo_root = path.resolve()
    _require_config(repo_root)
    result = _ops_call(lambda ops: ops.greenlight(repo_root, candidate_id, notes, by="human"))
    typer.echo(f"Greenlit {candidate_id}: {result.mode} at {result.path}")


@app.command()
def reject(
    candidate_id: str = typer.Argument(..., help="The candidate to veto."),
    reason: str = typer.Option(..., "--reason", help="Why, for the ledger."),
    days: Optional[int] = typer.Option(None, "--days", help="Only for this many days ('not now'); omit for good."),
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Veto a candidate: the Selector never picks it, or not until --days pass."""
    repo_root = path.resolve()
    _require_config(repo_root)
    entry = _ops_call(lambda ops: ops.reject(repo_root, candidate_id, reason, cooldown_days=days))
    typer.echo(f"Rejected {candidate_id}" + (f" until {entry.cooldown_until.date()}" if entry.cooldown_until else ""))


@app.command()
def abandon(
    candidate_id: str = typer.Argument(..., help="The live POC to stop."),
    reason: str = typer.Option(..., "--reason", help="Why, for the ledger."),
    discard: bool = typer.Option(False, "--discard-uncommitted", help="Remove the worktree even with uncommitted work."),
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Stop a live POC: removes its worktree and keeps its branch."""
    repo_root = path.resolve()
    _require_config(repo_root)
    result = _ops_call(lambda ops: ops.abandon_poc(repo_root, candidate_id, reason, discard))
    typer.echo(f"Abandoned {candidate_id}: {result.isolation_note}"
               + (f"; branch {result.kept_branch} kept" if result.kept_branch else ""))


@app.command()
def rebuild(
    candidate_id: str = typer.Argument(..., help="A needs-attention POC."),
    note: str = typer.Option(..., "--note", help="What the Builder should know; it starts from this."),
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Send a needs-attention POC back for one fresh Builder round; the next run builds it."""
    repo_root = path.resolve()
    _require_config(repo_root)
    entry = _ops_call(lambda ops: ops.rebuild_poc(repo_root, candidate_id, note))
    typer.echo(f"{candidate_id} goes back to the Builder for round {entry.eval_round + 1} on the next run.")


@app.command()
def revisit(
    candidate_id: str = typer.Argument(..., help="A POC that ended inconclusive, completed-fail or killed-early."),
    note: str = typer.Option(..., "--note", help="Why, and what the Builder should do differently."),
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Build a finished POC's plan again, from the base branch; the earlier attempt is kept."""
    repo_root = path.resolve()
    _require_config(repo_root)
    entry = _ops_call(lambda ops: ops.revisit_poc(repo_root, candidate_id, note))
    typer.echo(f"{candidate_id}: attempt {len(entry.earlier_attempts) + 1} on {entry.branch or entry.isolation_path}; "
               f"the next run builds it.")


@app.command()
def replan(
    candidate_id: str = typer.Argument(..., help="A planned POC that hasn't started building."),
    reason: str = typer.Option(..., "--reason", help="Why the plan is being revised, kept with the new plan."),
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Ask the Planner for a revised plan (plan.v<n>.yaml); the earlier plan is kept."""
    from . import brief as brief_module
    from . import ops
    from .agents.planner import plan_candidate
    from .llm import LLMClient
    from .trace import Tracer

    repo_root = path.resolve()
    _require_config(repo_root)
    config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
    entry = _ops_call(lambda ops: ops.load_candidate(repo_root, candidate_id))
    if entry.status.value != "planned":
        typer.echo(f"Refused: {candidate_id} is {entry.status.value}; only a planned POC can be re-planned.")
        raise typer.Exit(code=1)
    tracer = Tracer.for_run(repo_root)
    outcome = plan_candidate(repo_root, LLMClient(config.llm, tracer), tracer, entry,
                             brief_module.latest_approved(repo_root), revision_reason=reason)
    typer.echo(f"{'Re-planned' if outcome.planned else 'Not re-planned'} {candidate_id}: {outcome.detail}")
    ops.commit_ledger(repo_root, f"replan {candidate_id}")
    typer.echo(f"Trace: teletran trace --path {path} {tracer.run_id}")


def _build_and_evaluate(repo_root: Path, client, tracer) -> tuple[list, list]:
    from .orchestrator.evaluate import build_and_evaluate

    marks = {"built": "+", "waiting": "?", "unavailable": "!", "needs-attention": "!", "retry": "~",
             "completed-pass": "+", "completed-fail": "-", "inconclusive": "?", "killed-early": "x"}
    return build_and_evaluate(
        repo_root, client, tracer,
        on_build=lambda o: typer.echo(f"  {marks.get(o.state, ' ')} {'build: ' + o.state:23} {o.candidate_id}: "
                                      f"{o.detail}"),
        on_evaluation=lambda o: typer.echo(f"  {marks.get(o.state, ' ')} {'verdict: ' + o.state:23} "
                                           f"{o.candidate_id}: {o.detail}"))


@app.command()
def build(path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml.")) -> None:
    """Advance the POCs alone: start planned ones, resume interrupted ones and those
    whose approval was decided, and evaluate what the Builder stopped on. No
    collection, review or selection."""
    from . import ops
    from .llm import LLMClient
    from .sandbox.docker import docker_available
    from .trace import Tracer

    repo_root = path.resolve()
    _require_config(repo_root)
    load_credentials(repo_root)
    config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
    if not docker_available():
        typer.echo("Docker isn't running; the Builder only runs in its sandbox.")
        raise typer.Exit(code=1)
    tracer = Tracer.for_run(repo_root)
    typer.echo(f"Run {tracer.run_id}")
    built, evaluated = _build_and_evaluate(repo_root, LLMClient(config.llm, tracer), tracer)
    if not built and not evaluated:
        typer.echo("Nothing to build or evaluate.")
    commit = ops.commit_ledger(repo_root, f"build {tracer.run_id}")
    if commit.committed_anything:
        typer.echo(f"Ledger: {commit.commit_status}")
    typer.echo(f"Trace: teletran trace --path {path} {tracer.run_id}")


@app.command()
def approvals(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
    all_: bool = typer.Option(False, "--all", help="Include decided requests."),
) -> None:
    """What the Builder is waiting for (PRD §14.3)."""
    from . import ops

    repo_root = path.resolve()
    _require_config(repo_root)
    shown = [a for a in ops.list_approvals(repo_root) if all_ or a.status == "pending"]
    if not shown:
        typer.echo("No pending requests." if not all_ else "No requests.")
    for approval in shown:
        typer.echo(f"{approval.id}  [{approval.status}]  {approval.kind}: {approval.detail}")
        if approval.why:
            typer.echo(f"    why: {approval.why}")
        if approval.reason:
            typer.echo(f"    decision: {approval.reason}")


@app.command()
def approve(
    approval_id: str = typer.Argument(..., help="From `teletran approvals`."),
    note: str = typer.Option("", "--note", help="Passed to the Builder with the answer."),
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Allow a request. The next `teletran run` performs it and resumes the POC."""
    repo_root = path.resolve()
    _require_config(repo_root)
    approval = _ops_call(lambda ops: ops.decide_external_action(repo_root, approval_id, approved=True, reason=note))
    typer.echo(f"Approved {approval.id}: {approval.kind} {approval.detail}. The next run resumes {approval.poc_id}.")


@app.command()
def deny(
    approval_id: str = typer.Argument(..., help="From `teletran approvals`."),
    reason: str = typer.Option(..., "--reason", help="Told to the Builder, which works around it."),
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Refuse a request. The next `teletran run` resumes the POC with the reason."""
    repo_root = path.resolve()
    _require_config(repo_root)
    approval = _ops_call(lambda ops: ops.decide_external_action(repo_root, approval_id, approved=False, reason=reason))
    typer.echo(f"Denied {approval.id}. The next run resumes {approval.poc_id} without it.")


def _set_autonomy(path: Path, enabled: bool) -> None:
    from .config import set_autonomy_enabled

    repo_root = path.resolve()
    _require_config(repo_root)
    before = set_autonomy_enabled(repo_root / DEFAULT_CONFIG_FILENAME, enabled)
    state = "on" if enabled else "paused"
    typer.echo(f"Autonomy {state}" + (" (it already was)" if before == enabled else "")
               + ("" if enabled else ": `teletran run` stops after review, and nothing is selected or planned."))


@app.command()
def pause(path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml.")) -> None:
    """The kill switch: sets autonomy.enabled to false in poc-mas.yaml (PRD §8)."""
    _set_autonomy(path, False)


@app.command()
def resume(path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml.")) -> None:
    """Turns autonomy back on."""
    _set_autonomy(path, True)


brief_app = typer.Typer(help="The Product Brief every score is grounded in (PRD §8.1).")
app.add_typer(brief_app, name="brief")


def _require_config(repo_root: Path) -> None:
    if not (repo_root / DEFAULT_CONFIG_FILENAME).exists():
        typer.echo(f"No {DEFAULT_CONFIG_FILENAME} found at {repo_root} -- run 'teletran init' first.")
        raise typer.Exit(code=1)


@brief_app.command("draft")
def brief_draft(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
    no_interview: bool = typer.Option(False, "--no-interview", help="Don't ask questions, whatever brief.interview says."),
    questions_only: bool = typer.Option(False, "--questions-only", help="Collect the Profiler's questions to answer later, instead of prompting."),
    answers: Path = typer.Option(None, "--answers", help="A file of 'Q: ...' / 'A: ...' pairs answered earlier."),
) -> None:
    """Run the Profiler: it reads the repo, asks you about what the repo leaves unclear,
    and drafts the Product Brief for you to review.

    Away from a terminal? Run with --questions-only, answer the questions it writes out
    in a file of Q:/A: pairs, and run again with --answers that-file."""
    from .agents.profiler import run_profiler
    from .brief import render_markdown
    from .llm import LLMClient, LLMError
    from .trace import Tracer

    repo_root = path.resolve()
    _require_config(repo_root)
    load_credentials(repo_root)
    config = load_config(repo_root / DEFAULT_CONFIG_FILENAME)
    tracer = Tracer.for_run(repo_root)
    client = LLMClient(config.llm, tracer)

    def ask(question: str) -> str:
        typer.echo("")
        typer.echo(f"Profiler asks: {question}")
        return typer.prompt("Your answer (Enter to skip)", default="", show_default=False)

    def defer(question: str) -> str:
        return ("Noted: the owner will answer this later, outside this session. Keep "
                "reading, ask any other questions you have, then submit your best draft.")

    prior = _read_answers(answers) if answers else None
    asker = None if no_interview else (defer if questions_only else ask)

    typer.echo(f"Profiling {repo_root} with {config.llm.for_role('profiler').model} ...")
    typer.echo(f"Trace: {tracer.path}")
    try:
        result = run_profiler(repo_root, client, tracer, ask=asker, prior_interview=prior)
    except LLMError as exc:
        typer.echo(f"! the model call failed: {exc}")
        raise typer.Exit(code=1)

    typer.echo("")
    typer.echo(f"{result.steps} step(s); read {len(result.files_read)} file(s); asked {len(result.questions)} question(s).")
    if questions_only:
        if not result.questions:
            typer.echo("The Profiler had no questions; the draft below stands on the repo alone.")
        else:
            # Next to the trace, so it's gitignored: answers are reviewed into the brief,
            # not committed raw.
            questions_path = tracer.path.with_suffix(".questions.md")
            questions_path.write_text(
                "".join(f"Q: {q}\nA: \n\n" for q, _ in result.questions), encoding="utf-8"
            )
            typer.echo("Questions for the owner:")
            for number, (question, _) in enumerate(result.questions, 1):
                typer.echo(f"  {number}. {question}")
            typer.echo(f"Fill in the A: lines in {questions_path}, then run:")
            typer.echo(f"  teletran brief draft --path {path} --answers {questions_path}")
            return
    if result.draft is None:
        typer.echo(f"! No brief was submitted: {result.stop_reason}.")
        typer.echo(f"  See the trace for what happened: teletran trace --path {path} last")
        raise typer.Exit(code=1)
    typer.echo("")
    typer.echo(render_markdown(result.draft))
    typer.echo(f"Draft v{result.draft.brief_version} saved. Review it, then run: teletran brief approve --path {path}")
    typer.echo("To try again instead, run 'teletran brief draft' again; it replaces this draft.")


def _read_answers(path: Path) -> list[tuple[str, str]]:
    """Q:/A: pairs; an answer may run over several lines. Blank answers are dropped."""
    pairs: list[tuple[str, str]] = []
    question, answer, current = None, [], None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Q:"):
            if question is not None:
                pairs.append((question, "\n".join(answer).strip()))
            question, answer, current = line[2:].strip(), [], "q"
        elif line.startswith("A:"):
            answer, current = [line[2:].strip()], "a"
        elif current == "a":
            answer.append(line)
        elif current == "q" and line.strip():
            question += " " + line.strip()
    if question is not None:
        pairs.append((question, "\n".join(answer).strip()))
    kept = [(q, a) for q, a in pairs if a]
    if not kept:
        typer.echo(f"! {path} has no answered questions (every A: line is empty).")
        raise typer.Exit(code=1)
    return kept


@brief_app.command("show")
def brief_show(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
) -> None:
    """Print the current draft if there is one, otherwise the approved brief."""
    from .brief import current_draft, latest_approved, render_markdown

    repo_root = path.resolve()
    shown = current_draft(repo_root) or latest_approved(repo_root)
    if shown is None:
        typer.echo("There is no Product Brief yet. Run: teletran brief draft")
        raise typer.Exit(code=1)
    typer.echo(render_markdown(shown))


@brief_app.command("approve")
def brief_approve(
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-mas.yaml."),
    notes: str = typer.Option("", "--notes", help="Anything worth recording with the approval."),
) -> None:
    """Approve the current draft. Writes its search terms into poc-mas.yaml, unlocks
    scoring, and commits both together."""
    from . import ops

    repo_root = path.resolve()
    _require_config(repo_root)
    try:
        result = ops.approve_product_brief(repo_root, notes)
    except ops.OpsError as exc:
        typer.echo(f"! {exc}")
        raise typer.Exit(code=1)
    typer.echo(f"Approved Product Brief v{result.brief.brief_version}. Scoring is unlocked.")
    for name, values in result.changes.items():
        typer.echo(f"  {name}: {values['before']} -> {values['after']}")
    if result.stale_ids:
        typer.echo(f"  {len(result.stale_ids)} earlier score(s) are now stale and will be re-scored.")
    typer.echo(f"  {result.commit_status}")


llm_app = typer.Typer(help="The local model every agent runs on (PRD §17).")
app.add_typer(llm_app, name="llm")


@llm_app.command("check")
def llm_check(
    path: Path = typer.Option(Path("."), "--path", help="Repo root; its poc-mas.yaml llm: section is used if present."),
) -> None:
    """Check the LLM endpoint: is the model there, and do structured output and tool
    calling both work? Each check uses the settings of the role that depends on it."""
    from pydantic import BaseModel as _BaseModel

    from .config import LLMConfig
    from .llm import LLMClient, LLMError
    from .trace import Tracer

    repo_root = path.resolve()
    config_path = repo_root / DEFAULT_CONFIG_FILENAME
    load_credentials(repo_root)
    llm_config = load_config(config_path).llm if config_path.exists() else LLMConfig()
    # Traced only inside a Teletran repo: a check run from anywhere else shouldn't leave
    # a poc-results/ directory behind.
    tracer = Tracer.for_run(repo_root) if config_path.exists() else Tracer.disabled()
    client = LLMClient(llm_config, tracer)

    typer.echo(f"Endpoint: {llm_config.base_url}")
    failures = 0

    def report(ok: bool, label: str, detail: str) -> None:
        nonlocal failures
        failures += 0 if ok else 1
        typer.echo(f"  {'+' if ok else '!'} {label}: {detail}")

    try:
        models = client.list_models()
        present = llm_config.model in models
        report(present, "model", f"{llm_config.model} {'is served' if present else 'NOT FOUND'}"
               + ("" if present else f" (served: {', '.join(models) or 'none'})"))
    except LLMError as exc:
        report(False, "endpoint", str(exc))
        raise typer.Exit(code=1)

    class _Probe(_BaseModel):
        relevance: int
        reason: str

    reviewer = llm_config.for_role("reviewer")
    try:
        parsed, reply = client.structured(
            "reviewer",
            [{"role": "user", "content": (
                "Rate 1-5 how relevant 'a U-Net variant for nucleus segmentation in "
                "fluorescence microscopy' is to a chromosome-imaging product, with a "
                "one-sentence reason."
            )}],
            _Probe,
        )
        report(True, "structured output", f"relevance={parsed.relevance} "
               f"({_speed(reply)}, thinking={'on' if reviewer.thinking else 'off'})")
    except LLMError as exc:
        report(False, "structured output", str(exc))

    builder = llm_config.for_role("builder")
    tool = {"type": "function", "function": {
        "name": "read_file",
        "description": "Read a file in the worktree.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    }}
    try:
        reply = client.chat("builder", [{"role": "user", "content": "Read src/app.py."}], tools=[tool])
        call = reply.tool_calls[0] if reply.tool_calls else None
        ok = call is not None and call.name == "read_file" and call.arguments is not None
        report(ok, "tool calling", (f"{call.name}({call.raw_arguments})" if call else "no tool call made")
               + f" ({_speed(reply)}, thinking={'on' if builder.thinking else 'off'})")
    except LLMError as exc:
        report(False, "tool calling", str(exc))

    if tracer.path:
        typer.echo(f"Trace: {tracer.path}")
    if failures:
        raise typer.Exit(code=1)


def _speed(reply) -> str:
    rate = reply.timings.get("predicted_per_second")
    tokens = reply.usage.get("completion_tokens")
    parts = [f"{reply.elapsed_seconds:.1f}s"]
    if tokens is not None:
        parts.append(f"{tokens} tokens")
    if rate:
        parts.append(f"{rate:.0f} tok/s")
    return ", ".join(parts)


@app.command()
def trace(
    run: str = typer.Argument("last", help="Run id, a unique prefix of one, or 'last'."),
    path: Path = typer.Option(Path("."), "--path", help="Repo root containing poc-results/."),
    candidate: str = typer.Option("", "--candidate", help="Only events about this candidate id."),
    full: bool = typer.Option(False, "--full", help="Show prompts, reasoning and full tool results."),
    list_runs_: bool = typer.Option(False, "--list", help="List recorded runs and stop."),
) -> None:
    """Show what a run did: every model call, tool call and refusal, in order."""
    from .trace import find_run, format_event, list_runs, read_trace

    repo_root = path.resolve()
    if list_runs_:
        for run_path in list_runs(repo_root):
            typer.echo(run_path.stem)
        return
    found = find_run(repo_root, run)
    if found is None:
        typer.echo(f"No unique run matches {run!r}. Use --list to see recorded runs.")
        raise typer.Exit(code=1)
    typer.echo(f"Run {found.stem}")
    for event in read_trace(found):
        if candidate and event.get("candidate_id") != candidate:
            continue
        for line in format_event(event, full=full):
            typer.echo(line)


def main() -> None:
    # Briefs, traces and model output are UTF-8; a Windows console defaults to a legacy
    # code page and would print an em dash as a replacement character.
    import sys

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    app()


if __name__ == "__main__":
    main()
