"""Read-only web tools for the Investigator (PRD §9.3).

`fetch_page` is the one tool in Teletran that follows a URL a stranger wrote: a
candidate's README or abstract can link anywhere. So every hop, redirects included,
must be http(s) to a public address. Private, loopback and link-local addresses are
refused: otherwise a crafted link could make the Investigator read the local model
server at localhost:8080, a router admin page, or a cloud metadata endpoint, and
quote it into the committed ledger.

Residual risk, accepted for now: the name is resolved once for the check and again by
the HTTP client, so a DNS-rebinding host could answer differently the second time.
The tool is GET-only and read-only, which bounds what that could do.

Every URL a tool returns or fetches is recorded, so findings and drill-down
candidates can be checked against what the Investigator actually saw.
"""

from __future__ import annotations

import ipaddress
import re
import os
import socket
from html.parser import HTMLParser
from typing import Callable, Optional
from urllib.parse import urljoin, urlsplit

import httpx

from ..collector.http import request
from .loop import Tool, ToolError, object_schema

MAX_PAGE_BYTES = 2_000_000
MAX_PAGE_CHARS = 8_000
MAX_LINKS = 40
MAX_REDIRECTS = 4
MAX_FILE_CHARS = 12_000
SEARCH_RESULTS = 8
USER_AGENT = "teletran-investigator/0.1 (read-only research agent)"
GITHUB_API = "https://api.github.com"
EUROPEPMC_SEARCH_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
URL_IN_TEXT = re.compile(r"https?://[^\s<>\"'`]+")

Resolver = Callable[[str, int], list[str]]


def _resolve(host: str, port: int) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def check_url(url: str, resolve: Resolver = _resolve) -> str:
    """The URL, if it is http(s) to a public address; a ToolError otherwise."""
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https"):
        raise ToolError(f"only http and https URLs can be fetched, not {parts.scheme or 'no scheme'!r}")
    if not parts.hostname:
        raise ToolError(f"{url!r} has no host")
    if parts.username or parts.password:
        raise ToolError("URLs with credentials in them are not fetched")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        addresses = resolve(parts.hostname, port)
    except (OSError, UnicodeError) as exc:
        raise ToolError(f"{parts.hostname} does not resolve: {exc}") from exc
    if not addresses:
        raise ToolError(f"{parts.hostname} does not resolve")
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if not ip.is_global or ip.is_multicast:
            raise ToolError(f"{parts.hostname} resolves to a private or local address ({ip}); "
                            "only public sites can be fetched")
    return parts.geturl()


