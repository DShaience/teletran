"""The sandbox's boundary, against a real Docker engine (PRD §14.1). Run with -m docker.

Path checks stop mattering once the Builder can run code it wrote; only the
container holds. So the claims are tested where they're made: in a container."""

from pathlib import Path

import pytest

from helpers import git, git_repo
from teletran.config import SandboxConfig
from teletran.sandbox.docker import Sandbox, docker_available, install_packages

pytestmark = [pytest.mark.docker,
              pytest.mark.skipif(not docker_available(), reason="no running Docker engine")]


@pytest.fixture
def sandbox(tmp_path: Path):
    git_repo(tmp_path)
    git(tmp_path, "worktree", "add", "-q", "-b", "poc/x", str(tmp_path / "wt"))
    box = Sandbox(tmp_path / "wt", SandboxConfig(command_timeout_seconds=20))
    yield box
    box.stop()


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("echo x > /etc/x", "Read-only file system"),
        ("echo x > /work/.deps/sitecustomize.py", "Read-only file system"),  # the next install's environment
        ("echo x > /work/.data/w.bin", "Read-only file system"),
        ("echo 'gitdir: /tmp/planted' > /work/.git", "Read-only file system"),  # git runs on the host
        ("python -c \"import urllib.request as u; u.urlopen('http://pypi.org', timeout=5)\"", "name resolution"),
        ("python -c \"import socket; socket.create_connection(('1.1.1.1', 80), timeout=5)\"", "unreachable"),
    ],
)
def test_the_sandbox_holds(sandbox, command, expected) -> None:
    result = sandbox.run(command)
    assert result.exit_code != 0 and expected in result.output


def test_work_is_writable_and_a_long_command_is_cut_off(sandbox) -> None:
    assert sandbox.run("echo ok > /work/out.txt && cat /work/out.txt").output.strip() == "ok"
    assert sandbox.run("sleep 60", timeout=2).timed_out


def test_a_package_installed_outside_is_importable_inside(sandbox) -> None:
    """The install container has the network and sees only .deps/; the sandbox sees
    the result at the same path."""
    installed = install_packages(sandbox.worktree, ["six==1.16.0"], sandbox.config)

    assert installed.ok and installed.installed.get("six") == "1.16.0"
    assert sandbox.run("python -c 'import six; print(six.__version__)'").output.strip() == "1.16.0"
