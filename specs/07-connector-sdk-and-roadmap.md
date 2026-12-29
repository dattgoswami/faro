# 07 — Connector SDK and Source Roadmap

Purpose: define the contract every Faro source connector implements, the normalized item schema that makes the rest of the pipeline source-agnostic, the delivery-adapter counterpart, and the honest roadmap — which sources come next, and which assistant features Faro will deliberately never build.

Status: v0.1 draft — 2026-07-08

---

## 1. Why a connector SDK

Faro is one pipeline, many sources. Everything downstream of **normalize** — rules, triage, digest (map/reduce), attention, render, deliver, store+audit — operates on `NormalizedItem` and never sees a source API. Adding a source therefore means implementing exactly one protocol and writing fixtures; it does not mean touching the pipeline. This is what lets the product evolve from "Gmail briefing" to "everything briefing" without re-architecture, and it is why the connector contract carries safety metadata (§2): the pipeline must be able to *display and enforce* what class of guarantee each source operates under, per `04-safety-and-audit.md`.

## 2. The Connector protocol

```python
class Connector(Protocol):
    source_type: str                                   # "gmail", "rss", "twitter", "telegram", ...

    def healthcheck(self) -> Health: ...               # creds valid? scopes exact? quota sane?
                                                       # runs at startup; failure => run aborts, audited
    def fetch(self, window: FetchWindow) -> list[RawItem]: ...
                                                       # RawItem = opaque per-source payload + external_id + ts
    def normalize(self, raw: RawItem) -> NormalizedItem: ...
    def capabilities(self) -> ConnectorCapabilities: ...
    def config_schema(self) -> type[BaseModel]: ...    # pydantic model validating [connectors.<source_type>]


class ConnectorCapabilities(BaseModel):
    read_only_enforcement: Literal["credential", "code"]
    #   credential = the token/scope CANNOT mutate (Gmail readonly, X read scopes, RSS trivially)
    #   code       = only Faro's wrapper + grep-gate prevent mutation (Telegram userbot)
    #   Displayed in the README status table and the briefing run report; never claim
    #   "credential" without a platform mechanism to point at.
    cost_model: Literal["free", "per_item", "subscription"]
    rate_limits: RateLimitInfo                          # informs the pipeline's throttling
    supports_backfill: bool                             # can fetch history beyond the daily window
```

**Registration**: entry points, group `"faro.connectors"` — third-party connectors are pip-installable without forking Faro. Built-ins register the same way (no privileged path). Enabled connectors are those with a `[connectors.<source_type>]` block where `enabled = true`; each maps to a row in `sources`.

**Startup order per run**: for each enabled source — `healthcheck` → `fetch` → `normalize` each item → upsert into `items` → shared pipeline. A source whose healthcheck or fetch fails is skipped *loudly*: audited, counted in the run report ("Telegram source skipped: flood-wait budget exceeded"), never silently absent — the item-conservation invariant (`02-gmail-daily-briefing.md`) applies per source.

## 3. `NormalizedItem` — the universal currency

```python
class NormalizedItem(BaseModel):
    source_type: str
    external_id: str                  # unique within source; (source_id, external_id) is the dedupe key
    thread_id: str | None
    ts: AwareDatetime                 # platform-authoritative time (Gmail internalDate, tweet created_at)
    author_email: str | None          # None for non-email sources
    author_name: str | None
    title: str | None                 # subject for email; None for tweets/messages
    text: str                         # plain text, quote/boilerplate-stripped, truncation-marked
    urls: list[Link]                  # canonicalized (tracking params stripped; no network resolution — G3)
    metadata: dict[str, Any]          # source-specific extras (metrics, chat title, forward origin, ...)
    signals: EmailSignals | None      # email-only structured signals (List-Unsubscribe, DMARC, sender stats);
                                      # non-email sources put equivalents in metadata — triage prompts
                                      # consume signals when present and degrade gracefully when absent
```

Two fields carry invariants: `external_id` (stable, replay-safe — never a hash of mutable content) and `ts` (from the platform, never from user-controllable headers; it drives the watermark).

## 4. Checkpoint semantics

Identical for every source, implemented once in the pipeline, parameterized by the connector:

- Per-source **watermark** = max `ts` of successfully stored items from the last successful run (persisted on `sources`).
- Fetch window = `[watermark − overlap, now]`, default overlap 2h (connector may widen via `capabilities().rate_limits` hints; Telegram Bot API uses update offsets instead and declares that by managing its own watermark value).
- **Upsert dedupe** on `items(source_id, external_id)` makes the overlap harmless and every fetch idempotent — re-running a window is always safe (the property replay mode depends on).
- `supports_backfill` connectors also serve `faro backfill --source <type> --days N` (Gmail: metadata-only 90-day backfill for sender statistics per `02-gmail-daily-briefing.md`).

## 5. Delivery adapters (the other side of the pipeline)

Separate protocol — delivery is not a connector, and conflating them is how "read my email" tools accidentally grow "send email anywhere" capabilities:

```python
class DeliveryAdapter(Protocol):
    channel: str                                        # "email", "telegram"
    def send(self, rendered: Rendered) -> Receipt: ...  # destination is FIXED at setup, never a parameter (G2)
```

