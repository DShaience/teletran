"""The shared HTTP layer: pacing, one retry, and saying when a run limped.

arXiv timed out in all three live trial rounds, and each time that source silently
contributed nothing for the cycle.
"""

from __future__ import annotations

import httpx
import pytest

from teletran.collector import http


class _Response:
    def __init__(self, status_code: int = 200, payload: dict | None = None,
                 headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=None, response=None)  # type: ignore[arg-type]

    def json(self) -> dict:
        return self._payload


@pytest.fixture()
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(http, "_sleep", lambda seconds: slept.append(seconds))
    monkeypatch.setattr(http, "_last_request_at", {})
    return slept


def test_retries_once_after_a_retryable_status(
    monkeypatch: pytest.MonkeyPatch, no_sleep: list[float]
) -> None:
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        return _Response(429) if len(calls) == 1 else _Response(200, {"ok": True})

    monkeypatch.setattr(httpx, "get", fake_get)
    warnings: list[str] = []

    payload = http.get_json("https://example.test/search", warnings=warnings, label="Example")

    assert payload == {"ok": True}
    assert len(calls) == 2
    assert len(warnings) == 1
    assert "HTTP 429" in warnings[0] and "retried once" in warnings[0]


def test_retries_a_timeout(monkeypatch: pytest.MonkeyPatch, no_sleep: list[float]) -> None:
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ReadTimeout("too slow")
        return _Response(200, {"ok": True})

    monkeypatch.setattr(httpx, "get", fake_get)

    assert http.get_json("https://example.test/x") == {"ok": True}
    assert len(calls) == 2


def test_gives_up_after_the_retry_budget(
    monkeypatch: pytest.MonkeyPatch, no_sleep: list[float]
) -> None:
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        raise httpx.ReadTimeout("too slow")

    monkeypatch.setattr(httpx, "get", fake_get)

    with pytest.raises(httpx.HTTPError):
        http.request("https://example.test/x")
    assert len(calls) == 2  # the attempt plus one retry, then the source fails for this cycle


def test_a_client_error_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, no_sleep: list[float]
) -> None:
    """Repeating a query the server already rejected just burns someone's quota."""
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        return _Response(422)

    monkeypatch.setattr(httpx, "get", fake_get)

    with pytest.raises(httpx.HTTPStatusError):
        http.request("https://example.test/x")
    assert len(calls) == 1


def test_honours_retry_after_header(
    monkeypatch: pytest.MonkeyPatch, no_sleep: list[float]
) -> None:
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        if len(calls) == 1:
            return _Response(429, headers={"Retry-After": "7"})
        return _Response(200, {"ok": True})

    monkeypatch.setattr(httpx, "get", fake_get)

    http.get_json("https://example.test/x")

    assert 7.0 in no_sleep


def test_honours_retry_after_in_the_body(
    monkeypatch: pytest.MonkeyPatch, no_sleep: list[float]
) -> None:
    """OpenAlex's semantic search puts retryAfter in the JSON body, not a header."""
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(url)
        if len(calls) == 1:
            return _Response(429, {"error": "Rate limit exceeded", "retryAfter": 1})
        return _Response(200, {"ok": True})

    monkeypatch.setattr(httpx, "get", fake_get)

    http.get_json("https://example.test/x")

    assert 1.0 in no_sleep


def test_paces_repeat_requests_to_the_same_host(
    monkeypatch: pytest.MonkeyPatch, no_sleep: list[float]
) -> None:
    """arXiv asks for no more than one request every three seconds."""
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Response(200, {"ok": True}))

    http.request("https://export.arxiv.org/api/query", min_interval=3.0)
    http.request("https://export.arxiv.org/api/query", min_interval=3.0)

    assert any(0 < seconds <= 3.0 for seconds in no_sleep)


def test_does_not_pace_a_first_request(
    monkeypatch: pytest.MonkeyPatch, no_sleep: list[float]
) -> None:
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Response(200, {"ok": True}))

    http.request("https://fresh.test/api", min_interval=3.0)

    assert no_sleep == []
