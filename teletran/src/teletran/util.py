"""Small shared text helpers."""

from __future__ import annotations

import re


def slugify(text: str, max_length: int = 40) -> str:
    lowered = text.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    return slug[:max_length].rstrip("-") or "poc"