Rules: every adapter's destination is pinned at auth/setup time (self email address, owner chat_id); adapters are independent (one failing never blocks another); every send and failure is audited with a receipt id. Email is the MVP channel; Telegram next (`06-connector-telegram.md`).

## 6. How a new connector ships — the checklist

1. **Spec file** `specs/NN-connector-<name>.md` — cost model, auth, mapping, digest treatment, config example. No spec, no code.
2. **Capabilities honesty check** against `04-safety-and-audit.md`: what is the *provable* `read_only_enforcement` class? What mutating API surface exists, and is every mutating method in the grep-gate's forbidden list?
3. **Fixtures + eval cases** per `09-evaluation.md`: happy path, malformed payloads, an injection fixture in the source's content, dedupe against an existing source where stories can overlap.
4. **Config schema** (pydantic) with `enabled = false` default; dangerous modes gated by explicit acknowledgement flags (pattern: `06-connector-telegram.md` §6).
5. **README status-table row** with cost and `read_only_enforcement` label — the user-facing honesty surface.

## 7. Roadmap

Ordered by (value ÷ effort) with safety class stated up front. RSS deliberately jumps the queue: it is the SDK's proving connector — zero auth, zero cost, zero ToS risk — and it covers real user value (feeds for blogs/HN/Reddit and newsletter content that also exists as a feed).

| Order | Source | Cost | `read_only_enforcement` | Notes |
|---|---|---|---|---|
| 1 | **Gmail** (MVP, shipped first) | $0 | credential (`gmail.readonly`) | `02-gmail-daily-briefing.md` |
| 2 | **RSS/Atom** | $0 | credential (public content; no credential exists to abuse) | **Pull forward — a weekend job once the SDK exists.** feedparser, ETag/Last-Modified conditional GETs; the pipeline's no-outbound-HTTP rule (G3) gets a narrow, allowlisted exemption for the configured feed URLs themselves — fetching declared feeds is the connector's job; following links inside content remains banned |
| 3 | **Telegram** (delivery → bot feed → userbot) | $0 | credential/code split per mode | `06-connector-telegram.md` |
| 4 | **Twitter/X bookmarks** | ~$0.60/mo | credential (read scopes) | `05-connector-twitter.md`; only non-$0 source |
| 5 | **Google Calendar** | $0 | credential (`calendar.readonly`) | Powers a "Your day ahead" briefing section; reuses the entire Gmail OAuth plumbing — natural second Google connector |
| 6 | **GitHub notifications** | $0 | credential (`notifications` read) | Developer persona; review-request and mention surfacing feeds attention |
| 7 | **Slack** | $0 | **credential possible** (bot token, `channels:history`+`channels:read`, invited channels only) | The bot-invite model is Slack's own isolation mechanism; workspace-admin approval is the hurdle in employer workspaces — personal/community workspaces first |
| 8 | **Microsoft Teams** | $0 | credential (Graph read scopes) | Org-admin consent required in practice; **parked** until a real user needs it |

### 7.1 Common assistant features, classified

| Feature | Faro verdict | Why |
|---|---|---|
| Morning Briefing / Newsletter Digest | **Core — is the MVP** | `02-gmail-daily-briefing.md` |
| Invoice & Expense Logger | **Roadmap (read-only half)** | Detect + extract invoices/receipts into a briefing section and monthly rollup: pure read, in scope. *Writing to Google Sheets*: LATER — first write scope beyond send-to-self; needs its own guarantee analysis per `04-safety-and-audit.md` before it exists |
| Travel & Booking Organizer | **Roadmap (read-only half)** | Flight/hotel detection is triage categories (`travel_calendar`) + a briefing section; no writes needed for the useful part |
| Meeting Briefing | **Partial, parked** | calendar.readonly half is order-5 above; the "research attendees on the web" half violates no-outbound-HTTP (G3) — would require a sandboxed, egress-allowlisted research stage, which is a product decision for later, not a connector |
| Auto-inbox (labeling, drafting replies) | **Never in core Faro** | Requires `gmail.modify`/`gmail.compose` — breaks G1 (the credential that can label can archive; the credential that can draft can send). If it ever exists, it is a separately-credentialed, separately-named opt-in product so that Faro's "cannot touch your mail" claim stays unconditionally true |
| Schedule Optimizer / Relationship Reconnect / Deal Spotter | **Not planned** | Write-adjacent or CRM-shaped; outside a briefing product's altitude |

## 8. Multi-account and multi-user honesty

- **Multiple accounts** (two Gmails, N feeds, a Telegram): supported by design — each is a `sources` row with its own credentials, watermark, and audit trail; the briefing merges at digest with per-source labels. No architectural work needed beyond config ergonomics.
- **Multiple users** (hosted Faro-as-a-service): **not this product.** Serving >100 external users on Gmail's restricted scopes triggers Google's app verification + annual CASA security assessment — recurring cost and process that reintroduce exactly the subscription economics Faro exists to escape. Distribution stays **self-host, bring-your-own Google Cloud project**: each user creates their own OAuth client (guided by `faro auth gmail`, ~15 minutes, documented step-by-step in `08-deployment-and-ops.md`). That 15 minutes is the price of sovereignty — say so in the README rather than hiding it.
