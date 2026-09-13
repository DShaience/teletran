"""Small shared text helpers."""

from __future__ import annotations

import re

# Entry ids become filesystem path components (ledger files, poc-results/<id>/,
# worktree directories), and they arrive from two untrusted directions: external
# API responses the Collector parses, and candidate_id arguments the driving
# agent passes to MCP tools. Constrain them to a conservative allowlist so a
# crafted id can't traverse out of the repo.
ENTRY_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")


class InvalidEntryIdError(ValueError):
    """An entry id isn't safe to use as a filesystem path component."""


def is_valid_entry_id(entry_id: str) -> bool:
    return bool(ENTRY_ID_PATTERN.match(entry_id))


def validate_entry_id(entry_id: str) -> str:
    if not is_valid_entry_id(entry_id):
        raise InvalidEntryIdError(
            f"invalid entry id {entry_id!r}: must start with a letter or digit and "
            "contain only letters, digits, '.', '_' or '-'"
        )
    return entry_id


def slugify(text: str, max_length: int = 40) -> str:
    lowered = text.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    return slug[:max_length].rstrip("-") or "poc"