class _Text(HTMLParser):
    """Visible text and links from HTML. Good enough for READMEs, abstracts and
    leaderboards; JavaScript-rendered pages come back nearly empty, and say so."""

    SKIP = {"script", "style", "noscript", "svg", "head"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table"}

    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base, self.parts, self.links, self.title = base, [], [], ""
        self._skip, self._in_title = 0, False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if href.startswith(("http://", "https://", "/")) and len(self.links) < MAX_LINKS:
                link = urljoin(self.base, href)
                if link not in self.links:
                    self.links.append(link)

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_data(self, data):
        if self._in_title:
            self.title += data.strip()
        elif not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        lines = [" ".join(line.split()) for line in "".join(self.parts).splitlines()]
        return "\n".join(line for line in lines if line)


Fetcher = Callable[..., httpx.Response]


def _default_fetch(url: str, transport: Optional[httpx.BaseTransport] = None) -> httpx.Response:
    with httpx.Client(timeout=20.0, follow_redirects=False, headers={"User-Agent": USER_AGENT},
                      transport=transport) as client:
        with client.stream("GET", url) as response:
            body = b""
            for chunk in response.iter_bytes():  # already decompressed
                body += chunk
                if len(body) > MAX_PAGE_BYTES:
                    break
            # Seen live: keeping Content-Encoding made httpx decompress the decompressed
            # body again, and every gzip page failed with a DecodingError.
            headers = {k: v for k, v in response.headers.items()
                       if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")}
            return httpx.Response(response.status_code, headers=headers,
                                  content=body[:MAX_PAGE_BYTES], request=response.request)


class WebTools:
    def __init__(self, fetch: Fetcher = _default_fetch, resolve: Resolver = _resolve, get: Fetcher = request) -> None:
        self._fetch, self._resolve, self._get = fetch, resolve, get
        self.fetched: list[str] = []
        """Pages actually read. Findings may cite only these (and search results)."""
        self.seen: list[str] = []
        """Every URL a tool showed the model: fetched pages, links, search results."""

    def _saw(self, *urls: str) -> None:
        for url in urls:
            if url and url not in self.seen:
                self.seen.append(url)

    def _saw_in(self, text: str) -> None:
        """URLs written in a page or file the model read count as seen: a paper cited in
        a repo's REFERENCES.md is a real lead (seen live)."""
        self._saw(*[u.rstrip(".,;:)]>'\"") for u in URL_IN_TEXT.findall(text)])

    # ------------------------------------------------------------------ tools

    def fetch_page(self, args: dict) -> str:
        url = check_url(args.get("url", ""), self._resolve)
        for _ in range(MAX_REDIRECTS + 1):
            try:
                response = self._fetch(url)
            except httpx.HTTPError as exc:
                raise ToolError(f"{url} could not be fetched: {type(exc).__name__}") from exc
            if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("location"):
                url = check_url(urljoin(url, response.headers["location"]), self._resolve)
                continue
            break
        else:
            raise ToolError(f"more than {MAX_REDIRECTS} redirects; stopped")
        if response.status_code >= 400:
            raise ToolError(f"{url} answered HTTP {response.status_code}")
        kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind and not (kind.startswith("text/") or kind in ("application/json", "application/xhtml+xml", "application/xml")):
            raise ToolError(f"{url} is {kind}, which this tool can't read")
        self.fetched.append(url)
        self._saw(url)
        body = response.text
        if "html" in kind or body.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
            parser = _Text(url)
            parser.feed(body)
            text, links, title = parser.text(), parser.links, parser.title
            self._saw(*links)
            if len(text) < 200:
                text += "\n[Very little text: the page may be rendered by JavaScript, which this tool can't run.]"
        else:
            text, links, title = body, [], ""
        self._saw_in(text)
        clipped = text if len(text) <= MAX_PAGE_CHARS else text[:MAX_PAGE_CHARS] + f"\n[... {len(text) - MAX_PAGE_CHARS} more characters]"
        out = [f"URL: {url}"] + ([f"Title: {title}"] if title else []) + ["", clipped]
        if links:
            out += ["", "Links:"] + links
        return "\n".join(out)

    def _github(self, path: str, raw: bool = False) -> httpx.Response:
        headers = {"Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json"}
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return self._get(f"{GITHUB_API}{path}", headers=headers, label="GitHub (Investigator)")

    def repo_file(self, args: dict) -> str:
        repo = (args.get("repo") or "").strip().strip("/")
        path = (args.get("path") or "").strip().strip("/")
        if repo.count("/") != 1 or ".." in repo or ".." in path:
            raise ToolError("repo must be 'owner/name', and path relative to the repo root")
        url = f"https://github.com/{repo}" + (f"/blob/HEAD/{path}" if path else "")
        try:
            listing = self._github(f"/repos/{repo}/contents/{path}").json()
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code if exc.response is not None else "?"
            raise ToolError(f"{repo}/{path or ''}: HTTP {code}") from exc
        self.fetched.append(url)
        self._saw(url)
        if isinstance(listing, list):
            names = [item.get("name", "") + ("/" if item.get("type") == "dir" else "") for item in listing if isinstance(item, dict)]
            return f"{repo}/{path}\n" + "\n".join(names[:200])
        text = self._github(f"/repos/{repo}/contents/{path}", raw=True).text.lstrip("﻿")
        self._saw_in(text)
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS] + f"\n[... {len(text) - MAX_FILE_CHARS} more characters]"
        return f"{url}\n{text}"

    def search(self, args: dict) -> str:
        query = (args.get("query") or "").strip()
        where = (args.get("where") or "github").strip().lower()
        if not query:
            raise ToolError("a query is required")
        try:
            if where == "github":
                items = self._github_search(query)
            elif where == "papers":
                items = self._paper_search(query)
            else:
                raise ToolError("where must be 'github' or 'papers'")
        except httpx.HTTPError as exc:
            raise ToolError(f"search failed: {type(exc).__name__}") from exc
        self._saw(*[item["url"] for item in items])
        if not items:
            return "no results"
        return "\n".join(" · ".join(f"{k}: {v}" for k, v in item.items() if v not in (None, "")) for item in items)

    def _github_search(self, query: str) -> list[dict]:
        from urllib.parse import quote

        payload = self._github(f"/search/repositories?q={quote(query)}&sort=stars&order=desc&per_page={SEARCH_RESULTS}").json()
        return [{"url": item.get("html_url"), "stars": item.get("stargazers_count"),
                 "last_push": (item.get("pushed_at") or "")[:10], "description": (item.get("description") or "")[:200]}
                for item in payload.get("items", [])]

    def _paper_search(self, query: str) -> list[dict]:
        payload = self._get(EUROPEPMC_SEARCH_URL, params={"query": query, "format": "json", "pageSize": SEARCH_RESULTS,
                                                         "resultType": "lite"}, label="Europe PMC (Investigator)").json()
        results = []
        for record in payload.get("resultList", {}).get("result", []):
            archive, raw_id = record.get("source") or "MED", record.get("id") or ""
            results.append({"url": f"https://europepmc.org/article/{archive}/{raw_id}", "title": record.get("title"),
                            "venue": record.get("journalTitle") or ("preprint" if archive == "PPR" else ""),
                            "year": record.get("pubYear"), "cited_by": record.get("citedByCount")})
        return results

    def tools(self) -> list[Tool]:
        return [
            Tool("fetch_page", "Fetch a public web page (http/https) and return its text and links.",
                 object_schema({"url": {"type": "string"}}), self.fetch_page),
            Tool("repo_file", "List a directory or read a file in a public GitHub repo. Empty path = the root.",
                 object_schema({"repo": {"type": "string", "description": "owner/name"},
                                "path": {"type": "string", "description": "Path in the repo; '' for the root"}},
                               required=["repo"]), self.repo_file),
            Tool("search", "Search GitHub repos or published papers (Europe PMC) by method or tool name.",
                 object_schema({"query": {"type": "string"},
                                "where": {"type": "string", "enum": ["github", "papers"]}}), self.search),
        ]
