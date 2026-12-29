# 06 — Connector: Telegram (Delivery First, Sources Second)

Purpose: specify Telegram's two roles in Faro — as a **delivery channel** for the briefing (cheap, high value, ships first) and as a **source connector** for summarizing channels and chats (two modes with very different safety properties, specified honestly). Telegram is free in both roles; the design questions are guarantee strength and ToS posture, not cost.

Status: v0.1 draft — 2026-07-08

---

## 1. Two roles, and delivery comes first

| Role | What it does | Cost | Guarantee class | Ship order |
|---|---|---|---|---|
| **Delivery** | Push the morning briefing (highlights) to a Telegram chat with you | $0 | Strong — chat pinned to owner | **First** — a few hours of work |
| Source, mode A: Bot API "Faro Feed" | Digest a private channel you forward/join content into | $0 | Credential-isolated by Bot API design | Second |
| Source, mode B: MTProto userbot | Digest your own chats/channels directly | $0 | **Weakest in Faro** — code-level only | Off by default; last |

Rationale for delivery-first: the briefing already exists (email is the MVP channel per `02-gmail-daily-briefing.md`); a Telegram ping is mobile-native, free, and instant, and it exercises none of the risky surface that source mode B does.

---

## 2. Delivery adapter: `TelegramDelivery`

Implements the `DeliveryAdapter` protocol from `07-connector-sdk-and-roadmap.md` (`send(rendered) -> Receipt`).

**Setup**: user creates a bot via @BotFather (2 minutes), DMs it once (bots cannot initiate), and runs `faro auth telegram` which discovers and **pins** the chat id.

**Safety — the G2 analog** (normative framing in `04-safety-and-audit.md`): the recipient is not a parameter. `chat_id` is resolved once at setup, stored in config, and the adapter's only method sends to that id. There is no code path that accepts a different destination, so neither prompt injection nor a config typo can exfiltrate a briefing to another chat. The bot token itself should be treated as a secret (`faro-telegram` in the Modal Secrets inventory) since anyone holding it could message the user as the bot.

**Format**: Telegram messages cap at 4,096 chars, and a full briefing does not belong in a chat bubble. The adapter sends a **highlights digest**, not the whole briefing:

1. Message 1: subject line + "Needs your attention" items (always complete — never truncate attention items; if they alone exceed 4,096 chars, chunk at item boundaries).
2. Message 2 (optional, config): top 5 story leads, one line each, then "Full briefing in your inbox."
3. Chunking rule when needed: split at item boundaries only, never mid-item; hard cap 3 messages per run (nobody wants a 12-bubble briefing).
4. Parse mode `HTML` with the same escape-everything discipline as the email renderer (`02-gmail-daily-briefing.md` §render): structured fields in, entities escaped, no raw content pass-through.

**Failure**: delivery adapters are independent — a Telegram send failure never blocks or retracts the email send; it is recorded on the run (`stats.delivery.telegram = "failed"`) and audited.

---

## 3. Source mode A (default): Bot API "Faro Feed"

The Bot API's core limitation is also its safety feature: **a bot only sees chats it has been added to**.

**Pattern**: the user creates one private channel or group — the "Faro Feed" — adds the bot, and routes content into it: forwarding notable messages during the day, and/or adding the feed channel to public channels' broadcast (join channels *as* the channel where supported, or simply forward). The bot reads only that feed.

- **Fetch**: at run time via `getUpdates` (long-poll offset persisted as the checkpoint watermark; Telegram retains updates ~24h, which exactly matches a daily cadence — a missed day is recoverable from the feed channel history only if the bot is an admin, so the runbook says "make the bot a channel admin").
- **ToS**: clean. This is what bots are for.
- **Guarantee class**: `read_only_enforcement: credential` with respect to everything outside the feed (the token *cannot* see your other chats — enforced by Telegram, not by Faro); `code` with respect to the feed itself (the Bot API has no read-only token — a bot can post/delete in chats it's in, so Faro's `TelegramReadOnly` wrapper + grep-gate carry that residual, per `04-safety-and-audit.md`).
- **Honest limitation**: this is *curated* Telegram, like X bookmarks in `05-connector-twitter.md` — a deliberate forwarding habit, not ambient summarization of all your chats. That ambient ask is mode B.

