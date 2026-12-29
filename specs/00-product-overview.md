# 00 — Product Overview

What Faro is, who it serves, what "good" means, and what it deliberately refuses to be. Every other spec inherits this document's definitions; when a downstream spec conflicts with this one, this one wins until the decision ledger in [01-architecture.md](01-architecture.md) says otherwise.

Status: v0.1 draft — 2026-07-08

## 1. Problem

The user reads a high-volume Gmail inbox: a dozen-plus AI/dev newsletters a day, plus the normal stream of personal, financial, and operational email. Two failure modes coexist:

1. **Signal drowning**: the newsletters are worth reading but redundant — the same story arrives via three senders, and reading them all costs an hour.
2. **Signal missing**: the genuinely important one-off email — an invoice due Friday, a service being retired next week, a direct question from a human, a real security alert — scrolls past unnoticed in the same flood.

Paid assistant services solve this for a subscription fee, and typically require handing an external company **full manage-your-inbox Gmail access**, constrained by their policy rather than by the credential. Faro's bet: a self-hosted agent can deliver the two routines that matter on free-tier infrastructure, with a strictly stronger safety posture, for $0/month.

## 2. What is in and out of scope

Common assistant features, classified against Faro's mission and safety rules:

| Feature | Faro status | Notes |
|---|---|---|
| Morning Briefing | **MVP** | The core product ([02-gmail-daily-briefing.md](02-gmail-daily-briefing.md)) |
| Newsletter Digest | **MVP** | Merged into the same briefing (digest sections) |
| Auto-inbox (label + draft replies) | **Triage only; never labels, never drafts** | Labeling/drafting requires `gmail.modify`/`compose` — violates G1. Faro classifies internally and reports; it does not touch the mailbox |
| Invoice & Expense Logger | Roadmap (read-only detect + extract → briefing section) | Writing to Sheets is a separate, later decision ([07-connector-sdk-and-roadmap.md](07-connector-sdk-and-roadmap.md)) |
| Travel & Booking Organizer | Roadmap (read-only detection → briefing section) | Same pattern |
| Meeting Briefing / Contact Research | Parked | Requires outbound web research — conflicts with G3's no-outbound-HTTP rule; needs a sandboxed researcher design first |
| Decline Cold Outreach (draft declines) | **Never** (in core) | Requires send-to-others and drafting — violates G1/G2 |
| Competitive Intel / web scanning | Out of scope | Faro digests what arrives in your sources; it is not a crawler |
| Schedule Optimizer | Parked | Needs `calendar.readonly` connector first (roadmap) |

The "never" rows are a feature, not a gap: Faro's differentiation is that it **cannot** do these things (see [04-safety-and-audit.md](04-safety-and-audit.md)).

## 3. The interest profile

The most useful part of a good briefing is personal-relevance callouts (*"Directly relevant to your work at ExampleCorp"*, *"relevant to Aurora tooling patterns"*) and action prompts with dates. These require the system to know the user.

- **`profile.md`** — a user-authored, freeform markdown file: employer and role, active projects (with a sentence of context each), stack and tools in use, watch-topics, and "always surface" concerns. Loaded verbatim into the digest and attention prompts.
- The profile **conditions** triage (a story about a tool you use scores higher), digest prose (relevance callouts), and attention rationales ("you use OpenRouter in Aurora").
- Rules: callouts appear only on genuine matches (forced relevance erodes trust — rule 3 in [examples/briefing-target-format.md](examples/briefing-target-format.md)); the profile is trusted input (user-authored, part of the trusted config zone in [01-architecture.md](01-architecture.md)); no auto-learning in MVP — the user edits a file. A feedback loop (thumbs up/down adjusting VIP/mute/topics) is roadmap.

## 4. The briefing contract

Normative format: [examples/briefing-target-format.md](examples/briefing-target-format.md). Contractual properties, restated:

1. **Attention first.** "Needs your attention" (cap ~7, each with a why-surfaced rationale and a Gmail deep link) leads the email. The mission is surfacing what you'd miss; news comes second.
2. **News sections** exactly as configured (default: "AI Industry Developments", "Software Engineering and Developer Tools"), bold-lead items, 1–3 sentence bodies, cross-newsletter dedupe with all sources cited, relevance callouts and dated action prompts where warranted.
3. **Everything is accounted for.** Also-received one-liners + suppressed/skipped counts + the run-report footer satisfy the item-conservation invariant: `fetched == digest + attention + also_received + suppressed + errored`.
4. **A briefing arrives every day**, including "quiet day" briefings when there is nothing notable, and degraded-mode briefings when LLM providers are down (rules-only triage, labeled as such). Absence of a briefing always means failure and is alarmed independently ([08-deployment-and-ops.md](08-deployment-and-ops.md), dead-man ping).

## 5. Success criteria

| # | Criterion | Measured by |
|---|---|---|
| 1 | Zero missed critical emails | Must-never-miss fixture recall = 100%, hard eval gate ([09-evaluation.md](09-evaluation.md)); in production, user-reported misses become new fixtures |
| 2 | Briefing readable in <10 minutes | Attention ≤7 items; stories deduped; HTML ≤90KB |
| 3 | $0/month steady state on default config | Cost ledger in run stats; no paid tier in default provider chains |
| 4 | No mailbox mutation, ever | G1 guarantees: scope assertion + wrapper surface test + CI grep-gate |
| 5 | Every run explainable after the fact | Append-only audit answers "why did/didn't email X appear on date D?" |
| 6 | Model-swappable without regression | Provider comparison harness gates config changes |

## 6. Non-goals (MVP)

- Reply drafting, labeling, archiving, unsubscribing — anything that writes to the mailbox (G1: permanent non-goal, not just MVP).
- Web dashboard (the email is the UI; a Vercel + Supabase read-only dashboard is roadmap).
- Multiple Gmail accounts, multi-user tenancy (self-host, one user; see [07-connector-sdk-and-roadmap.md](07-connector-sdk-and-roadmap.md) §multi-user for the CASA verification wall).
- Real-time alerts (Faro is a daily-batch product; intra-day "urgent" pushes are roadmap, likely via Telegram delivery).
- Auto-learned profile; embeddings-based dedupe; calendar integration (all roadmap).

## 7. Modes and personas

| Mode | Who it's for | Scheduler | Store | Inference | Mail content transits |
|---|---|---|---|---|---|
| **Cloud-convenient** (default) | Wants zero ops, trusts chosen clouds | Modal cron | Supabase | Free-tier router or Qwen-on-Modal or Bedrock | Modal + chosen LLM cloud |
| **Privacy-local** | Wants mail to never leave their machines | launchd on the Mac | SQLite | Ollama | Nowhere (Gmail API ↔ your Mac only) |

Same codebase, same specs; the deployment adapter and the provider/store config differ ([01-architecture.md](01-architecture.md), [08-deployment-and-ops.md](08-deployment-and-ops.md)). An honest note the specs repeat: choosing Modal as the backend means email content transits Modal's cloud even when inference is local — users who need the stronger property must use the launchd variant.

## 8. Naming

*Faro* = lighthouse: it exists to make you see the thing you'd otherwise sail past.
