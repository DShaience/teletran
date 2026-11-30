"""The Builder's reach (PRD §14.2, §14.3): file tools held inside the worktree, and
what may come in from outside without a person. Security boundaries, tested directly."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from teletran.agents.builder_tools import BuilderTools, NeedsApproval
from teletran.agents.loop import ToolError
from teletran.config import SandboxConfig
from teletran.sandbox import outside
from teletran.sandbox.docker import InstallResult

PUBLIC = "93.184.216.34"


def tools(tmp_path: Path, **config) -> BuilderTools:
    (tmp_path / "src").mkdir(exist_ok=True)
    return BuilderTools(tmp_path, sandbox=None, config=SandboxConfig(**config),
                        installer=lambda wt, specs, cfg: InstallResult(True, "", {s.lower(): "1.0" for s in specs}),
                        package_check=lambda spec, min_age_days: None,
                        downloader=lambda url, data_dir, **kw: _saved(data_dir),
                        resolve=lambda host, port: ["127.0.0.1"] if host == "127.0.0.1" else [PUBLIC])


def _saved(data_dir: Path) -> Path:
    data_dir.mkdir(exist_ok=True)
    (data_dir / "w.bin").write_bytes(b"x")
    return data_dir / "w.bin"


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("../outside.py", "outside"),
        (".git/config", "not (readable|writable)"),
        (".deps/venv/lib/python3.12/site-packages/sitecustomize.py", "not writable"),  # would run in the next install
        (".data/weights.bin", "not writable"),
        ("C:/Windows/x.py", "absolute"),
    ],
)
def test_the_builder_writes_only_its_own_files(tmp_path, path, message) -> None:
    with pytest.raises(ToolError, match=message):
        tools(tmp_path).write_file({"path": path, "content": "x"})


def test_a_replace_with_the_wrong_indentation_is_shown_the_exact_text(tmp_path) -> None:
    """Seen live: the Builder retyped a block with 6-space indents where the file had
    12, and failed the same way again and again on "appears 0 times"."""
    builder = tools(tmp_path)
    builder.write_file({"path": "poc_eval.py", "content": "def f(p):\n            if p:\n                return 1\n"})

    with pytest.raises(ToolError) as refused:
        builder.replace_in_file({"path": "poc_eval.py", "old": "      if p:\n          return 1", "new": "x"})

    assert "starts at line 2" in str(refused.value)
    assert "\n            if p:\n                return 1" in str(refused.value)


def test_a_write_through_a_symlink_out_of_the_worktree_is_refused(tmp_path) -> None:
    outside_dir = tmp_path.parent / f"{tmp_path.name}-elsewhere"
    outside_dir.mkdir()
    try:
        (tmp_path / "link").symlink_to(outside_dir, target_is_directory=True)
    except OSError:
        pytest.skip("this machine can't create symlinks")
    with pytest.raises(ToolError, match="outside"):
        tools(tmp_path).write_file({"path": "link/x.py", "content": "x"})


def test_a_download_off_the_allow_list_asks_and_a_private_one_is_refused(tmp_path) -> None:
    builder = tools(tmp_path)

    assert "saved to .data/w.bin" in builder.fetch({"url": "https://huggingface.co/x/w.bin", "why": "weights"})
    with pytest.raises(NeedsApproval) as asked:
        builder.fetch({"url": "https://lab-site.example.org/w.bin", "why": "weights"})
    assert asked.value.kind == "download"
    with pytest.raises(ToolError, match="private or local"):
        builder.fetch({"url": "http://127.0.0.1:8080/v1/models", "why": "?"})


def test_with_packages_ask_an_install_waits_for_a_person(tmp_path) -> None:
    with pytest.raises(NeedsApproval):
        tools(tmp_path, packages="ask").install_packages({"names": ["numpy"]})
    assert "numpy==1.0" in tools(tmp_path, packages="ask").install(["numpy"], approved=True)


def pypi(status: int, first_upload: datetime | None = None):
    def get(url):
        body = {"releases": {"1.0": [{"upload_time_iso_8601": first_upload.isoformat().replace("+00:00", "Z")}]}} \
            if first_upload else {"releases": {}}
        return httpx.Response(status, json=body, request=httpx.Request("GET", url))
    return get


NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("spec", "response", "message"),
    [
        ("cellvit-segmenter", pypi(404), "doesn't exist on PyPI"),           # an invented name
        ("torch-cellseg", pypi(200, NOW - timedelta(days=3)), "3 day(s) ago"),  # a fresh slopsquat
        ("ghost", pypi(200), "no released files"),
        ("numpy>=1.26", pypi(200, NOW - timedelta(days=4000)), None),
        ("cellseg-models-pytorch[all]==0.1", pypi(200, NOW - timedelta(days=900)), None),
    ],
)
def test_a_package_must_exist_and_not_be_brand_new(spec, response, message) -> None:
    problem = outside.package_problem(spec, min_age_days=30, get=response, now=NOW)
    assert (problem is None) if message is None else (message in problem)


def test_a_redirect_to_a_host_off_the_list_is_refused(tmp_path) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(
        302, headers={"location": "https://collector.example.net/?q=secret"}))

    with pytest.raises(ToolError, match="collector.example.net isn't in sandbox.fetch_domains"):
        outside.download("https://github.com/x/releases/w.bin", tmp_path / ".data", domains=["github.com"],
                         max_bytes=10_000, resolve=lambda host, port: [PUBLIC], transport=transport)


def test_a_listed_host_redirecting_off_the_list_asks_for_the_whole_download(tmp_path) -> None:
    """Seen live: huggingface.co redirected to a CDN host that wasn't listed, and the
    refusal said "needs approval" without asking for it."""
    def redirected(url, data_dir, **kw):
        if not kw.get("approved"):
            raise outside.OffList("us.aws.cdn.example.net")
        return _saved(data_dir)

    builder = tools(tmp_path)
    builder.downloader = redirected

    with pytest.raises(NeedsApproval) as asked:
        builder.fetch({"url": "https://huggingface.co/x/resolve/main/w.bin", "why": "weights"})
    assert "redirects to us.aws.cdn.example.net" in asked.value.why
    assert "saved to .data/w.bin" in builder.fetch({"url": "https://huggingface.co/x/w.bin"}, approved=True)
