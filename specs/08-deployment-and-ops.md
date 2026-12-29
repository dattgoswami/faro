# 08 — Deployment & Operations

This spec is the runbook layer: how Faro runs in production on Modal (primary), how you know it's alive (dead-man alerting), what it costs, how the alternative deploy targets work (local launchd for privacy, AWS, Railway, RunPod), how the Supabase store is provisioned and kept append-only, and the operational runbooks for everything that predictably breaks. Pipeline behavior lives in `02-gmail-daily-briefing.md`; provider config in `03-inference-providers.md`; the guarantees this spec must never weaken (G1/G2/G3) in `04-safety-and-audit.md`.

Status: v0.1 draft — 2026-07-08

---

## 1. Choose your deployment mode

| Mode | Cash/mo | Privacy | Ops burden | Pick when |
|---|---|---|---|---|
| **Modal cron** (default) | **$0** (pennies of the renewing $30 credits) | Mail transits your Modal tenancy + chosen providers | Lowest | You want cloud reliability at $0 |
| **launchd on your Mac** | **$0** | **Highest — mail never leaves your machines** (with SQLite + Ollama) | Mac must be awake | Privacy is the point (inference profile C) |
| AWS (EventBridge + Lambda / AgentCore) | ~$1–15 | AWS tenancy; Bedrock no-training terms | Medium | You live in AWS / want Bedrock-native (profile D) |
| Railway | ~$5 flat | Similar to Modal | Low | Honestly: it violates the $0 goal — listed for completeness |
| RunPod | usage | — | — | GPU for self-hosted inference **only**; it is not a scheduler |

The core library is deployment-agnostic (`01-architecture.md`); every mode runs the same `faro.pipeline` code through a thin adapter.

## 2. Primary: Modal

### 2.1 Prerequisites

```bash
uv tool install modal
modal token new                    # one-time browser auth
```

### 2.2 Secrets inventory (exactly four)

| Secret name | Keys | Source |
|---|---|---|
| `faro-gmail` | `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` | printed by `faro auth gmail` (see `02`, §OAuth; mind the 7-day-token trap — app must be published to production) |
| `faro-llm` | `GROQ_API_KEY`, `GEMINI_API_KEY`, and optionally `NVIDIA_API_KEY`, `OPENROUTER_API_KEY` — only what your profile's chains reference | provider consoles |
| `faro-db` | `FARO_DATABASE_URL` | the **`faro_app`-role Postgres DSN** (§7). Never the Supabase `service_role` key — it bypasses the grants that make `audit_log` append-only |
| `faro-ops` | `HEALTHCHECKS_URL` | healthchecks.io check ping URL (§3) |

```bash
modal secret create faro-gmail GMAIL_CLIENT_ID=... GMAIL_CLIENT_SECRET=... GMAIL_REFRESH_TOKEN=...
modal secret create faro-llm GROQ_API_KEY=... GEMINI_API_KEY=...
modal secret create faro-db FARO_DATABASE_URL=postgresql://faro_app:...@db.<ref>.supabase.co:5432/postgres?sslmode=require
modal secret create faro-ops HEALTHCHECKS_URL=https://hc-ping.com/<uuid>
```

### 2.3 App shape (`src/faro/adapters/modal_app.py`)

```python
app = modal.App("faro")
image = (modal.Image.debian_slim(python_version="3.12")
         .uv_sync())                                  # locked deps from uv.lock
SECRETS = [modal.Secret.from_name(n)
           for n in ("faro-gmail", "faro-llm", "faro-db", "faro-ops")]

@app.function(image=image, secrets=SECRETS, timeout=1800,
              schedule=modal.Cron("0 14 * * *"))      # 07:00 America/Los_Angeles during PDT
def cron_a(): gated_run()

@app.function(image=image, secrets=SECRETS, timeout=1800,
              schedule=modal.Cron("0 15 * * *"))      # 07:00 during PST
def cron_b(): gated_run()

@app.function(image=image, secrets=SECRETS, timeout=1800)
def run_manual(date: str | None = None, send: bool = True, from_store: bool = False): ...
```

### 2.4 The dual-cron DST gate

Modal cron is UTC-only; 07:00 `America/Los_Angeles` is 14:00 UTC in summer and 15:00 UTC in winter. Two schedules fire; `gated_run()` decides:

1. Compute `now` in the configured timezone. Proceed only if `now.hour == target_hour` (07).
2. Proceed only if no `succeeded`/`running` run exists for today's local `briefing_date` — plus the `briefings(briefing_date, kind)` unique constraint as the database-level backstop.
3. Otherwise exit with status `skipped` and an audit event.

Result: exactly one real run per day, year-round, including both DST transition days, immune to double-fires. `briefing_date` is always the **user-local** calendar date — it is the idempotency key and the subject-line date; UTC dates never appear in user-facing or key positions.

