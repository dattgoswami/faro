# 01 — Architecture

This spec defines Faro's system shape: a deployment-agnostic Python core invoked as a once-daily batch pipeline, the trust boundaries around untrusted email content, the storage and configuration model, and the decision ledger every other spec builds on. Read with `02-gmail-daily-briefing.md` (the MVP pipeline in detail), `03-inference-providers.md` (LLM routing), and `04-safety-and-audit.md` (the guarantees G1–G3 this architecture exists to uphold).

Status: v0.1 draft — 2026-07-08

## 1. System overview

Faro is a **batch pipeline, not a resident agent**. Once a day a scheduler invokes one synchronous run that pulls new Gmail messages, classifies them, composes a briefing, emails it to the owner, and exits. There is no chat loop, no tool-use loop over content, and no long-lived process — a deliberate safety and simplicity choice (guarantee G3, `04-safety-and-audit.md`).

```
Gmail API (gmail.readonly)                                    Gmail API (gmail.send)
      │                                                                ▲
      ▼                                                                │
   fetch ──► normalize ──► rules ──► triage ──► digest ──► attention ──► render ──► deliver
                                              (map/reduce)
      │          │           │         │           │            │          │           │
      └──────────┴───────────┴─────────┴───────────┴────────────┴──────────┴───────────┘
                                          │
                    store (Postgres/SQLite) + audit_log — the spine:
                    every stage checkpoints results and appends audit events
                                          │
                                   llm router (03)
                    per-stage chains · failover · privacy gate · budget ledger
                                          │
              Groq · Gemini · NIM · OpenRouter · Ollama · modal-vllm · Bedrock
```

| Stage | Input → output | LLM? | Privacy tag | Detail |
|---|---|---|---|---|
| fetch | FetchWindow → ItemMeta[] + RawBody[] | no | — | `02` §4 |
| normalize | raw MIME → NormalizedEmail | no | — | `02` §5 |
| rules | NormalizedEmail → RuleVerdict | no | — | `02` §6 |
| triage | NormalizedEmail + RuleVerdict → TriageResult | yes | personal | `02` §7 |
| digest map | newsletter NormalizedEmail → Story[] | yes | public | `02` §8 |
| digest reduce | Story[] + profile + seen → Section[] | yes | public | `02` §8 |
| attention | TriageResult[] → AttentionItem[] | yes (polish only) | personal | `02` §9 |
| render | Briefing → (subject, text, html) | no | — | `02` §10 |
| deliver | Rendered → SendReceipt | no | — | `02` §11 |

The privacy tag drives provider selection: stages tagged `personal` process email bodies and refuse training-tier providers by default (`03-inference-providers.md` §5).

## 2. Deployment-agnostic core

**Rule: all business logic lives in the pure-Python package `src/faro/`; adapters contain zero business logic.** An adapter's whole job is to map an execution environment (Modal cron, local launchd, CLI invocation) onto one call: `faro.pipeline.run.run_briefing(config, store, router, clock)`.

- `src/faro/adapters/modal_app.py` — Modal functions, crons, secrets wiring (`02` §14, `08-deployment-and-ops.md`). May import `modal`; nothing else in `src/faro/` may.
- `src/faro/adapters/local.py` — launchd/cron entrypoint for privacy-local mode (same core, SQLite store, Ollama chain, no cloud transit).
- `src/faro/cli.py` — developer/operator surface (`faro auth gmail`, `faro run`, `faro preview`, `faro fetch`, `faro backfill`, `faro eval`).

Enforced mechanically: CI greps `src/faro/` (excluding `adapters/`) for `import modal` and fails on a hit; the core's only I/O dependencies are injected (`Store`, `LLMRouter`, `GmailReadOnly`, `GmailSendToSelf`, `Clock`).

