"""The Builder's sandbox and the repo-blind install container (PRD §14.1, §14.3).

Two containers, never both at once:

    | container         | network | sees the repo |
    |-------------------|---------|---------------|
    | install (pip)     | yes     | no: only .deps/ is mounted |
    | sandbox (Builder) | no      | yes: the worktree, at /work |

Packages live in a virtualenv at /deps/venv, mounted at the same path in both, so
later installs see what is already there and the venv's scripts work in the sandbox.
Both are read-only in the sandbox: the Builder's code can't plant anything the next
install would pick up.

Verified on the reference machine (Docker Desktop, Windows): writes outside /work
and to /deps fail with "Read-only file system"; DNS fails with no network.
"""

from __future__ import annotations

import shlex
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..config import SandboxConfig

DOCKER = "docker"
VENV = "/deps/venv"
FREEZE_MARK = "===teletran-freeze==="
TIMED_OUT = 124  # what coreutils `timeout` exits with


class SandboxError(Exception):
    """Docker itself failed: not the Builder's command, the machinery."""


@dataclass
class CommandResult:
    exit_code: int
    output: str
    timed_out: bool = False


Runner = Callable[[list[str], float], subprocess.CompletedProcess]


def _docker(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run([DOCKER, *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def docker_available(runner: Runner = _docker) -> bool:
    try:
        return runner(["info", "--format", "{{.ServerVersion}}"], 30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _host(path: Path) -> str:
    return path.resolve().as_posix()  # Docker Desktop takes E:/... for a bind mount


def clip(text: str, budget: int) -> str:
    """Head and tail: an error is usually at the end, and what ran at the start."""
    if len(text) <= budget:
        return text
    half = budget // 2
    return text[:half] + f"\n[... {len(text) - budget} characters cut ...]\n" + text[-half:]


class Sandbox:
    """One container per Builder run: started on first use, removed by stop()."""

    def __init__(self, worktree: Path, config: SandboxConfig, *, runner: Runner = _docker,
                 name: Optional[str] = None) -> None:
        self.worktree = worktree.resolve()
        self.config = config
        self.runner = runner
        self.name = name or f"teletran-{uuid.uuid4().hex[:12]}"
        self.started = False

    def isolation_args(self) -> list[str]:
        """The boundary itself (PRD §14.1). Kept in one place so a test can read it."""
        deps, data = self.worktree / ".deps", self.worktree / ".data"
        return [
            "--network", "none",
            "--read-only", "--tmpfs", "/tmp:rw,size=1g",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", str(self.config.pids), "--memory", self.config.memory, "--cpus", str(self.config.cpus),
            "--user", "1000:1000", "-e", "HOME=/tmp",
            "-e", f"PATH={VENV}/bin:/usr/local/bin:/usr/bin:/bin",
            "-v", f"{_host(self.worktree)}:/work",
            "-v", f"{_host(deps)}:/work/.deps:ro", "-v", f"{_host(deps)}:/deps:ro",
            "-v", f"{_host(data)}:/work/.data:ro",
            # Read-only so the Builder's code can't aim the worktree at a planted git
            # directory whose config would run on the host (git_ops.check_worktree_link).
            *(["-v", f"{_host(self.worktree / '.git')}:/work/.git:ro"] if (self.worktree / ".git").exists() else []),
            "-w", "/work",
        ]

    def start(self) -> None:
        if self.started:
            return
        for name in (".deps", ".data"):
            (self.worktree / name).mkdir(exist_ok=True)
        result = self.runner(["run", "-d", "--rm", "--name", self.name, *self.isolation_args(),
                              self.config.image, "sleep", "infinity"], 600)
        if result.returncode != 0:
            raise SandboxError(f"the sandbox didn't start: {result.stderr.strip()[:500]}")
        self.started = True

    def run(self, command: str, timeout: Optional[int] = None) -> CommandResult:
        self.start()
        seconds = timeout or self.config.command_timeout_seconds
        inner = f"timeout -k 5 {seconds} sh -c {shlex.quote(command)} 2>&1"
        try:
            result = self.runner(["exec", self.name, "sh", "-c", inner], seconds + 60)
        except subprocess.TimeoutExpired:
            return CommandResult(TIMED_OUT, f"[no answer from the container after {seconds}s]", timed_out=True)
        output = (result.stdout or "") + (result.stderr or "")
        return CommandResult(result.returncode, output, timed_out=result.returncode == TIMED_OUT)

    def stop(self) -> None:
        if self.started:
            try:
                self.runner(["rm", "-f", self.name], 120)
            finally:
                self.started = False


@dataclass
class InstallResult:
    ok: bool
    output: str
    installed: dict[str, str]
    """name -> version, from pip freeze after the install."""


def install_args(deps: Path, specs: list[str], config: SandboxConfig) -> list[str]:
    """The install container: a network, and nothing of the repo but .deps/."""
    extra = " ".join(f"--extra-index-url {shlex.quote(url)}" for url in config.pip_extra_index_urls)
    script = (
        f"test -x {VENV}/bin/python || python -m venv {VENV}; "
        f"{VENV}/bin/pip install --no-cache-dir --disable-pip-version-check --no-input {extra} "
        + " ".join(shlex.quote(s) for s in specs)
        + f" && echo {FREEZE_MARK} && {VENV}/bin/pip freeze --disable-pip-version-check"
    )
    return [
        "run", "--rm", "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "DAC_OVERRIDE",
        "--cap-add", "FOWNER", "--security-opt", "no-new-privileges",
        "--memory", config.memory, "--pids-limit", "512",
        "-v", f"{_host(deps)}:/deps", config.image, "sh", "-c", script,
    ]


def install_packages(worktree: Path, specs: list[str], config: SandboxConfig, *,
                     runner: Runner = _docker) -> InstallResult:
    deps = worktree.resolve() / ".deps"
    deps.mkdir(exist_ok=True)
    try:
        result = runner(install_args(deps, specs, config), config.install_timeout_seconds)
    except subprocess.TimeoutExpired:
        return InstallResult(False, f"the install took longer than {config.install_timeout_seconds}s", {})
    output = (result.stdout or "") + (result.stderr or "")
    installed = {}
    if FREEZE_MARK in output:
        log, _, freeze = output.partition(FREEZE_MARK)
        for line in freeze.splitlines():
            name, sep, version = line.strip().partition("==")
            if sep:
                installed[name.lower()] = version
        output = log
    return InstallResult(result.returncode == 0, output, installed)