---

## 4. Source mode B (off by default): MTProto userbot

The actual "summarize my Telegram chats every day" ask requires reading chats as *you*, which means an MTProto session (Telethon) with your account.

State this plainly, because it is the weakest guarantee in the product:

1. **MTProto sessions cannot be credential-scoped read-only.** A session file is full account power — send, delete, leave, export. Faro's enforcement is a code wrapper (`TelegramReadOnly` exposing exactly `get_dialogs`, `get_messages`, `get_entity`), the CI grep-gate banning every mutating Telethon method, and the audit trail. Per the taxonomy in `04-safety-and-audit.md`, that is `read_only_enforcement: code` — meaningfully weaker than Gmail's scope-enforced G1, and the specs must never imply otherwise.
2. **ToS gray**: Telegram tolerates but does not bless userbots. Read-only, low-volume, own-account use has a small but nonzero account-restriction risk.
3. **Consent gate**: enabling mode B requires *two* explicit config acknowledgements (below) **and** a per-chat allowlist. There is no "all chats" mode — every summarized chat is named by the user. Group chats contain other people's messages; the allowlist is the user taking responsibility for that scope.
4. **Session secret**: the Telethon session string is the most dangerous secret Faro can hold (full account). It lives only in the secrets store, is never written to the DB or logs, and the runbook covers revocation (Telegram → Devices → terminate session).

**Fetch**: per allowlisted chat, `get_messages` since the watermark (+2h overlap), standard upsert dedupe. **Flood-wait**: Telethon surfaces `FloodWaitError(n)`; Faro sleeps `n` and continues — never retry-storms; a run that would exceed the stage timeout degrades to fewer chats and says so in the run report (item conservation per source).

---

## 5. Data mapping and digest treatment

| NormalizedItem field | Telegram source |
|---|---|
| `source_type` | `"telegram"` |
| `external_id` | `chat_id:message_id` |
| `thread_id` | reply-thread root id when present, else chat id |
| `ts` | message date |
| `author_name` | sender display name (+ @username when public) |
| `text` | message text; media as type descriptors ("photo", "voice, 0:41") — **never downloaded** (G3: no outbound fetches beyond the API itself) |
| `urls` | entities of type url, canonicalized |
| `metadata` | chat title, chat type, forward origin, views for channels |

**Digest treatment**: a "Telegram highlights" section grouped by chat — one bolded line per chat with a 1–2 sentence rollup, then notable threads as sub-items. DMs and mentions of the user can classify as `direct_ask` and are eligible for "Needs your attention" (unlike X items) — a DM asking you a question *is* a personal obligation. Channel firehoses (news channels) get newsletter-style story extraction into `stories` instead, deduped against email newsletters via `seen_stories` — the same story arriving via a Telegram channel and a newsletter renders once with both citations.

---

## 6. Configuration

```toml
[delivery.telegram]
enabled = false
bot_token = "env:FARO_TELEGRAM_BOT_TOKEN"
chat_id = 123456789            # pinned at `faro auth telegram`; never a runtime parameter
include_story_highlights = true

[connectors.telegram]
enabled = false
mode = "bot_feed"              # "bot_feed" | "userbot"
feed_chat_id = -100987654321   # mode A: the Faro Feed channel

# mode B only — all four lines are REQUIRED to enable userbot mode:
# mode = "userbot"
# chats = ["ai-research-group", "family", "@somechannel"]   # explicit allowlist; no wildcard supported
# i_accept_telegram_tos_risk = true
# i_understand_code_level_readonly = true
```

Config validation rejects `mode = "userbot"` unless both acknowledgement flags are true and `chats` is non-empty.

---

## 7. Build notes

- Order: delivery adapter → mode A → (only if the user still wants it) mode B. Delivery can ship alongside the Gmail MVP's M4 with ~a day of work; sources wait for the connector SDK.
- Eval fixtures per `09-evaluation.md`: chunking at 4,096 boundary; attention-items-never-truncated; mode-B config validation rejections; a DM `direct_ask` fixture routing to attention; a channel-story dedupe fixture against a newsletter fixture.
- Bot API and Telethon rate limits are irrelevant at daily cadence except flood-wait handling (§4), which gets a unit test with a mocked `FloodWaitError`.
