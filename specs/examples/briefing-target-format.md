# Briefing Target Format (Normative)

This file is the **rendering target** for Faro's daily briefing. Every company, product and email in the example is invented. Renderer snapshot tests (see `../09-evaluation.md`) assert structural conformance to this file.

Status: v0.1 normative — 2026-07-08

## Format rules

These are requirements on the renderer and the digest/attention stages, not suggestions:

1. **Section order is fixed**: Needs your attention → configured news sections (default: "AI Industry Developments", "Software Engineering and Developer Tools") → Also received → run-report footer. Attention comes first because surfacing missable items is the product's mission.
2. **News items** are a **bold lead** (a headline-like clause, ≤120 chars) followed by a 1–3 sentence body in plain prose. No nested bullets, no sub-headings inside items.
3. **Personal-relevance callouts** are italicized, appear on their own line after the body, and name the user's project/context explicitly (e.g. *Directly relevant to your work at ExampleCorp.*). They appear **only** when the interest profile genuinely matches — absence is the default, forced relevance is worse than none.
4. **Action prompts** carry a concrete date or deadline whenever one exists ("upgrade before July 9 if you're using it", "full backport hits July 16").
5. **Source attribution** per item, parenthesized at the end: `(via TLDR, The Neuron)`. A story covered by several newsletters appears **once**, with all sources cited.
6. **Attention items** each carry: bold lead with the deadline/amount inline, a one-line "Why surfaced" rationale, and an `[Open in Gmail]` deep link (`rfc822msgid:` search URL). Cap ~7 items; order by importance score.
7. **Also received** is a single paragraph of `·`-separated one-liners — glanceable, not a list.
8. **Run report footer** is always present: counts (fetched → newsletters → stories → after dedupe), skipped/suppressed accounting, providers used, token totals. Degraded-mode and conservation warnings surface here.
9. Everything is composed by the renderer from **structured fields**; LLM output is never rendered as raw markdown/HTML (see `../04-safety-and-audit.md`, G3).
10. Subject line: `Faro — <Ddd>, <Mon D>: <N> need attention · <M> stories`. Plaintext part mirrors the same structure.

---

## Exemplar (rendering target)

Subject: `Faro — Mon, Jul 6: 2 need attention · 14 stories`

# Faro — Monday, July 6

## Needs your attention (2)

- **Northwind API retires its v1 endpoint on July 9 — you have 3 days to migrate.** The v2 endpoint is already live.
  Why surfaced: explicit deadline <7d; your profile lists Northwind in the Aurora stack. [Open in Gmail]
- **Cloud hosting invoice #1042 due July 11 ($43.20).** Auto-pay is not enabled on this account.
  Why surfaced: invoice with due date <7d; sender passes DMARC. [Open in Gmail]

## AI Industry Developments

**Example Labs releases Lumen 2, a small open-weight model** — it runs on a laptop and ships under a permissive license. The lab says it matches last year's larger models on coding tasks; no independent results yet. (via Model Weekly, The Daily Prompt)

**Contoso AI cuts inference prices by half** — the change applies to all tiers from July 15.
*Worth checking if you're paying the old rate.* (via The Daily Prompt)

*(12 more items in a real briefing)*

## Software Engineering and Developer Tools

**Fabrikam adds branch previews to its MCP hosting** — each pull request now gets its own server address, with built-in auth.
*Directly relevant to your work at ExampleCorp — the Aurora tools need this.* (via Dev Digest)

## Also received (12)

Bank statement ready · 3 code review notifications · Newsletter receipt ($8) · 2 calendar invites auto-added · Deploy succeeded · 2 promotional (suppressed senders excluded)

---
*Faro run report: 118 fetched · 14 newsletters → 39 stories → 14 after dedupe · 1 item skipped (oversize, listed above) · providers: groq/llama-3.3-70b + gemini/gemini-flash · tokens 187k in / 16k out · all items accounted for.*

---

## What the LLM produces vs. what the renderer composes

| Element | Producer |
|---|---|
| Bold lead, body sentences, relevance note, action note | Digest stage (structured `BriefingItem` fields, length-capped strings) |
| "Why surfaced" rationale | Attention stage (LLM polishes wording of deterministic signals) |
| Section headers, ordering, bullets, bold/italic markup, links, footer | Renderer (Jinja2, autoescaped — LLM text is inserted as escaped content) |
| Gmail deep links | Renderer, from stored `rfc822_message_id` |
| Counts in subject + footer | Renderer, from run stats (never LLM-generated) |
