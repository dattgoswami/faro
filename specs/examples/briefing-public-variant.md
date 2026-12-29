# Briefing Public Variant ("Shareable Mode")

A future output mode that turns a span of daily briefings into a **public-facing compilation** — personal context stripped, items consolidated, claims flagged for verification. Not in the MVP; specified here so the data model keeps what this mode needs (briefings are retained forever; see `../04-safety-and-audit.md` retention rules).

Status: v0.1 draft — 2026-07-08

## Transformations from private → public

| Private briefing element | Public compilation treatment |
|---|---|
| Personal-relevance callouts (*"relevant to your work at ExampleCorp"*) | **Removed** |
| Second-person action prompts ("upgrade before July 9 if you use it") | **Removed** or rewritten third-person |
| "Needs your attention" section, Also received, run report | **Removed** (personal by definition) |
| Gmail deep links, sender/source metadata | **Removed** |
| Repeated coverage of one story across days | **Consolidated** into a single item |
| Item ordering | Regrouped into thematic sections |
| Unverified/rumor-grade claims | Moved to an **"Items Requiring Extra Verification"** list |

## Structure of the public compilation

1. **Title + date range** — "AI and Developer Tools Morning Briefing, June 24–July 6, 2026".
2. **Editorial note** — states it is an anonymized compilation and that claims should be independently verified before external publication.
3. **Executive Themes** — 4–6 bullets synthesizing the span (e.g. "Agentic AI is shifting from demos toward operational systems, with cost management, security governance, and auditability becoming first-order concerns").
4. **Thematic sections** — e.g. "Frontier Models, Policy, and Safety"; "Infrastructure, Chips, and AI Economics"; "Developer Tools, Coding Agents, and Platforms"; "Security and Governance Watchlist". Items keep the bold-lead + short-body form but in neutral, sourced-claim language ("reportedly", "the source described").
5. **Items Requiring Extra Verification Before Publication** — explicit list of high-stakes claims (valuations, acquisitions, benchmark numbers) that must be checked before sharing.

## Implementation sketch (post-MVP)

- Input: `briefings.markdown` rows for a date range (already structured; no re-fetching, no email content needed — works after body purge).
- One reduce-style LLM pass with a "depersonalize + consolidate + flag" prompt; verification-watchlist selection favors items whose stored source count is 1 or whose claims contain superlatives/dollar figures.
- Output: a markdown file (and optionally an email to self). Never auto-published anywhere — G2 applies: Faro delivers only to its owner.