### 2.5 Timeouts and retries

- `timeout=1800` (30 min): a rate-limit-throttled run takes ~9–15 min; Modal's 300s default would kill it mid-run.
- **No Modal-level `retries` on any function that can send.** A platform retry after a successful send double-emails the briefing. Recovery is internal instead: stages checkpoint to the store, and re-invoking the same `briefing_date` resumes at the first incomplete stage; after `sent_at` is set, re-invocation is a no-op.

### 2.6 Deploy and manual operations

```bash
modal deploy src/faro/adapters/modal_app.py                    # ship / update
modal run src/faro/adapters/modal_app.py::run_manual           # run now, send
modal run ...::run_manual --date 2026-07-07 --from-store --send=false   # replay, no send
modal app logs faro                                            # tail logs
```

Migrations run explicitly, not on cron startup: `modal run ...::migrate` wraps `alembic upgrade head`.

## 3. Dead-man alerting (healthchecks.io)

**Why:** if Gmail auth dies, Faro cannot email you that email is broken — the failure channel *is* the failed component. A dead-man switch inverts the direction: Faro pings on success; silence triggers an alert from independent infrastructure.

**Setup:** healthchecks.io free tier (20 checks). One check `faro-morning`, period 1 day, grace 90 min (covers the two-cron spread + a slow run). Put the ping URL in `faro-ops`. Faro issues `GET $HEALTHCHECKS_URL` **only after a successful deliver** — including quiet-day briefings, which send (and ping) like any other; a failed run deliberately does not ping.

**Missed-ping decision tree:**

| Symptom at 08:30 | Likely cause | First action |
|---|---|---|
| Alert + a *failure-notice email* in inbox | Provider/quota or partial pipeline failure (send path alive) | Read the notice; check `runs.stats` + `fallback_used` events; `modal run ...::run_manual` |
| Alert + no email of any kind | Gmail auth dead (`invalid_grant`), Modal incident, or DB unreachable | `modal app logs faro`; if `invalid_grant` → runbook §8.1; check status.modal.com, Supabase dashboard |
| Alert + briefing IS in inbox | Ping delivery hiccup (rare — ping fires post-send) | Check `briefings.sent_at`; if set, ignore once; recurring → inspect ping code path |
| No alert but no briefing visible | Check spam/filters | `briefings.sent_at` + `gmail_message_id` prove send; search `rfc822msgid:` |

## 4. Cost summary (steady state)

| Configuration | Cash/mo | Modal credit burn (of $30, renews monthly) |
|---|---|---|
| Modal + profile A (free-router) | **$0** | ~$0.50 (CPU only: ~$0.01–0.02/run) |
| Modal + profile B (vLLM Qwen A10) | **$0** | ~$6–9 |
| launchd + profile C (Ollama) | **$0** | none |
| Modal/AWS + profile D (Bedrock) | ~$1–15 | ~$0.50 |
| Railway variant | ~$5 flat | n/a |

Supabase free tier: $0. Gmail API: $0. healthchecks.io: $0. The subscription being replaced: $20–30/mo.

## 5. Alternative deployments

### 5.1 launchd on your Mac (privacy mode — pairs with inference profile C)

The only mode where mail content never leaves hardware you own: scheduler (launchd) + store (SQLite file) + inference (Ollama) all local. Same pipeline code via the CLI adapter: `faro run`.

`~/Library/LaunchAgents/com.faro.morning.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.faro.morning</string>
  <key>ProgramArguments</key>
  <array><string>/opt/homebrew/bin/uv</string><string>run</string>
         <string>--project</string><string>/Users/you/faro</string>
         <string>faro</string><string>run</string></array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>7</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardErrorPath</key><string>/tmp/faro.err</string>
</dict></plist>
```

