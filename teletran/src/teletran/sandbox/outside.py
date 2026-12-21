"""What the Builder may have from outside the sandbox without a person (PRD §14.3):
PyPI packages that exist and aren't brand new, and downloads from listed hosts.

A download is done by Teletran, not by the Builder's code, into the POC's .data/,
which the sandbox mounts read-only. What makes a URL risky is the URL itself (a
steered model can hide repo contents in a query string), which is why the hosts
are an allow-list of places whose request logs an attacker can't read.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable, Optional
from urllib.parse import unquote, urljoin, urlparse

import httpx

from ..agents.loop import ToolError
from ..agents.web_tools import USER_AGENT, _resolve, check_url

REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")
SAFE_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
MAX_REDIRECTS = 5


class OffList(ToolError):
    """A hop of the download is on a host outside sandbox.fetch_domains: a person decides."""

    def __init__(self, host: str) -> None:
        super().__init__(f"{host} isn't in sandbox.fetch_domains")
        self.host = host


def requirement_name(spec: str) -> str:
    match = REQUIREMENT_NAME.match(spec or "")
    if not match:
        raise ToolError(f"{spec!r} isn't a package name")
    return match.group(1)


def _pypi_get(url: str):
    return httpx.get(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                     timeout=30, follow_redirects=True)


def package_problem(spec: str, *, min_age_days: int, get: Callable = _pypi_get,
                    now: Optional[datetime] = None) -> Optional[str]:
    """Why this package must not be installed, or None. Small models invent plausible
    names, and attackers register exactly those ("slopsquatting"): a name that doesn't
    exist, or whose first release is days old, is refused."""
    name = requirement_name(spec)
    try:
        response = get(f"https://pypi.org/pypi/{name}/json")
    except httpx.HTTPError as exc:
        return f"PyPI couldn't be checked for {name!r} ({exc}); not installing an unchecked name"
    if response.status_code == 404:
        return f"{name!r} doesn't exist on PyPI. Check the exact name in the project's README or docs."
    if response.status_code != 200:
        return f"PyPI answered {response.status_code} for {name!r}; not installing an unchecked name"
    data = response.json()
    uploads = [file.get("upload_time_iso_8601") for files in (data.get("releases") or {}).values()
               for file in files if file.get("upload_time_iso_8601")]
    if not uploads:
        return f"{name!r} is on PyPI but has no released files"
    first = min(datetime.fromisoformat(u.replace("Z", "+00:00")) for u in uploads)
    age = ((now or datetime.now(timezone.utc)) - first).days
    if age < min_age_days:
        return (f"{name!r} first appeared on PyPI {age} day(s) ago, newer than min_package_age_days "
                f"({min_age_days}). Brand-new names are how slopsquatting works; use an established package.")
    return None


def host_allowed(url: str, domains: list[str]) -> bool:
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in (d.lower() for d in domains))


def download_name(url: str, filename: Optional[str]) -> str:
    name = (filename or "").strip() or unquote(PurePosixPath(urlparse(url).path).name)
    if not SAFE_FILENAME.match(name) or name in (".", ".."):
        raise ToolError(f"{name!r} isn't a usable file name: letters, digits, '.', '_' and '-' only, "
                        "no folders. Pass `filename`.")
    return name


def _stream(url: str, transport=None):
    client = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=60, transport=transport)
    return client, client.stream("GET", url, follow_redirects=False)


def download(url: str, data_dir: Path, *, domains: list[str], max_bytes: int, filename: Optional[str] = None,
             approved: bool = False, resolve=_resolve, transport=None) -> Path:
    """Downloads `url` into data_dir. Every hop, redirects included, must be a public
    http(s) address, and on a listed host unless a person approved this download."""
    name = download_name(url, filename)
    target = data_dir / name
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        check_url(current, resolve)
        if not approved and not host_allowed(current, domains):
            raise OffList(urlparse(current).hostname or "")
        client, stream = _stream(current, transport)
        with client, stream as response:
            if response.is_redirect:
                current = urljoin(current, response.headers.get("location", ""))
                continue
            if response.status_code != 200:
                raise ToolError(f"the download failed: HTTP {response.status_code} from {current}")
            data_dir.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(target.name + ".part")
            size = 0
            with partial.open("wb") as handle:
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        handle.close()
                        partial.unlink(missing_ok=True)
                        raise ToolError(f"the download is larger than sandbox.max_download_mb "
                                        f"({max_bytes // 1_000_000} MB)")
                    handle.write(chunk)
            partial.replace(target)
            return target
    raise ToolError(f"more than {MAX_REDIRECTS} redirects")