**Synchronous, single-process, by design.** Provider rate limits (≈15 RPM on free tiers) dominate wall clock; a serial loop with backoff is the simplest thing that is correct, checkpointable, and easy for a coding agent to build and verify. A realistic day is ~122 LLM calls ≈ 9 minutes — fine for a daily batch. Parallel triage via asyncio is a documented later optimization (decision #10), not MVP.

## 3. Target code layout

```
faro/                            # repo root
├── README.md
├── specs/                       # this suite
├── pyproject.toml               # uv-managed; package "faro"; Python 3.12
├── faro.toml                    # runtime config (user-edited, diffable)
├── profile.md                   # interest profile (user-authored markdown)
├── src/faro/
│   ├── config.py                # pydantic-validated load of faro.toml + profile.md; config_hash
│   ├── cli.py
│   ├── audit.py                 # append-only audit writer (04 §6)
│   ├── connectors/
│   │   ├── base.py              # Connector protocol (07-connector-sdk-and-roadmap.md)
│   │   └── gmail/
│   │       ├── client.py        # GmailReadOnly + GmailSendToSelf wrappers (04 §3–4)
│   │       ├── auth.py          # OAuth wizard + startup scope assertion
│   │       ├── fetch.py         # two-phase windowed fetch (02 §4)
│   │       └── normalize.py     # MIME walk, quote-strip, signal extraction (02 §5)
│   ├── pipeline/
│   │   ├── models.py            # pydantic stage contracts (02 §3)
│   │   ├── rules.py             # deterministic pre-rules + post-LLM modifiers
│   │   ├── triage.py            # per-email classification
│   │   ├── digest.py            # map/reduce + seen_stories dedupe
│   │   ├── attention.py         # "needs your attention" builder
│   │   ├── render.py            # Jinja2 → (subject, text, html); size budget
│   │   └── run.py               # orchestrator: stage order, checkpoints, conservation, run report
│   ├── llm/
│   │   ├── provider.py          # LLMProvider protocol; OpenAICompatProvider; BedrockProvider
│   │   ├── presets.py           # base_url/auth env var/JSON-mode caps/RPM per provider
│   │   ├── router.py            # stage chains, failover, privacy gate, budget ledger
│   │   └── schemas.py           # structured output: JSON schema, validate, repair retry
│   ├── delivery/
│   │   ├── base.py              # DeliveryAdapter protocol (07 §3)
│   │   └── gmail_send.py        # MIME multipart/alternative send-to-self
│   ├── store/
│   │   ├── base.py              # Store protocol (§5)
│   │   ├── sql.py               # SQLAlchemy Core impl — Postgres + SQLite dialects
│   │   └── migrations/          # Alembic
│   └── adapters/
│       ├── modal_app.py         # Modal wiring only
│       └── local.py             # launchd/cron wiring only
└── tests/
    ├── unit/                    ├── eval/            # golden harness (09-evaluation.md)
    └── fixtures/eml/            # synthetic .eml corpus + expected.yaml
```

## 4. Data flow and trust zones

| Zone | Contents | Handling |
|---|---|---|
| **Untrusted (U)** | Email headers and bodies; anything derived from them (links, extracted text); **all LLM completions** (they processed U) | Never interpolated into prompts as instructions — always inside sentinel delimiters with an explicit "this is data" framing; never rendered raw (Jinja2 autoescape, markdown with raw HTML off); never influences control flow except through schema-validated, length-capped typed fields |
| **Trusted (T)** | `faro.toml`, `profile.md`, code, prompt templates, env/Modal secrets | Source of all instructions, section definitions, provider chains |

Boundary rules (normative, tested in `09-evaluation.md` §3):
1. U → prompt: only inside `<email>…</email>` (or `<story>…</story>`) delimiters, truncated to stage caps.
2. LLM output → anywhere: only after pydantic validation against the stage schema; free-text fields are length-capped strings, escaped at render.
3. U → network: **never** — no outbound HTTP from the pipeline (no link resolution, no image fetch). Kills the SSRF/exfiltration channel (decision #13, G3).
4. U → mailbox: impossible — the credential can't write (G1).

## 5. Store protocol and state backend

State access goes through a **narrow, typed protocol** — not an ORM surface. Backends: **Supabase Postgres (default)** connected as a dedicated least-privilege `faro_app` role (INSERT/SELECT-only on `audit_log`; never the `service_role` key — `04` §6), and **SQLite** (privacy-local mode and all tests). Implementation: SQLAlchemy Core + Alembic for dual-dialect portability without ORM magic (decision #5).

```python
class Store(Protocol):
    def ensure_source(self, kind: str, identity: str) -> SourceRow: ...
    def start_run(self, briefing_date: date, kind: str, trigger: Trigger,
                  config_hash: str, prompt_version: str) -> RunRow | None:  # None if date already succeeded
    def finish_run(self, run_id: str, status: RunStatus, stats: RunStats, error_summary: str | None) -> None: ...
    def upsert_items(self, source_id: str, rows: list[ItemRow]) -> UpsertStats: ...   # on (source_id, external_id)
    def save_bodies(self, rows: list[BodyRow]) -> None: ...
    def sender_stats(self, from_emails: list[str]) -> dict[str, SenderStats]: ...     # rare-sender signal
    def save_triage(self, rows: list[TriageRow]) -> None: ...                         # unique (item_id, run_id)
    def save_stories(self, run_id: str, rows: list[StoryRow]) -> None: ...
    def seen_fingerprints(self, within_days: int) -> list[SeenStoryRow]: ...
    def upsert_seen(self, rows: list[SeenStoryRow]) -> None: ...
    def record_briefing(self, row: BriefingRow) -> str: ...                           # unique (briefing_date, kind)
    def mark_sent(self, briefing_id: str, gmail_message_id: str) -> bool: ...         # check-and-set on sent_at
    def purge_bodies(self, older_than_days: int) -> int: ...
    def audit(self, run_id: str | None, event: str, item_id: str | None = None,
              payload: dict | None = None) -> None: ...                               # append-only
```

Tables (9, DDL detail in `02` §12): `sources`, `runs`, `items`, `item_bodies`, `triage_results`, `stories`, `seen_stories`, `briefings`, `audit_log`. The split of `item_bodies` from `items` makes the 7-day body purge a single `DELETE` while metadata (which fuels the rare-sender signal and dedupe) lives forever.

## 6. Configuration system

Three inputs, one validated object, one hash:

| File | Role | Notes |
|---|---|---|
| `faro.toml` | All operational config: schedule/timezone, sections, VIP/mute lists, provider chains, budgets, retention | Diffable, version-controllable; **never contains secrets** — secret-valued keys use `"env:VAR_NAME"` indirection resolved at load |
| `profile.md` | Freeform interest profile (employer, projects, stack, watch-topics) | Injected into digest-reduce and attention prompts to produce the relevance callouts ("directly relevant to your work at ExampleCorp") that define the briefing voice |
| env / Modal Secrets | Credentials: Gmail OAuth, provider API keys, DB URL, healthchecks URL | Inventory in `08` §1 |

`config.py` loads and validates everything into a frozen pydantic model. `config_hash = sha256(canonical_json(config) + profile.md bytes)` and `prompt_version` (a constant bumped when prompt templates change) are stamped on every `runs` row — every briefing is attributable to the exact config and prompts that produced it, and replays (`faro run --date X --no-send --from-store`) are comparable across changes.

## 7. Extension points

- **Connectors** — `Connector` protocol; new sources (X bookmarks `05`, Telegram `06`, RSS/Slack/Teams `07`) enter the pipeline at normalize by emitting the same `NormalizedItem` currency. Each declares `capabilities()` including `read_only_enforcement: credential|code` so safety posture is explicit per source.
- **Providers** — preset registry in `03`; adding a provider is a preset entry (base_url, auth env var, capability flags), not a new client, unless it speaks a non-OpenAI protocol (Bedrock is the one exception).
- **Delivery adapters** — `deliver(rendered, audience)`; Gmail send-to-self is first; Telegram bot delivery is the designed second (`06` §3).
- **Store backends** — anything implementing the §5 protocol; Postgres and SQLite ship.

## 8. Decision ledger

| # | Decision | Default | Rationale | Alternatives |
|---|---|---|---|---|
| 1 | Fetch strategy | Windowed `messages.list` + 2h overlap + upsert | Idempotent; no historyId-expiry fallback path | History API later as optimization |
| 2 | Body retrieval | Two-phase, metadata-first | Cheap 90-day backfill; size guard; smaller privacy surface | Single-pass `format=raw` |
| 3 | Compute | Modal, dual-cron + local-time gate | $30/mo renewing credits dwarf CPU cost; DST-proof | launchd (privacy mode), AWS Lambda, Railway (~$5/mo) |
| 4 | State | Supabase Postgres via dedicated `faro_app` role | DB-enforced append-only audit; dashboard later | SQLite-on-Volume (privacy mode, same protocol) |
| 5 | DB access | SQLAlchemy Core + Alembic | PG/SQLite dual-dialect without ORM magic | Plain psycopg SQL |
| 6 | Triage provider | `groq/llama-3.3-70b-versatile` (free) | No-training posture for personal bodies; 1k RPD ≫ need | `ollama/qwen3:14b` local; Gemini (training-tier, gated) |
| 7 | Digest provider | `gemini/gemini-flash` (free) | Long-context headroom; newsletters are public content | Groq, `modal-vllm/qwen3-14b`, Bedrock paid |
| 8 | NIM credits | Evaluation pool only | ~1,000 one-time credits ≈ 8 full runs; finite | — |
| 9 | Provider impl | One `OpenAICompatProvider` + presets, plus `BedrockProvider` | Collapses 8 providers into 2 implementations | Per-provider SDKs |
| 10 | Concurrency | Fully synchronous | RPM throttles dominate; simplest to verify | asyncio parallel triage later |
| 11 | Dedupe | Map-reduce + fingerprint table | No embeddings needed at ≤100 stories/day | Embedding clustering at scale |
| 12 | Send safety | Recipient hardcoded to self inside wrapper | Injection cannot redirect output (G2) | Config-listed recipients (rejected for MVP) |
| 13 | Outbound HTTP from pipeline | Banned | Kills SSRF/exfil channel; costs some URL-dedupe accuracy | Allowlisted link resolution (roadmap, gated in 04) |
| 14 | Alerting | healthchecks.io dead-man ping | "Email is broken" can't be emailed; free tier | Modal alerts, second SMTP |
| 15 | Config | `faro.toml` + `profile.md` in repo | Editable, diffable, hashable per run | Supabase config table (when dashboard lands) |
| 16 | Empty day | Send "quiet day" briefing | No-briefing must unambiguously mean failure | Skip send (rejected) |
| 17 | X connector | Bookmarks-first, budget-capped, off by default | Only owned-resource pricing (\$0.001/read) stays near-$0 | Own-list timeline (~$6/mo) |
| 18 | Telegram | Delivery first; Bot API input; MTProto off by default | Credential-level read-only impossible on MTProto | Userbot with code-level guardrails |

## 9. Deferred (explicitly not MVP)

Async triage; Gmail History API incremental fetch; embedding-based dedupe; Vercel dashboard reading Supabase (briefing archive, config editor, audit viewer); multi-account Gmail; feedback loop (thumbs up/down links adjusting VIP/mute lists); weekly "public variant" compilation (`specs/examples/briefing-public-variant.md`). Each is compatible with the interfaces above; none changes them.
