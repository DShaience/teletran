import httpx
import pytest

from teletran.collector.sources.web import HackerNewsSource
from teletran.config import ProductConfig


class _FakeResponse:
    def __init__(self, payload, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self):
        return self._payload


def test_fetch_maps_hn_hits_to_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "hits": [
            {
                "objectID": "123456",
                "title": "Show HN: a multi-agent system",
                "url": "https://example.com/post",
            },
            {
                "objectID": "789",
                "title": "Ask HN with no external url",
                "url": None,
            },
        ]
    }
    captured = {}

    def fake_get(url, params=None, headers=None, timeout=None):
        captured["params"] = params
        return _FakeResponse(payload)

    monkeypatch.setattr(httpx, "get", fake_get)

    config = ProductConfig(product_name="Widget", domain_tags=["multi-agent systems"])
    candidates = HackerNewsSource().fetch(config)

    assert len(candidates) == 2
    assert candidates[0].id == "hn--123456"
    assert candidates[0].source == "https://example.com/post"
    assert candidates[1].source == "https://news.ycombinator.com/item?id=789"


def test_fetch_returns_empty_without_domain_tags() -> None:
    config = ProductConfig(product_name="Widget")

    assert HackerNewsSource().fetch(config) == []
