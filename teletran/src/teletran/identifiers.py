"""Stable identifiers for a piece of work, and how to normalise them.

Since seven venues went live, the same paper commonly arrives four times: an arXiv
preprint, the OpenAlex record for the published version, the Semantic Scholar entry
and the Europe PMC record. Title matching alone doesn't collapse them -- titles are
retitled, subtitled, bracketed and re-encoded between venues -- so identifiers do it.

Normalisation is the whole game. "10.1109/ICCV.2023.00371",
"https://doi.org/10.1109/iccv.2023.00371" and "doi:10.1109/ICCV.2023.00371" are one
DOI, and two entries that disagree about that are two rows for one paper.

What this deliberately does NOT do is match a preprint against its published
version. Measured against the live APIs: the published record carries the
publisher's DOI and not the arXiv id, and a Europe PMC preprint carries its own
preprint DOI rather than the eventual journal one. There is no shared identifier to
join on, so that case stays out of scope rather than being faked with similarity.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

DOI = "doi"
ARXIV = "arxiv"
PMID = "pmid"

# doi: preferred, then arxiv:, then pmid: -- most durable and most widely resolvable
# first. This order decides `canonical`, never storage: the entry id never changes.
CANONICAL_ORDER = (DOI, ARXIV, PMID)

_DOI_PATTERN = re.compile(r"\b(10\.\d{4,9}/[-._;()/:a-z0-9]+)", re.IGNORECASE)
_ARXIV_PATTERN = re.compile(r"\b(\d{4}\.\d{4,5})(v\d+)?\b")
_OLD_ARXIV_PATTERN = re.compile(r"\b([a-z-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?\b")
_PMID_PATTERN = re.compile(r"^\d{6,9}$")


def normalise_doi(raw: str) -> str | None:
    """Reduce any way of writing a DOI to its bare, lowercased form."""
    match = _DOI_PATTERN.search((raw or "").strip())
    if not match:
        return None
    # Trailing punctuation is common when a DOI is lifted out of prose.
    return match.group(1).rstrip(".,;)").lower()


def normalise_arxiv(raw: str) -> str | None:
    """A bare arXiv id, without the version suffix.

    Versions are dropped deliberately: v1 and v3 of a preprint are the same work, and
    a ledger that treats them as different candidates would re-triage every revision.
    """
    text = (raw or "").strip()
    match = _ARXIV_PATTERN.search(text) or _OLD_ARXIV_PATTERN.search(text)
    return match.group(1).lower() if match else None


def normalise_pmid(raw: str) -> str | None:
    text = (raw or "").strip()
    return text if _PMID_PATTERN.match(text) else None


NORMALISERS = {DOI: normalise_doi, ARXIV: normalise_arxiv, PMID: normalise_pmid}


def clean(identifiers: dict[str, str]) -> dict[str, str]:
    """Normalise a source's raw identifiers, dropping anything unrecognisable."""
    cleaned = {}
    for kind, raw in (identifiers or {}).items():
        normalise = NORMALISERS.get(kind.lower())
        if normalise is None or not raw:
            continue
        value = normalise(str(raw))
        if value:
            cleaned[kind.lower()] = value
    return cleaned


def canonical_of(identifiers: dict[str, str]) -> str | None:
    """The best available name for this work, as "kind:value"."""
    for kind in CANONICAL_ORDER:
        value = (identifiers or {}).get(kind)
        if value:
            return f"{kind}:{value}"
    return None


def shared_identifier(left: dict[str, str], right: dict[str, str]) -> str | None:
    """The identifier two records agree on, if any.

    Exact equality only. A wrong merge is unrecoverable in a way a missed one isn't.
    """
    for kind, value in (left or {}).items():
        if value and (right or {}).get(kind) == value:
            return f"{kind}:{value}"
    return None


def derive_from_entry_id(entry_id: str) -> dict[str, str]:
    """What an existing entry's id already tells us, with no network at all.

    Every source encodes one identifier in the id it mints, which is what makes an
    offline reindex of an old ledger worth having: `arxiv--2304.02643` is an arXiv id,
    and `epmc--MED-42531392` is a PMID, because a Europe PMC MED record's id *is* the
    PMID (verified against the API, 2026-09-20).
    """
    if entry_id.startswith("arxiv--"):
        value = normalise_arxiv(entry_id[len("arxiv--") :])
        return {ARXIV: value} if value else {}
    if entry_id.startswith("epmc--MED-"):
        value = normalise_pmid(entry_id[len("epmc--MED-") :])
        return {PMID: value} if value else {}
    return {}


def derive_from_url(url: str) -> dict[str, str]:
    """Identifiers hiding in a stored source URL.

    OpenAlex entries point at https://doi.org/... , and arXiv entries at an abs link,
    so an old ledger yields most of its DOIs without a single request.
    """
    if not url:
        return {}
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if "doi.org" in host:
        value = normalise_doi(parts.path)
        return {DOI: value} if value else {}
    if "arxiv.org" in host:
        value = normalise_arxiv(parts.path)
        return {ARXIV: value} if value else {}
    if "europepmc.org" in host and "/article/MED/" in parts.path:
        value = normalise_pmid(parts.path.rsplit("/", 1)[-1])
        return {PMID: value} if value else {}
    return {}


def derive_offline(entry_id: str, url: str) -> dict[str, str]:
    """Everything derivable without asking anyone. The url wins where both answer."""
    return {**derive_from_entry_id(entry_id), **derive_from_url(url)}
