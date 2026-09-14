"""Phase 7c: the Product Brief, the scoring gate, and grounded scores (PRD §8.1)."""

import asyncio
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from teletran import brief
from teletran.config import DEFAULT_CONFIG_FILENAME, apply_brief_fields, load_config
from teletran.ledger import load_entry, save_entry
from teletran.mcp_server.server import build_server
from teletran.models import LedgerEntry, POCStatus

BRIEF_ARGS = {
    "what_it_does": "Counts widgets on assembly-line photos.",
    "current_approach": "Python and OpenCV thresholding.",
    "direction": "Moving to a learned detector.",
    "limitations": "Fails under glare.",
    "constraints": "Must run on a CPU-only edge box.",
    "sources": ["README.md", "docs/roadmap.md"],
    "domain_tags": ["widget detection", "edge inference"],
    "exclusions": ["face recognition"],
    "known_gaps": ["glare robustness"],
    "known_constraints": ["cpu only"],
}

GROUNDING = {
    "product_fit": "Targets the glare gap named in the brief.",
    "impact_for_product": "Fewer missed widgets on bright days.",
    "references": ["https://example.com/paper"],
}

COMMENTED_CONFIG = """# Widget product config -- hand-written note
schema_version: 1
product_name: Widget   # the product we watch
domain_tags:
- computer vision
exclusions: []
known_gaps: []
known_constraints: []
base_branch: main
"""


def _init_repo(root: Path, config_text: str = COMMENTED_CONFIG) -> Path:
    (root / DEFAULT_CONFIG_FILENAME).write_text(config_text, encoding="utf-8")
    return root


def _entry(entry_id: str) -> LedgerEntry:
    now = datetime.now(timezone.utc)
    return LedgerEntry(
        id=entry_id,
        title=f"Candidate {entry_id}",
        normalized_title=f"candidate {entry_id}",
        first_seen_at=now,
        last_seen_at=now,
        status=POCStatus.PENDING,
    )


def _call(server, name: str, arguments: dict) -> str:
    return asyncio.run(server.call_tool(name, arguments)).content[0].text


def _read(server, uri: str):
    return json.loads(list(asyncio.run(server.read_resource(uri)))[0].content)


def _score_args(candidate_id: str, **overrides) -> dict:
    return {
        "candidate_id": candidate_id,
        "relevance": 4,
        "impact": 3,
        "feasibility": 3,
        "time_to_signal": 3,
        **GROUNDING,
        **overrides,
    }


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


# --- drafting -----------------------------------------------------------------


def test_submit_product_brief_creates_a_draft(tmp_path: Path) -> None:
    server = build_server(_init_repo(tmp_path))

    result = _call(server, "submit_product_brief", BRIEF_ARGS)

    assert "drafted Product Brief v1" in result
    draft = brief.current_draft(tmp_path)
    assert draft.status == "draft"
    assert draft.proposed_config.domain_tags == ["widget detection", "edge inference"]
    assert brief.latest_approved(tmp_path) is None


def test_resubmitting_revises_the_same_draft(tmp_path: Path) -> None:
    server = build_server(_init_repo(tmp_path))
    _call(server, "submit_product_brief", BRIEF_ARGS)

    _call(server, "submit_product_brief", {**BRIEF_ARGS, "direction": "Moving to a learned detector on-device."})

    briefs = brief.list_briefs(tmp_path)
    assert [b.brief_version for b in briefs] == [1]
    assert briefs[0].direction.endswith("on-device.")


@pytest.mark.parametrize(
    "field,value,problem",
    [
        ("what_it_does", "   ", "what_it_does is required"),
        ("sources", [], "sources"),
        ("domain_tags", ["  "], "domain_tags"),
    ],
)
def test_incomplete_briefs_are_rejected_without_writing(tmp_path: Path, field, value, problem) -> None:
    server = build_server(_init_repo(tmp_path))

    result = _call(server, "submit_product_brief", {**BRIEF_ARGS, field: value})

    assert "error" in result
    assert problem in result
    assert brief.list_briefs(tmp_path) == []


def test_product_brief_resource_renders_the_draft_for_review(tmp_path: Path) -> None:
    server = build_server(_init_repo(tmp_path, COMMENTED_CONFIG + "brief:\n  interview: always\n"))
    _call(server, "submit_product_brief", BRIEF_ARGS)

    payload = _read(server, "poc-mas://product-brief")

    assert payload["approved"] is None
    assert payload["draft"]["brief_version"] == 1
    assert "## Where it's heading" in payload["draft_for_review"]
    assert payload["interview_mode"] == "always"
    assert "domain_tags" in payload["required"]


# --- approval -----------------------------------------------------------------


def test_approve_without_a_draft_is_refused(tmp_path: Path) -> None:
    server = build_server(_init_repo(tmp_path))

    assert "no draft" in _call(server, "approve_product_brief", {})


def test_approval_writes_config_in_place_keeping_comments(tmp_path: Path) -> None:
    server = build_server(_init_repo(tmp_path))
    _call(server, "submit_product_brief", BRIEF_ARGS)

    result = _call(server, "approve_product_brief", {"notes": "Looks right."})

    text = (tmp_path / DEFAULT_CONFIG_FILENAME).read_text(encoding="utf-8")
    assert "# Widget product config -- hand-written note" in text
    assert "# the product we watch" in text
    config = load_config(tmp_path / DEFAULT_CONFIG_FILENAME)
    assert config.domain_tags == ["widget detection", "edge inference"]
    assert config.exclusions == ["face recognition"]
    assert config.base_branch == "main"
    assert "approved Product Brief v1" in result
    assert "domain_tags: ['computer vision'] -> ['widget detection', 'edge inference']" in result
    approved = brief.latest_approved(tmp_path)
    assert approved.approval_notes == "Looks right."
    rendered = (tmp_path / "poc-results" / "product-brief.md").read_text(encoding="utf-8")
    assert rendered.startswith("# Product Brief — v1")


