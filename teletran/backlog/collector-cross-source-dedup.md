---
area: collector
status: agreed, in progress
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

## Measured in live use, and the result is uncomfortable

Built and then run against four paper venues (2026-09-20), 46 candidates a run:

| Run | Result |
|---|---|
| First | 45 new, 1 duplicate — matched by **title**, not by identifier |
| Second, same query | 0 new, 46 duplicates — 45 by **same id**, 2 by **same title**, **0 by identifier** |

Identifier capture works: 45 of 45 entries carry one (35 DOIs, 14 PMIDs, 12 arXiv
ids). The join itself has never fired.

The premise — "one paper occupies four ledger rows" — was inferred from an
85-candidate run and never measured. Measured, the four venues return almost
disjoint sets: each ranks differently (OpenAlex by embedding similarity, Semantic
Scholar by its own relevance, Europe PMC over TITLE_ABS, arXiv by recency) over
partly different corpora, and each returns about a dozen results. Repeats across
runs were already caught by the entry id, because a source mints the same id for
the same work every time.

**So the claim that dedup was "the actual token problem" was wrong.** The real
cost is the volume of *distinct* candidates per run, which this doesn't touch.
What this is: cheap insurance for the case where the same work arrives from a
venue it didn't come from last time, plus `canonical` as a meaningful name for a
work, plus the offline reindex path. Worth keeping at its cost; not worth the
justification originally given for it.

## Scope, measured rather than assumed

Probed against the live APIs on 2026-09-20:

- OpenAlex carries a DOI on every record and a PMID on biomedical ones; Europe
  PMC carries a DOI and, for `MED` records, an id that **is** the PMID; Semantic
  Scholar's `externalIds` carries DOI, ArXiv and PubMed together, which makes it
  the natural bridge.
- **The published record does not carry the preprint's identifier.** OpenAlex's
  "Segment Anything" holds the ICCV DOI, not the arXiv id; Europe PMC preprints
  hold their own preprint DOI, not the eventual journal one.

So this solves *the same record appearing in several databases*, which is the
bulk of the duplication now that three paper sources run. It does **not** solve
*the same work in different versions* (preprint vs published), which is a
different problem and mostly unsolvable mechanically. Title matching stays as the
fallback it is today.

## Decisions (2026-09-20)

**Identity is separate from canonical identity.** The entry id is a filename, a
worktree path, a report directory and part of a branch name; its only job is to
be stable, so **first seen wins and it is never renamed**. What the work *is*
lives in a `canonical` field (`doi:` preferred, then `arxiv:`, then `pmid:`).
Renaming entries instead would mean moving ledger files and report directories,
renaming live branches and worktrees, and leaving every prior `poc-results`
commit pointing at an id that no longer exists — a great deal of moving parts to
make a filename prettier.

| Field | Rule on a merge |
|---|---|
| `id`, `first_seen_at` | Frozen forever |
| `title` | Frozen. `normalized_title` is the dedup key, so a mutable title would stop an entry matching its own duplicates. Alternate titles live in `also_seen` |
| `summary` | Upgraded **only when currently empty** |
| `source` | Upgraded **only to a DOI link**, which is the more durable address |
| `identifiers`, `also_seen` | Accumulate |

"Take the longer summary" was rejected: it makes the same entry rewrite
differently depending on which venue answered first that day. "Only when empty"
is deterministic and fixes the case that matters, where an arXiv or GitHub entry
arrived with nothing to score against.

**Schema 3 → 4**, three optional fields: `identifiers`, `canonical`, `also_seen`.
The bump is not because new files break old readers — pydantic ignores unknown
fields — but the reverse: an older install would load an entry, silently drop the
new fields and write it back, losing data. The version gate turns silent loss
into a refusal.

**Merging is recorded, not reversible by tool.** Today a duplicate vanishes into
a counter; now the sighting is kept with its id, URL and provenance, so a wrong
merge is detectable and recoverable by hand. A `split_candidate` tool waits until
someone actually hits a wrong DOI. The guard that matters more: **merge only on
exact identifier equality after normalisation, never on fuzzy similarity** — a
wrong merge is unrecoverable in a way a missed one is not.

**Never merge across kinds.** A GitHub repo implementing a paper is not a
duplicate of it: you can build on either, and they have different feasibility.
(Treating it as a *feasibility signal* is a separate item.)

## Upgrading existing entries

Entries upgrade lazily — a v3 entry becomes v4 whenever something rewrites it —
and nothing is ever mutated on read.

`teletran reindex` fills in what can be derived **offline**, with no network: the
entry id already encodes an identifier in every case (`arxiv--2304.02643`,
`epmc--MED-42531392` → PMID, `oa--W…`, `s2--…`), and a stored `source` URL is
frequently the DOI itself. `--dry-run` lists what would change.

`collect` offers it, and only when it would actually do something: the check runs
the derivation in dry-run and stays silent unless entries would *gain*
identifiers. Otherwise a ledger full of GitHub and Hacker News entries — which
will never have a DOI — would nag forever.

Network back-fill of DOIs is deferred: a request per entry to enrich candidates
that in most cases will never be scored again.
