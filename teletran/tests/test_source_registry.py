"""The source registry: what runs, and why the rest doesn't.

A source that quietly doesn't run is the failure this exists to prevent -- the trial
lost a round to one returning nothing, and a token nobody reads is just as invisible.
"""

from __future__ import annotations

import pytest

from teletran.collector.registry import REGISTRY, resolve
from teletran.config import ProductConfig, SourceConfig


@pytest.fixture(autouse=True)
def no_ambient_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's own key must not change what the tests see."""
    for info in REGISTRY:
        if info.key_env:
            monkeypatch.delenv(info.key_env, raising=False)


def _config(**sources: SourceConfig) -> ProductConfig:
    return ProductConfig(product_name="Widget", domain_tags=["vision"], sources=dict(sources))


def test_every_known_source_is_reported_every_run() -> None:
    _, statuses = resolve(_config())

    assert {status.name for status in statuses} == {info.name for info in REGISTRY}


def test_keyless_sources_are_ready_out_of_the_box() -> None:
    active, statuses = resolve(_config())
    ready = {status.name for status in statuses if status.state == "ready"}

    assert {"github", "arxiv", "web", "repo_issues", "europepmc", "semantic_scholar"} <= ready
    assert len(active) == len(ready)


def test_a_source_needing_a_key_is_unconfigured_not_missing() -> None:
    _, statuses = resolve(_config())
    openalex = next(status for status in statuses if status.name == "openalex")

    assert openalex.state == "unconfigured"
    assert "OPENALEX_API_KEY" in openalex.detail
    assert "openalex.org" in openalex.detail  # says how to fix it, not just what's wrong


def test_a_configured_key_makes_the_source_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENALEX_API_KEY", "a-key")

    active, statuses = resolve(_config())

    assert next(s for s in statuses if s.name == "openalex").state == "ready"
    assert any(source.name == "openalex" for source in active)


def test_a_custom_token_env_is_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOUSE_KEY", "a-key")

    _, statuses = resolve(_config(openalex=SourceConfig(token_env="HOUSE_KEY")))

    assert next(s for s in statuses if s.name == "openalex").state == "ready"


def test_a_disabled_source_stays_visible_with_its_reason() -> None:
    """A blind spot must not be able to form silently."""
    active, statuses = resolve(_config(web=SourceConfig(enabled=False)))
    web = next(status for status in statuses if status.name == "web")

    assert web.state == "disabled"
    assert "disabled in poc-mas.yaml" in web.detail
    assert not any(source.name == "web" for source in active)


def test_status_lines_are_readable() -> None:
    _, statuses = resolve(_config(web=SourceConfig(enabled=False)))
    lines = [status.line() for status in statuses]

    assert any(line.startswith("  + ") for line in lines)
    assert any(line.startswith("  - ") for line in lines)
    assert any(line.startswith("  ? ") for line in lines)


# --- the same picture, for the driving agent ---------------------------------


def test_sources_resource_shows_the_agent_what_was_searched(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent scores what it's given; it should be able to see what wasn't searched."""
    import asyncio
    import json

    from teletran.config import DEFAULT_CONFIG_FILENAME, save_config
    from teletran.mcp_server.server import build_server

    save_config(
        ProductConfig(
            product_name="Widget",
            domain_tags=["vision"],
            sources={"web": SourceConfig(enabled=False)},
        ),
        tmp_path / DEFAULT_CONFIG_FILENAME,
    )
    server = build_server(tmp_path)

    async def read() -> str:
        contents = list(await server.read_resource("poc-mas://sources"))
        return contents[0].content

    payload = json.loads(asyncio.run(read()))
    states = {row["name"]: row["state"] for row in payload["sources"]}

    assert states["web"] == "disabled"
    assert states["openalex"] == "unconfigured"
    assert states["europepmc"] == "ready"
    assert "whole field" in payload["note"]
