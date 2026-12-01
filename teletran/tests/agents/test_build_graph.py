"""The build graph (PRD §13-15): where a build stops, it resumes; what it asks a
person for, it waits for; what it writes lands on the POC's branch and nowhere else."""

import os
import subprocess
from pathlib import Path

import pytest

from helpers import config, entry, git, git_repo
from teletran import git_ops, ops
from teletran.agents.builder_tools import BuilderTools
from teletran.ledger import load_entry
from teletran.llm import LLMError
from teletran.models import POCStatus
from teletran.orchestrator.build import advance_pocs, thread_id
from teletran.sandbox.docker import CommandResult, InstallResult
from teletran.trace import Tracer

from test_profiler import ScriptedModel, calls

PLAN = {
    "hypothesis": "If we add a filter, F1 rises.", "approach": "Try it on the fixtures.",
    "steps": ["Write poc/filter.py", "Run it"], "kill_criteria": [], "dependencies": [], "budget_minutes": 30,
    "success_criteria": [{"description": "it runs", "check": "python poc/filter.py", "expect_output": ""}],
}


class Model(ScriptedModel):
    def with_tracer(self, tracer):
        return self


class FakeSandbox:
    def __init__(self, worktree, config, name=None):
        self.commands = []

    def run(self, command, timeout=None):
        self.commands.append(command)
        return CommandResult(0, "ok")

    def stop(self):
        pass


def fake_tools(worktree, sandbox, cfg):
    def downloader(url, data_dir, **kw):
        data_dir.mkdir(exist_ok=True)
        (data_dir / "w.bin").write_bytes(b"weights")
        return data_dir / "w.bin"

    return BuilderTools(worktree, sandbox, cfg, installer=lambda wt, specs, c: InstallResult(True, "", {}),
                        package_check=lambda spec, min_age_days: None, downloader=downloader,
                        resolve=lambda host, port: ["93.184.216.34"])


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git_repo(tmp_path)
    config(tmp_path, "product_name: Widget\nbase_branch: main\n")
    entry(tmp_path, "c1", POCStatus.SCORED, title="A filter")
    ops.greenlight(tmp_path, "c1")
    ops.submit_plan(tmp_path, "c1", PLAN)
    return tmp_path


def advance(repo, model):
    return advance_pocs(repo, model, Tracer.for_run(repo, "run-1"), sandbox_factory=FakeSandbox,
                        tools_factory=fake_tools)


def test_a_build_waits_for_approval_and_resumes_with_the_answer(repo) -> None:
    write = ("write_file", {"path": "poc/filter.py", "content": "print('F1 0.9')\n"})
    fetch = ("fetch", {"url": "https://lab-site.example.org/w.bin", "why": "the authors' weights"})
    model = Model(calls(write), calls(fetch), calls(("finish", {"summary": "built; check passes"})))

    [first] = advance(repo, model)

    assert first.state == "waiting" and load_entry(repo, "c1").status == POCStatus.AWAITING_APPROVAL
    [request] = ops.list_approvals(repo, "c1")
    assert (request.kind, request.detail) == ("download", "https://lab-site.example.org/w.bin")
    assert advance(repo, model)[0].state == "waiting"  # undecided: nothing moves, no model call

    ops.decide_external_action(repo, request.id, approved=True)
    [second] = advance(repo, model)

    stored = load_entry(repo, "c1")
    assert second.state == "built" and stored.build_stop_reason == "finished"
    assert "saved to .data/w.bin" in model.sent[-1][-1]["content"]  # the approved download, as fetch's result
    assert len(ops.list_approvals(repo, "c1")) == 1  # resuming didn't ask again


def test_a_denial_reaches_the_builder_with_its_reason(repo) -> None:
    fetch = ("fetch", {"url": "https://lab-site.example.org/w.bin", "why": "weights"})
    model = Model(calls(fetch), calls(("finish", {"summary": "stopped: weights unavailable"})))
    advance(repo, model)
    ops.decide_external_action(repo, "c1-1", approved=False, reason="that host hosts malware")

    advance(repo, model)

    assert "denied: that host hosts malware" in model.sent[-1][-1]["content"]


def test_a_build_that_stops_mid_way_resumes_at_its_last_step(repo) -> None:
    class Flaky(Model):
        def chat(self, *args, **kwargs):
            if len(self.sent) == 1 and not getattr(self, "failed", False):
                self.failed = True
                raise LLMError("the server went away")
            return super().chat(*args, **kwargs)

    model = Flaky(calls(("write_file", {"path": "poc/filter.py", "content": "x\n"})),
                  calls(("finish", {"summary": "done"})))

    assert advance(repo, model)[0].state == "unavailable"
    assert load_entry(repo, "c1").status == POCStatus.IN_PROGRESS
    assert advance(repo, model)[0].state == "built"
    assert len(model.sent) == 2  # the first step wasn't replayed


