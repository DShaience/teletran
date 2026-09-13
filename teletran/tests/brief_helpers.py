"""Most scoring tests just need *an* approved brief, because submit_score is gated on
one (PRD §8.1)."""

from pathlib import Path

from teletran.brief import ProposedConfig, approve, save_draft


def approve_minimal_brief(repo_root: Path, domain_tags: list[str] | None = None) -> None:
    save_draft(
        repo_root,
        what_it_does="A widget pipeline.",
        current_approach="Python, rules-based.",
        direction="Adding learned models.",
        limitations="Slow on large inputs.",
        constraints="Runs on CPU only.",
        interview_notes="",
        sources=["README.md"],
        proposed_config=ProposedConfig(domain_tags=domain_tags or ["widgets"]),
    )
    approve(repo_root)
