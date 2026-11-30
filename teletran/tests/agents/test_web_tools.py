"""The Investigator's web tools: the one place Teletran follows a URL a stranger wrote.
A security boundary, so it is tested directly (PRD §9.3)."""

import httpx
import pytest

from teletran.agents.loop import ToolError
from teletran.agents.web_tools import WebTools, check_url

PUBLIC = "93.184.216.34"


def resolver(table: dict[str, str]):
    return lambda host, port: [table.get(host, PUBLIC)]


@pytest.mark.parametrize(
    ("url", "address", "message"),
    [
        ("http://localhost:8080/v1/models", "127.0.0.1", "private or local"),  # the local model server
        ("http://router.lan/admin", "192.168.1.1", "private or local"),
        ("http://metadata.internal/latest", "169.254.169.254", "private or local"),  # cloud metadata
        ("http://v6.example/", "::1", "private or local"),
        ("http://ten.example/", "10.0.0.5", "private or local"),
        ("file:///etc/passwd", PUBLIC, "only http and https"),
        ("ftp://example.org/x", PUBLIC, "only http and https"),
        ("https://user:pw@example.org/", PUBLIC, "credentials"),
    ],
)
def test_only_public_http_addresses_are_fetched(url, address, message) -> None:
    with pytest.raises(ToolError, match=message):
        check_url(url, lambda host, port: [address])


def test_a_redirect_to_a_private_address_is_refused_too() -> None:
    def fetch(url):
        if "public.example" in url:
            return httpx.Response(302, headers={"location": "http://inside.example/secret"}, request=httpx.Request("GET", url))
        raise AssertionError("the private address must never be requested")

    web = WebTools(fetch=fetch, resolve=resolver({"inside.example": "10.1.2.3"}))

    with pytest.raises(ToolError, match="private or local"):
        web.fetch_page({"url": "https://public.example/start"})
    assert web.fetched == []


def test_a_fetched_page_is_recorded_with_its_links_and_without_its_scripts() -> None:
    html = ('<html><head><title>Leaderboard</title><script>steal()</script></head><body>'
            '<table><tr><td>Tui</td><td>0.98</td></tr></table>'
            '<a href="/results/2026">results</a></body></html>')
    web = WebTools(fetch=lambda url: httpx.Response(200, headers={"content-type": "text/html"}, text=html,
                                                    request=httpx.Request("GET", url)),
                   resolve=resolver({}))

    page = web.fetch_page({"url": "https://celltracking.example/board"})

    assert "Tui | 0.98" in page and "steal" not in page
    assert web.fetched == ["https://celltracking.example/board"]
    assert "https://celltracking.example/results/2026" in web.seen


def test_a_compressed_page_is_read_once_decompressed() -> None:
    """Seen live: every gzip page failed with a DecodingError, because the rebuilt
    response kept Content-Encoding and httpx decompressed it twice."""
    import gzip

    from teletran.agents.web_tools import _default_fetch

    html = b"<html><body><p>" + b"Cell Tracking Challenge results. " * 20 + b"</p></body></html>"
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, headers={"content-type": "text/html", "content-encoding": "gzip"}, content=gzip.compress(html)))
    web = WebTools(fetch=lambda url: _default_fetch(url, transport), resolve=resolver({}))

    assert "Cell Tracking Challenge results." in web.fetch_page({"url": "https://celltracking.example/"})


def test_links_written_in_a_fetched_file_count_as_seen() -> None:
    """Seen live: papers cited in a repo's REFERENCES.md were refused as drill-down
    leads, because only links in HTML anchors were recorded."""
    def get(url, headers=None, label=""):
        request = httpx.Request("GET", url)
        if headers and headers.get("Accept") == "application/vnd.github.raw":
            return httpx.Response(200, text="# References\n- CellViT (https://arxiv.org/abs/2306.15350).", request=request)
        return httpx.Response(200, json={"type": "file", "name": "REFERENCES.md"}, request=request)

    web = WebTools(get=get, resolve=resolver({}))
    web.repo_file({"repo": "lab/tool", "path": "REFERENCES.md"})

    assert "https://arxiv.org/abs/2306.15350" in web.seen
