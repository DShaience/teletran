---
area: collector
status: open
size: small
raised: 2026-09-20, while deciding whether Teletran needs a memory system
---

# Collapse the same work arriving from several sources

## Problem

Since Phase 8b a single run queries seven venues, and the same piece of work
commonly appears in four of them: an arXiv preprint, the OpenAlex record for the
published version, the Semantic Scholar entry, and the Europe PMC record —
sometimes with a GitHub repo for the code as well.

Dedup today is `normalize_title` plus an exact match on the normalised string
(`collector/dedup.py`). That catches an identical title and nothing else. Real
divergence between venues defeats it routinely: a preprint retitled before
publication, a subtitle present in one record and not another, bracketed
translations (`[Study of a patient with...]`), LaTeX or HTML entities in one feed
and Unicode in the next.

The result is one thing occupying four ledger rows, four triage decisions and
four scoring round-trips.

## Why this and not a memory system

This was the first thing considered when asking whether Teletran needed
retrieval, and it turned out to be the *actual* token problem. Nothing currently
reads the whole ledger, so lookup costs nothing. What costs is triaging eighty
candidates a run, a meaningful share of which are the same work counted several
times. Dedup is also mechanical, which retrieval-by-similarity is not.

## Design sketch

Match on identifiers rather than text:

- DOI — Europe PMC, OpenAlex, Semantic Scholar and Crossref all carry it.
- arXiv id — the arXiv source directly; the others expose it (`externalIds`,
  OpenAlex ids).
- PMID — Europe PMC and Semantic Scholar.

Candidates would need to carry an `identifiers` map, which sources fill where the
API provides one. Dedup then joins on any shared identifier before falling back
to today's title match.

A merged sighting should not be discarded silently. The surviving entry should
record that the same work was also seen in another venue, with that venue's own
provenance — which venue found it first, and what each one's signal said, is
exactly the kind of thing Phase 10 exists to keep.

## Ruled out

Semantic dedup. PRD §6 deliberately leaves that to the driving agent, and the
reasons still hold: it needs a model, and a fuzzy merge is unrecoverable — two
genuinely different papers silently collapsed into one entry is worse than two
rows for one paper.

## Open questions

- Which identifier is canonical when several are present, and which entry id
  survives a merge (the first seen, or the most authoritative venue?).
- Does merging need a schema bump for `identifiers` and the extra sightings?
  Probably 3 → 4, on the same terms as before: optional fields only.
- Should a merge be reversible, in case two records share a wrong DOI?
