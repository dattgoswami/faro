# 05 — Connector: Twitter/X (Bookmarks Digest)

Purpose: specify the Twitter/X source connector — how Faro folds tweets into the morning briefing without violating the product's cost promise or safety guarantees. This is the only connector in the roadmap with an unavoidable per-item platform cost, so the spec leads with the economics and builds the design around them.

Status: v0.1 draft — 2026-07-08

---

## 1. Cost reality first

X discontinued its API free tier in February 2026. The default (and only) option for new developers is pay-per-use:

| Operation | Price | Notes |
|---|---|---|
| General post read (timelines, search, others' content) | $0.005 / post | The expensive path |
| Owned-resource read (your bookmarks, your lists' timelines, your posts, your followers) | $0.001 / resource | The only path Faro uses |
| Post write (no URL) | $0.015 / post | Never used — Faro has no write scopes |
| Read cap | 2M reads / month | Never remotely approached |

Legacy Basic ($200/mo) and Pro ($5,000/mo) tiers are closed to new signups; existing subscribers are being migrated to pay-per-use. There is no free path that complies with X's ToS. (Prices verified 2026-07; re-verify at implementation time — see §8.)

**Consequences for Faro:**

1. This connector ships **`enabled = false`**. Every other planned source (Gmail, RSS, Telegram Bot API, Slack) is $0; this one cannot be.
2. Enabling it **requires** setting `monthly_budget_usd` in config — there is no default budget, and a missing value is a config validation error. The user must consciously choose their spend.
3. The design uses **owned-resource reads only** ($0.001), never general post reads ($0.005). See §2.

### 1.1 Budget enforcement: the spend ledger

The connector maintains a spend ledger in its connector state (a `twitter_spend` table keyed by calendar month: `month, reads, estimated_usd`). Enforcement is a hard stop, not advisory:

- Before each fetch batch, project the batch cost; if `estimated_usd + projection > monthly_budget_usd`, the batch does not execute.
- A `budget_exceeded` event is written to `audit_log`, and the briefing's run-report footer states "X connector paused: monthly budget reached ($2.00)".
- The ledger resets on the 1st of each month (user-local calendar per `[schedule].timezone`).
- `max_reads_per_day` provides a second, tighter bound so a runaway day cannot consume the month.

This is the same "incapability over intention" posture as the guarantees in `04-safety-and-audit.md`, applied to money instead of data.

---

## 2. Design: owned resources only

### 2.1 Primary mode — `bookmarks`: the bookmarks digest

The user bookmarks tweets during the day; Faro reads the bookmarks feed once per run and digests them. This is deliberately **curation-first**: a bookmark is an explicit "I want this in my briefing" signal, which beats any recommendation algorithm Faro could run — and it is the cheapest possible read.

- Cost: 20 bookmarks/day ≈ 600 owned reads/mo ≈ **$0.60/mo**.
- Fetch: `GET /2/users/:id/bookmarks` with `tweet.fields=created_at,author_id,entities,conversation_id,public_metrics&expansions=author_id`, paginated until the checkpoint watermark is passed.
- New bookmarks since the last run enter the pipeline; previously-seen bookmarks are dropped by the standard `(source_id, external_id)` upsert dedupe.
- Un-bookmarking after digestion is invisible to Faro and does not retract already-briefed items (documented behavior, not a bug).

### 2.2 Secondary mode — `list`: own-list timeline

For users who maintain a curated X List (e.g., "AI researchers I trust"), Faro can read the list timeline — a list the user owns is an owned resource.

- Cost: 200 posts/day ≈ 6,000 reads/mo ≈ **$6/mo**. Say this plainly in setup docs; it is a real subscription-sized cost.
- Fetch: `GET /2/lists/:id/tweets` for lists in `list_ids`, windowed by the standard watermark + 2h overlap.
- Volume control: `max_reads_per_day` truncates newest-first, and truncation is reported in the run-report footer (no silent drops — the item-conservation invariant applies per source).

### 2.3 Rejected — home-timeline polling

Reading the algorithmic home timeline costs $0.005/post as a general read: 200–300 posts/day ≈ **$30–45/mo**, i.e., more than the paid services Faro exists to replace. Rejected outright; not a config option, so it cannot be enabled by accident.

---

## 3. Auth and scopes

- OAuth 2.0 Authorization Code with PKCE, user context, via a one-time local `faro auth twitter` flow (same wizard pattern as `faro auth gmail` in `02-gmail-daily-briefing.md`).
- Requested scopes, exactly: **`bookmark.read tweet.read users.read list.read offline.access`**. No write, engagement, DM, or ads scopes — ever.
- Startup scope assertion mirrors the Gmail rule: the granted scope set must equal the expected set exactly (broader *or* narrower ⇒ refuse to run, audit `scope_check_failed`).
- `read_only_enforcement: credential` per the capabilities taxonomy in `07-connector-sdk-and-roadmap.md` — the token itself cannot like, post, follow, or delete, which is the strongest guarantee class Faro recognizes (G1 philosophy, normative in `04-safety-and-audit.md`).
- Secrets: `faro-twitter` Modal Secret (client id, client secret, refresh token) alongside the existing inventory.

---

## 4. Data mapping

Tweets map to the SDK's `NormalizedItem` (`07-connector-sdk-and-roadmap.md`):

| NormalizedItem field | Tweet source |
|---|---|
| `source_type` | `"twitter"` |
| `external_id` | tweet id |
| `thread_id` | `conversation_id` |
| `ts` | `created_at` |
| `author_email` / `author_name` | — / `@handle (display name)` |
| `title` | none (tweets are untitled; first ~80 chars become the display lead) |
| `text` | full tweet text, note-tweet expanded if present |
| `urls` | `entities.urls[].expanded_url`, tracking params stripped by the standard canonicalizer |
| `metadata` | `public_metrics`, `author_id`, `is_bookmark: true`, media alt-text/type descriptors |

Constraints, both downstream of guarantee G3 (`04-safety-and-audit.md`):

- **No outbound HTTP**: linked articles are *not* fetched; media is described from API-provided alt text and type only ("photo", "video, 2:31"). The digest works from tweet text alone.
- **Thread reconstruction is budget-bounded**: at most `thread_lookup_budget` (default 10/run) additional owned-context lookups per run to stitch a bookmarked reply to its root; beyond that, the item renders standalone with a "part of a thread" marker.

---

## 5. Pipeline reuse

The connector enters the standard pipeline at **normalize**; everything downstream is shared (`01-architecture.md`).

- **Rules/triage**: bookmarks skip LLM triage — bookmarking *is* the triage; they are assigned the taxonomy extension category **`social_bookmark`** with importance 55 (moderate band) by rule (`method='rules'`). List-mode items do run LLM triage (the user didn't hand-pick them), with `newsletter`-style story treatment.
- **Digest**: bookmark items are extracted into `stories` and flow through the same map-reduce as newsletters, rendered under a dedicated section **"From your X bookmarks"**, each item cited "via @handle". Cross-day dedupe via `seen_stories` applies (the same story bookmarked and newslettered appears once, with both citations).
- **Attention**: X items never enter "Needs your attention" — nothing on a social feed is a personal obligation. Hard rule, not a score.

---

## 6. Configuration

```toml
[connectors.twitter]
enabled = false                 # off by default; enabling requires monthly_budget_usd
mode = "bookmarks"              # "bookmarks" | "list"
monthly_budget_usd = 2.00       # REQUIRED when enabled; hard stop, see §1.1
max_reads_per_day = 50          # daily bound inside the monthly bound
list_ids = []                   # required when mode = "list"
thread_lookup_budget = 10       # max extra owned-context reads per run
```

---

## 7. Alternatives considered

| Alternative | Verdict | Why |
|---|---|---|
| Nitter instances / scraping | **Rejected** | ToS violation; instances are dead or captcha-walled since 2024; brittle in exactly the way a daily-trust product cannot be |
| RSS bridges for X (RSSHub et al.) | **Rejected** | Mostly dead for X; the legitimate feed use-case is covered by the RSS connector (`07-connector-sdk-and-roadmap.md`) |
| Legacy Basic tier ($200/mo) | **Rejected** | Closed to new signups; 100× the product's cost ceiling even if it weren't |
| X data-export archive import | **Parked** | Viable someday for one-shot backfill of your own history; not a daily source (exports are manual and slow) |
| Skip X entirely | **Default posture** | `enabled = false` *is* this option; the connector exists for users who decide their bookmarks are worth $0.60/mo |

---

## 8. Build notes

- Milestone: post-MVP (after the connector SDK lands; RSS ships first as the SDK's proving connector).
- Eval fixtures per `09-evaluation.md`: bookmark batch → digest section presence; budget-cap fixture → fetch refuses + `budget_exceeded` audited; scope-assertion fixture.
- Re-verify X pricing at implementation time; the pay-per-use schedule changed twice in 18 months and nothing in this spec should be trusted more than the invoice.