`launchctl load ~/Library/LaunchAgents/com.faro.morning.plist`. Honest caveats: the Mac must be awake at 07:00 — either `sudo pmset repeat wakeorpoweron MTWRFSU 06:55:00`, or accept that launchd runs the job when the Mac next wakes (briefing arrives late, not never — launchd runs missed `StartCalendarInterval` jobs on wake). Config deltas: `[store] backend = "sqlite"`, path under `~/Library/Application Support/faro/`; healthchecks ping still recommended (it's the only alerting you have here too).

### 5.2 AWS (EventBridge Scheduler → Lambda, or Bedrock AgentCore)

- **Shape:** EventBridge Scheduler (native timezone support — no dual-cron trick needed) → Lambda container image running the same core library; secrets in Secrets Manager; inference profile D (Bedrock). Bedrock AgentCore is a reasonable alternative runtime if you want managed agent hosting, but Faro's pipeline is a deterministic batch job — a plain Lambda is simpler and cheaper.
- **When it wins:** you already live in AWS (IAM governance, CloudTrail on top of Faro's own audit), or you want Bedrock's multi-model menu with no free-tier dependence.
- **Cost:** Lambda + EventBridge ≈ $0 at this volume; Bedrock tokens ~$1–15/mo (see `03`, profile D).

### 5.3 Railway

Simplest deploy UX (worker + cron in a dashboard), but the hobby plan is ~$5/mo flat — **it violates the $0 goal**, and Faro gains nothing over Modal here. Listed so the decision is recorded, not recommended.

### 5.4 RunPod

Per-second GPU for self-hosted inference only (a vLLM endpoint the `modal-vllm`-style preset can point at). It is not an orchestrator — pair it with any scheduler above. Only worth it if you outgrow Modal's $30 credits for inference.

## 6. Supabase operations

- **Free-tier pause:** projects pause after ~7 days of inactivity. Faro's daily run *is* the keep-alive; if you disable the cron for two weeks, the first run back will fail on connect — unpause via dashboard button (runbook §8.4).
- **Connection:** direct Postgres DSN, `sslmode=require`. Daily batch = a handful of connections; no pooler needed. The DSN in `faro-db` uses the `faro_app` role — never `postgres`, never the `service_role` API key.
- **Backups:** free tier has no PITR. Weekly `pg_dump "$FARO_DATABASE_URL" | gzip > backups/faro-$(date +%F).sql.gz` from your Mac (launchd) or a GitHub Action with the DSN as a repo secret.

## 7. Provisioning the `faro_app` role (append-only audit, enforced by the database)

Run once as the Supabase admin (SQL editor). This is guarantee-critical: the app's own credential is *unable* to rewrite history (`04-safety-and-audit.md` §6).

```sql
create role faro_app login password '<generate>';
grant usage on schema public to faro_app;

-- normal tables: full CRUD (purge needs DELETE on item_bodies)
grant select, insert, update, delete
  on sources, runs, items, item_bodies, triage_results,
     stories, seen_stories, briefings
  to faro_app;

-- audit_log: INSERT and SELECT only. No UPDATE, no DELETE, no TRUNCATE.
grant select, insert on audit_log to faro_app;
grant usage, select on all sequences in schema public to faro_app;

-- belt and braces: block rewrites for *every* role including future mistakes
create or replace function audit_log_block() returns trigger
language plpgsql as $$
begin
  raise exception 'audit_log is append-only';
end $$;
create trigger audit_log_no_rewrite
  before update or delete on audit_log
  for each row execute function audit_log_block();
```

Verification (also an automated test in M0): `UPDATE audit_log SET event='x' WHERE seq=1;` as `faro_app` must raise.

## 8. Runbooks

| # | Event | Detection | Fix |
|---|---|---|---|
| 8.1 | Refresh token dead (`invalid_grant`: password change, revocation, 6-month disuse) | Dead-man alert; logs | Re-run `faro auth gmail` locally → `modal secret create faro-gmail ...` (overwrite) → `modal run ...::run_manual` |
| 8.2 | Provider quota exhausted / provider down | `fallback_used` events; run-report footer | Nothing urgent — failover already handled it. Persistent: reorder chains in `faro.toml`, redeploy |
| 8.3 | Model deprecated by provider | Provider announcement; chain failover noise | Swap the config string; `faro eval --providers old,new`; canary replay; deploy (`03` §10) |
| 8.4 | Supabase project paused | Dead-man alert; connect errors | Dashboard → restore; rerun manually |
| 8.5 | Bad/ugly briefing (prompt regression) | Your own reading | `faro run --date <D> --from-store --no-send` to iterate free of quota/fetch; then `--send` to re-deliver a corrected briefing (new send, same `briefing_date` is blocked — use `--force-resend`, which audits the supersession) |
| 8.6 | DST transition day | Calendar | Verify exactly one ping + one briefing; the paired crons cover both offsets by design — no action expected |
| 8.7 | Body purge failed | `purge_completed` event missing; next run report flags it | Treat as a privacy regression, not a nit: run `faro purge`, investigate before next run |

## 9. Upgrades & change management

- Dependencies pinned via `uv.lock`; the Modal image builds from the lockfile, so deploys are reproducible.
- **Canary before deploy:** any prompt or chain change → `faro run --date <yesterday> --from-store --no-send` and eyeball the diff against the delivered briefing; `faro eval` gates correctness (`09-evaluation.md`).
- Every run records `prompt_version` and `config_hash` — any historical briefing is attributable to the exact prompt + config + models that produced it.
- Spec changes that touch guarantees G1/G2/G3 require updating `04-safety-and-audit.md` first; code follows specs, not the reverse.
