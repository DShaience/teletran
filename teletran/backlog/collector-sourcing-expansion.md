---
area: collector
status: agreed, not yet built
size: large
raised: 2026-09-18, after researching how other agent systems find new work
---

# New sources, agent-proposed candidates, and a per-run sources table

## Problem

Two findings point the same way. First, every source defect across three trials
came from an undocumented API behaviour — Hacker News quoted negatives returning
zero, arXiv's 429s, GitHub's five-operator cap, GitHub's `-"phrase"` matching
nothing silently. Writing our own client per source means re-learning each
vendor's dialect one trial at a time. Second, and more important: the trial's
candidates were generically on-topic but never domain-specific, because GitHub
and arXiv are the wrong venues for a biomedical imaging product. The ranking was
never the problem; the venues were.

Measured while researching this: OpenAlex's embedding search returned genuinely
domain-specific 2026 work for a narrow chromosome-imaging query, where GitHub
keyword search kept returning generic computer vision.

## Proposed

- **`propose_candidates`**, an MCP tool that lets the driving agent submit what
  it found using whatever search tools it already has, recording provenance
  (tool, query, raw fields) and verified mechanically by Teletran. It
  *complements* the Collector's unattended baseline rather than replacing it:
  agent-generated ideas cluster near their starting point, so the baseline must
  not itself be agent-generated.
- **New model-free sources:** OpenAlex (embedding search; free key required by
  them since February 2026), Europe PMC (no key, covers PubMed plus the bio
  preprint servers — this also covers the PRD §20 bioRxiv item), Semantic
  Scholar (unauthenticated with backoff; they no longer issue keys to
  third-party apps), and arXiv via its daily category feeds instead of the query
  API.
- **A Collector-side relevance signal** stored on each candidate, separate from
  the agent's inferred score. This is the structural answer to the trial's
  accountability finding: the ledger should distinguish what was found
  mechanically from what an agent concluded.
- **The Product Brief proposes its own venues** — which sources, and which arXiv
  categories — approved at the same gate as the tags. A disabled source stays
  visible with its reason, so a blind spot can't form silently.
- **A per-run sources table**: which sources ran, and which supported ones aren't
  configured and what each would buy. Visibility, and discoverability of what
  else is available.

## Stays optional

- Third-party search backends (an MCP server or CLI that already wraps 20+ paper
  sources) are an optional, flagged source, never a hard dependency.
- Paid vendors (Exa, Parallel, Valyu) are opt-in only and documented as such:
  they cost money, send the brief's terms to a third party, and put a model in
  the loop on their side.

## Constraint

No key ever becomes required, and Teletran still never calls a model.

## Related

`cli-per-user-credential-config.md` — worth doing *first*, since OpenAlex is the
first source that can't run without a key and will be this feature's first real
customer.