def test_approval_commits_brief_and_config_together_in_a_git_repo(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    _init_repo(tmp_path)
    _git(tmp_path, "add", DEFAULT_CONFIG_FILENAME)
    _git(tmp_path, "commit", "-q", "-m", "initial")
    head_before = _git(tmp_path, "rev-parse", "HEAD").strip()
    server = build_server(tmp_path)
    _call(server, "submit_product_brief", BRIEF_ARGS)

    result = _call(server, "approve_product_brief", {})

    assert "committed on main" in result
    assert _git(tmp_path, "log", "-1", "--format=%s").strip() == "Approve Product Brief v1"
    changed = set(_git(tmp_path, "show", "--name-only", "--format=", "HEAD").split())
    assert {"poc-mas.yaml", "poc-results/product-brief.md", "poc-results/briefs/v1.yaml"} <= changed
    assert brief.latest_approved(tmp_path).derived_from_commit == head_before


def test_approval_refuses_cleanly_when_ruamel_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An editable install made before ruamel.yaml was a dependency won't have it."""
    server = build_server(_init_repo(tmp_path))
    _call(server, "submit_product_brief", BRIEF_ARGS)
    monkeypatch.setitem(sys.modules, "ruamel.yaml", None)

    result = _call(server, "approve_product_brief", {})

    assert "ruamel.yaml" in result
    assert brief.latest_approved(tmp_path) is None
    assert (tmp_path / DEFAULT_CONFIG_FILENAME).read_text(encoding="utf-8") == COMMENTED_CONFIG


def test_config_write_back_preserves_crlf_line_endings(tmp_path: Path) -> None:
    path = tmp_path / DEFAULT_CONFIG_FILENAME
    path.write_bytes(COMMENTED_CONFIG.replace("\n", "\r\n").encode("utf-8"))

    apply_brief_fields(path, {"domain_tags": ["widget detection"]})

    raw = path.read_bytes()
    assert b"\r\n" in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")


# --- the gate and grounded scores ---------------------------------------------


def test_scoring_is_refused_until_a_brief_is_approved(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1"))
    server = build_server(repo)
    _call(server, "submit_product_brief", BRIEF_ARGS)  # a draft alone doesn't unlock scoring

    result = _call(server, "submit_score", _score_args("c1"))

    assert "no approved Product Brief" in result
    assert load_entry(repo, "c1").status == POCStatus.PENDING


@pytest.mark.parametrize(
    "override",
    [{"product_fit": "  "}, {"impact_for_product": ""}, {"references": []}, {"references": ["  "]}],
)
def test_scores_must_be_grounded(tmp_path: Path, override: dict) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1"))
    server = build_server(repo)
    _call(server, "submit_product_brief", BRIEF_ARGS)
    _call(server, "approve_product_brief", {})

    result = _call(server, "submit_score", _score_args("c1", **override))

    assert "must be filled in" in result
    assert load_entry(repo, "c1").status == POCStatus.PENDING


def test_scores_record_their_grounding_and_brief_version(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1"))
    server = build_server(repo)
    _call(server, "submit_product_brief", BRIEF_ARGS)
    _call(server, "approve_product_brief", {})

    result = _call(server, "submit_score", _score_args("c1"))

    history = load_entry(repo, "c1").score_history[-1]
    assert "against brief v1" in result
    assert history.brief_version == 1
    assert history.score.product_fit == GROUNDING["product_fit"]
    assert history.score.references == GROUNDING["references"]


def test_scores_use_the_latest_approved_brief_not_a_pending_draft(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    save_entry(repo, _entry("c1"))
    save_entry(repo, _entry("c2"))
    server = build_server(repo)
    _call(server, "submit_product_brief", BRIEF_ARGS)
    _call(server, "approve_product_brief", {})
    _call(server, "submit_product_brief", {**BRIEF_ARGS, "direction": "Pivoting to defect detection."})

    _call(server, "submit_score", _score_args("c1"))
    _call(server, "approve_product_brief", {})
    _call(server, "submit_score", _score_args("c2"))

    assert load_entry(repo, "c1").score_history[-1].brief_version == 1
    assert load_entry(repo, "c2").score_history[-1].brief_version == 2


def test_legacy_scores_without_grounding_still_load(tmp_path: Path) -> None:
    path = tmp_path / "poc-results" / "ledger" / "old.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        "id: old\ntitle: Old\nnormalized_title: old\n"
        "first_seen_at: '2026-01-01T00:00:00Z'\nlast_seen_at: '2026-01-01T00:00:00Z'\n"
        "status: scored\nscore_history:\n"
        "- date: '2026-01-01T00:00:00Z'\n  weights_used: {relevance: 1.0}\n"
        "  score: {relevance: 3, impact: 3, feasibility: 3, time_to_signal: 3, "
        "weighted_total: 12, rationale: old}\n",
        encoding="utf-8",
    )

    entry = load_entry(tmp_path, "old")

    assert entry.score_history[0].brief_version is None
    assert entry.score_history[0].score.rationale == "old"
