"""Evidence gathered before review (PRD §9.2). Covers what it extracts and how a
failure is recorded; GitHub's own responses are faked."""

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from helpers import entry
from teletran.collector import evidence
from teletran.ledger import load_entry


@pytest.mark.parametrize(
    ("source", "summary", "expected"),
    [
        ("https://github.com/lab/tool", "", "lab/tool"),
        # Seen live: an abstract ending "available at https://github.com/hftsai/tui."
        ("https://europepmc.org/article/MED/1", "Code: https://github.com/hftsai/tui.", "hftsai/tui"),
        ("https://arxiv.org/abs/1", "see github.com/lab/tool.git for code", "lab/tool"),
        ("https://arxiv.org/abs/1", "https://github.com/topics/tracking", None),
        ("https://arxiv.org/abs/1", "no code", None),
    ],
)
def test_the_repo_is_found_in_the_url_or_the_abstract(source, summary, expected) -> None:
    assert evidence.repo_of(entry(source=source, summary=summary)) == expected


@pytest.mark.parametrize(
    ("source", "identifiers", "expected"),
    [
        ("https://europepmc.org/article/MED/42040257", {}, True),
        ("https://europepmc.org/article/PPR/123", {}, False),
        ("https://arxiv.org/abs/2601.00001", {}, False),
        ("https://doi.org/10.1/x", {"pmid": "1"}, True),
        ("https://doi.org/10.1/x", {}, None),
    ],
)
def test_peer_review_is_read_from_where_the_record_came_from(source, identifiers, expected) -> None:
    assert evidence.peer_review_of(entry(source=source, identifiers=identifiers)) is expected


def _github(routes: dict[str, object]):
    """A fake for collector.http.request: each path answers JSON, text, or a status."""

    def get(url, headers=None, label=""):
        path = url.removeprefix(evidence.API)
        answer = routes.get(path, 404)
        request = httpx.Request("GET", url)
        if isinstance(answer, int):
            response = httpx.Response(answer, request=request, headers={"x-ratelimit-remaining": "0"} if answer == 403 else {})
            raise httpx.HTTPStatusError("fake", request=request, response=response)
        if isinstance(answer, str):
            return httpx.Response(200, text=answer, request=request)
        return httpx.Response(200, json=answer, request=request)

    return get


def test_a_repo_is_read_for_traction_notebooks_files_readme_and_dependencies() -> None:
    get = _github({
        "/repos/lab/tool": {"html_url": "https://github.com/lab/tool", "stargazers_count": 3,
                            "pushed_at": "2026-03-22T22:03:59Z"},
        "/repos/lab/tool/languages": {"Jupyter Notebook": 900, "Python": 100},
        "/repos/lab/tool/contents": [{"name": "requirements.txt", "type": "file"}, {"name": "src", "type": "dir"}],
        "/repos/lab/tool/readme": "# Tool\nArchival release.",
        # Seen live: a requirements.txt starting with a byte-order mark.
        "/repos/lab/tool/contents/requirements.txt": "﻿trackastra==0.3\n",
    })

    found = evidence.fetch_repo("lab/tool", get)

    assert (found.stars, found.notebook_share) == (3, 0.9)
    assert found.files == ["requirements.txt", "src/"]
    assert "Archival release." in found.readme_excerpt
    assert found.dependencies_excerpt == "requirements.txt:\ntrackastra==0.3"


def test_a_missing_repo_is_a_recorded_problem_not_an_error() -> None:
    gathered = evidence.gather(entry(source="https://github.com/lab/gone"), _github({}))

    assert gathered.repo is None
    assert gathered.problems == ["github.com/lab/gone: HTTP 404"]


def test_a_spent_rate_limit_stops_the_pass_and_leaves_the_rest_for_next_run(tmp_path: Path) -> None:
    first = entry(tmp_path, "a", source="https://example.org/paper")  # no repo: no request
    second = entry(tmp_path, "b", source="https://github.com/lab/tool")
    third = entry(tmp_path, "c", source="https://example.org/other")

    gathered, warnings = evidence.gather_for(tmp_path, [first, second, third], _github({"/repos/lab/tool": 403}))

    assert gathered == 1 and "rate limit" in warnings[0]
    assert load_entry(tmp_path, "a").evidence is not None
    assert load_entry(tmp_path, "b").evidence is None and load_entry(tmp_path, "c").evidence is None
