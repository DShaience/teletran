"""Shared HTTP for Collector sources: pacing, one retry, and honest reporting.

Every source before this one called httpx.get directly with a bare timeout, so a
single slow response lost that source for the whole cycle -- arXiv timed out in all
three live trial rounds. The APIs also disagree about how fast they may be asked:
arXiv wants no more than one request every three seconds on a single connection,
OpenAlex's semantic search allows one per second and says so in a 429, and GitHub
counts per minute. That pacing belongs in one place, not copied into each source.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

import httpx

DEFAULT_TIMEOUT = 15.0
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
DEFAULT_BACKOFF_SECONDS = 3.0
MAX_BACKOFF_SECONDS = 30.0

_last_request_at: dict[str, float] = {}


def _sleep(seconds: float) -> None:
    """Indirection so tests don't actually wait."""
    time.sleep(seconds)


def _pace(host: str, min_interval: float) -> None:
    if min_interval <= 0:
        return
    previous = _last_request_at.get(host)
    now = time.monotonic()
    if previous is not None:
        wait = min_interval - (now - previous)
        if wait > 0:
            _sleep(wait)
    _last_request_at[host] = time.monotonic()


def _retry_after_seconds(response: httpx.Response | None, fallback: float) -> float:
    """Honour a server's own Retry-After when it sends one; guess politely otherwise."""
    if response is None:
        return fallback
    header = response.headers.get("Retry-After")
    if header:
        try:
            return min(max(float(header), 0.0), MAX_BACKOFF_SECONDS)
        except ValueError:
            pass
    body_hint = None
    try:
        payload = response.json()
        if isinstance(payload, dict):
            body_hint = payload.get("retryAfter")
    except Exception:  # noqa: BLE001 -- a non-JSON error body is normal, not exceptional
        body_hint = None
    if isinstance(body_hint, (int, float)):
        return min(max(float(body_hint), 0.0), MAX_BACKOFF_SECONDS)
    return fallback


def request(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    min_interval: float = 0.0,
    retries: int = 1,
    warnings: list[str] | None = None,
    label: str = "",
) -> httpx.Response:
    """GET (or POST, with json_body) with pacing and one retry by default.

    Retries a timeout, a connection error, or a retryable status; never a 4xx that
    means we asked wrongly, since repeating a bad query just wastes someone's quota.
    A retry that happens is appended to `warnings` when one is supplied: a run that
    limped is not the same as a clean one, and the trial showed how easily that
    distinction disappears.
    """
    host = urlsplit(url).netloc
    attempt = 0
    while True:
        _pace(host, min_interval)
        response: httpx.Response | None = None
        problem: str
        try:
            if json_body is None:
                response = httpx.get(url, params=params, headers=headers, timeout=timeout)
            else:
                response = httpx.post(
                    url, params=params, headers=headers, json=json_body, timeout=timeout
                )
            if response.status_code not in RETRYABLE_STATUS:
                response.raise_for_status()
                return response
            problem = f"HTTP {response.status_code}"
        except httpx.HTTPStatusError:
            raise
        except httpx.HTTPError as exc:
            problem = type(exc).__name__

        if attempt >= retries:
            if response is not None:
                response.raise_for_status()
            raise httpx.ReadTimeout(f"{label or host} failed after {attempt + 1} attempts")

        delay = _retry_after_seconds(response, DEFAULT_BACKOFF_SECONDS * (attempt + 1))
        if warnings is not None:
            warnings.append(
                f"{label or host} returned {problem}; waited {delay:g}s and retried once."
            )
        _sleep(delay)
        attempt += 1


def get_json(url: str, **kwargs: Any) -> Any:
    return request(url, **kwargs).json()
