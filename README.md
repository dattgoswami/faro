# Faro

**Faro** (Spanish/Italian: *lighthouse*) is a self-hosted personal briefing agent. Every morning it scans the last 24 hours of your inbox and sends you one email: the important things you might otherwise miss, followed by a digest of your newsletters — deduplicated, personalized to your projects, with sources cited. It runs on your own accounts and free-tier infrastructure for **$0/month**, and it is **incapable of deleting or modifying your email by construction**, not by promise.

It is for people who would rather own their morning briefing agent than rent one.

> **Status: tested offline, not proven in daily use.** The full pipeline passes its tests on 42 made-up emails. I have not yet run it day to day against a real inbox, so expect rough edges in the live Gmail, sending and scheduling steps.

## What Faro will never do

These are architectural guarantees (spec: [specs/04-safety-and-audit.md](specs/04-safety-and-audit.md)), enforced by OAuth scopes, wrapper allowlists, CI gates, and tests — not policy text:

- **Never delete, archive, label, or modify** any email or message, in any connected account (G1 — the credential itself cannot).
- **Never send to anyone but you** (G2 — recipient is not a parameter anywhere in the codebase).
- **Never act on instructions inside your email** (G3 — mail is untrusted input; there is no tool loop over content and no outbound HTTP from the pipeline).
- **Never run silently**: every run, decision, and delivery lands in an append-only audit log; a missing briefing always means a visible failure, never "nothing happened."

## The cost promise

| Setup | Monthly cash cost |
|---|---|
| Default: Modal cron + free-tier inference (Groq/Gemini) + Supabase + Gmail API | **$0** |
| More private: same, with Qwen served from your own Modal GPU (inside Modal's renewing $30 credit) | **$0** |
| Fully local: launchd on your Mac + Ollama + SQLite — covers triage + attention today; the newsletter digest needs a free hosted key (Groq/Gemini) or a larger local model | **$0** |
| Quality tier: AWS Bedrock models | ~$1–15 |

Details and the free-tier limits (checked July 2026): [specs/03-inference-providers.md](specs/03-inference-providers.md).

## Spec map

| File | What it covers |
|---|---|
| [specs/00-product-overview.md](specs/00-product-overview.md) | Problem, scope, the interest profile, briefing contract, success criteria |
| [specs/01-architecture.md](specs/01-architecture.md) | Core/adapter split, pipeline, trust zones, store, config, decision ledger |
| [specs/02-gmail-daily-briefing.md](specs/02-gmail-daily-briefing.md) | **The MVP spec**: Gmail fetch → triage → digest → render → deliver, data model, OAuth, Modal app |
| [specs/03-inference-providers.md](specs/03-inference-providers.md) | The four inference profiles (free-tier router / Qwen-on-Modal / Ollama / Bedrock), privacy tiers, routing |
| [specs/04-safety-and-audit.md](specs/04-safety-and-audit.md) | Guarantees G1–G3, threat model, append-only audit, retention, secrets |
| [specs/05-connector-twitter.md](specs/05-connector-twitter.md) | X/Twitter connector (honest cost reality; bookmarks-first; off by default) |
| [specs/06-connector-telegram.md](specs/06-connector-telegram.md) | Telegram as delivery channel first; Bot API feed; userbot mode honestly scored |
| [specs/07-connector-sdk-and-roadmap.md](specs/07-connector-sdk-and-roadmap.md) | Connector protocol, normalized item, RSS/Slack/Teams/Calendar roadmap |
| [specs/08-deployment-and-ops.md](specs/08-deployment-and-ops.md) | Modal runbook, dead-man alerting, launchd/AWS/Railway/RunPod variants, Supabase ops |
| [specs/09-evaluation.md](specs/09-evaluation.md) | Golden fixtures, must-never-miss gate, injection suite, provider comparison harness |
| [specs/examples/briefing-target-format.md](specs/examples/briefing-target-format.md) | **Normative** briefing format the renderer must match |

## Status

| Component | Spec | Build |
|---|---|---|
| Gmail daily briefing (MVP) | ✅ v0.1 | ✅ built, tested on fixtures; live use not yet proven |
| Inference profiles (Groq/Gemini free, Qwen-on-Modal, Ollama, Bedrock) | ✅ v0.1 | ✅ router + presets + privacy gate built |
| Telegram delivery | ✅ v0.1 | ✅ built, tested on fixtures (recipient is pinned, per G2) |
| RSS connector | ✅ v0.1 (specs/07 §7) | ✅ built, tested on fixtures; off by default |
| X/Twitter connector (bookmarks) | ✅ v0.1 — *off by default, costs ~$0.60/mo* | ✅ built, tested on fixtures; monthly budget hard stop; off by default |
| Telegram source connector | ✅ v0.1 — *bot-feed default; userbot off by default (code-level read-only)* | — |
| Slack / Teams / Calendar connectors | roadmap | — |

Read-only enforcement per connector is labeled `credential` (the token cannot write) or `code` (a wrapper prevents it — weaker). Gmail is `credential`.

## Quickstart — the 15-minute path

1. **Clone + install (2 min).** `git clone https://github.com/dattgoswami/faro && cd faro && uv sync`. Python 3.12; SQLite is the default store, nothing else to provision.
2. **Google Cloud OAuth client (5 min).** Your own project → enable the Gmail API → create an OAuth desktop client → publish it (**unverified is fine — it's single-user**). Walkthrough: [specs/08-deployment-and-ops.md](specs/08-deployment-and-ops.md).
3. **Authorize Faro, read-only (2 min).** `uv run faro auth gmail` — guided wizard; includes the 7-day-token fix and asserts the readonly-only scope set.
4. **One LLM key (1 min).** A free Groq or Gemini key in your env — or none, if you run local Ollama. Chains are preconfigured in `faro.toml`; profiles: [specs/03-inference-providers.md](specs/03-inference-providers.md).
5. **Prove it offline (2 min).** `uv run faro preview --fixtures tests/fixtures --mock` renders a full briefing from sample emails and canned model answers. No account, key or network needed. Drop `--mock` to try your own model.
6. **First live run, safely (2 min).** `uv run faro fetch --since 24h` → `uv run faro run --no-send` (renders, doesn't deliver) → `uv run faro run` (emails you, and only you).
7. **Schedule it (1 min).** `modal deploy src/faro/adapters/modal_app.py` (dual-cron, DST-proof) — or launchd if you'd rather stay fully local.

Optional after that: `uv run faro auth telegram` for Telegram delivery, and the commented-out `[connectors.rss]` / `[connectors.twitter]` blocks in `faro.toml`.

Faro is designed for **self-hosting with your own keys** — that's what keeps it free, private, and outside Google's multi-user verification regime. The setup friction is the price of sovereignty; the wizard keeps it short.

## Tests

```bash
uv run pytest
uv run python tools/scope_gate.py   # fails if code gains a way to change your mailbox
```

## License

[MIT](LICENSE)
