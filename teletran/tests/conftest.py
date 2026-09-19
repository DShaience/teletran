"""Shared test setup."""

from __future__ import annotations

import pytest

from teletran import references
from teletran.collector import http


@pytest.fixture(autouse=True)
def never_sleep_in_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sources pace themselves against real APIs -- arXiv asks for three seconds between
    requests -- and nothing is learned by making the suite wait. Tests that care about
    the delays patch `_sleep` themselves and still see their own recorder.
    """
    monkeypatch.setattr(http, "_sleep", lambda seconds: None)
    monkeypatch.setattr(http, "_last_request_at", {})


@pytest.fixture(autouse=True)
def no_network_reference_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reference verification probes real URLs. Tests that care patch this themselves;
    everything else should neither wait for DNS nor depend on a network."""
    monkeypatch.setattr(references, "_probe_url", lambda url: references.UNVERIFIED)