def test_the_builders_work_is_committed_on_the_poc_branch_only(repo) -> None:
    model = Model(calls(("write_file", {"path": "poc/filter.py", "content": "x\n"})),
                  calls(("fetch", {"url": "https://huggingface.co/x/w.bin", "why": "weights"})),
                  calls(("finish", {"summary": "done"})))

    advance(repo, model)

    worktree = Path(load_entry(repo, "c1").isolation_path)
    tracked = git(worktree, "ls-files")
    assert "poc/filter.py" in tracked and ".data/" not in tracked  # downloads aren't committed
    assert "poc/filter.py" not in git(repo, "ls-tree", "-r", "--name-only", "main")


def test_a_needs_attention_poc_sent_back_gets_a_fresh_round_with_the_note(repo) -> None:
    class Crashing(Model):
        def chat(self, *args, **kwargs):
            if not self.sent:
                self.sent.append(None)
                raise RuntimeError("git couldn't index a file")
            return super().chat(*args, **kwargs)

    model = Crashing(calls(("finish", {"summary": "done"})))
    assert advance(repo, model)[0].state == "needs-attention"
    with pytest.raises(ops.OpsError, match="a note is required"):
        ops.rebuild_poc(repo, "c1", " ")
    crashed_thread = thread_id(load_entry(repo, "c1"))
    # Seen live: a crashed round's uncommitted stub package shadowed the installed one.
    stub = Path(load_entry(repo, "c1").isolation_path) / "EmbedSeg" / "__init__.py"
    stub.parent.mkdir()
    stub.write_text("", encoding="utf-8")

    ops.rebuild_poc(repo, "c1", "the package is broken; write the comparison script anyway")

    assert load_entry(repo, "c1").status == POCStatus.IN_PROGRESS
    assert thread_id(load_entry(repo, "c1")) != crashed_thread  # not resumed mid-crash
    assert advance(repo, model)[0].state == "built"
    opening = " ".join(m["content"] for m in model.sent[-1] if m.get("role") == "user")
    assert "a person sent the POC back" in opening and "write the comparison script anyway" in opening
    assert not stub.parent.exists() and "EmbedSeg/__init__.py" in opening
    with pytest.raises(ops.OpsError, match="only a needs-attention POC"):
        ops.rebuild_poc(repo, "c1", "again")


def test_the_same_call_three_times_ends_the_build(repo) -> None:
    run = ("run", {"command": "python poc/filter.py"})
    model = Model(calls(run), calls(run), calls(run), calls(("finish", {"summary": "never reached"})))

    advance(repo, model)

    assert load_entry(repo, "c1").build_stop_reason == "made the same run call 3 times in a row"


def test_git_refuses_a_worktree_whose_link_was_rewritten(repo) -> None:
    """Code in the sandbox can write the worktree. Aimed at a planted git directory,
    `.git` would make the next host git call run that directory's config."""
    worktree = Path(load_entry(repo, "c1").isolation_path)
    planted = repo.parent / f"{repo.name}-planted"
    planted.mkdir()
    (worktree / ".git").unlink()  # git marks it hidden, and Windows won't open a hidden file for writing
    (worktree / ".git").write_text(f"gitdir: {planted.as_posix()}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="points outside"):
        git_ops.commit_poc_step(repo, worktree, "step")


def test_a_symlink_the_builder_made_is_left_out_of_the_commit(repo) -> None:
    """Seen live: the Builder linked a package from /deps into the worktree, and
    staging the link (a WSL reparse point on Windows) failed the whole commit."""
    worktree = Path(load_entry(repo, "c1").isolation_path)
    (worktree / "pkg").mkdir()
    (worktree / "pkg" / "run.py").write_text("print('hi')\n", encoding="utf-8")
    try:
        os.symlink("/deps/venv/lib/python3.12/site-packages/utils", worktree / "pkg" / "utils",
                   target_is_directory=True)
    except OSError:
        pytest.skip("this machine can't create symlinks")

    sha, left_out = git_ops.commit_poc_step(repo, worktree, "step")

    assert sha and left_out == ["pkg/utils"]
    committed = subprocess.run(["git", "show", "--name-only", "--format=", "HEAD"], cwd=worktree,
                               capture_output=True, text=True, check=True).stdout.split()
    assert committed == ["pkg/run.py"]


def test_a_download_asked_for_by_hand_is_downloaded_once_approved(repo) -> None:
    """Seen live: the Builder asked with request_external_action, kind "download_file",
    the URL inside a sentence. Approving it must fetch the file, not answer that
    runtime network access is unavailable."""
    asked = ("request_external_action", {"kind": "download_file", "why": "weights",
                                         "detail": "Download https://lab-site.example.org/w.bin into .data/."})
    model = Model(calls(asked), calls(("finish", {"summary": "done"})))
    advance(repo, model)
    ops.decide_external_action(repo, "c1-1", approved=True)

    advance(repo, model)

    assert "saved to .data/w.bin" in model.sent[-1][-1]["content"]
