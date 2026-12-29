"""Telegram delivery adapter (specs/06 §2). Highlights digest, not the whole
briefing: message 1 = subject + "Needs your attention" items (complete, never
truncated), optional story-leads message, chunked at item boundaries only,
hard cap 3 messages, 4096-char Telegram limit.

G2 analog: chat_id is pinned at construction from config — send() has no
destination parameter, so neither prompt injection nor a typo can redirect a
briefing. Bot API calls go through an injected transport callable; this module
never constructs an HTTP client (G3).
"""

from __future__ import annotations

import html as html_mod
import re
from collections.abc import Callable
from datetime import UTC, datetime

from faro.audit import BRIEFING_SENT, SEND_FAILED, AuditWriter
from faro.pipeline.models import Rendered, SendReceipt

TELEGRAM_LIMIT = 4096
MAX_MESSAGES = 3

# transport(method, payload) -> parsed Bot API response, e.g.
# ("sendMessage", {...}) -> {"ok": True, "result": {"message_id": 42}}.
# Tests inject a recording fake; the live transport is operator wiring.
Transport = Callable[[str, dict], dict]

_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*")
_STORY_LEAD = re.compile(r"^\*\*(.+?)\*\* — ")


class TelegramSendError(RuntimeError):
    pass


def to_telegram_html(text: str) -> str:
    """Escape-everything discipline (same as the email renderer): markdown
    links/bold become the only tags; every other character is entity-escaped."""
    stashed: list[str] = []
    text = text.replace("\x00", "")  # NUL is the stash sentinel; content never gets to forge one

    def stash(rendered: str) -> str:
        stashed.append(rendered)
        return f"\x00{len(stashed) - 1}\x00"

    text = _MD_BOLD.sub(lambda m: stash(f"<b>{html_mod.escape(m.group(1))}</b>"), text)
    text = _MD_LINK.sub(
        lambda m: stash(
            f'<a href="{html_mod.escape(m.group(2), quote=True)}">{html_mod.escape(m.group(1))}</a>'
        ),
        text,
    )
    escaped = html_mod.escape(text)
    return re.sub(r"\x00(\d+)\x00", lambda m: stashed[int(m.group(1))], escaped)


def extract_attention_items(text_plain: str) -> list[str]:
    """Pull the "Needs your attention" items out of the rendered markdown.
    An item is its "- " line plus following indented continuation lines."""
    items: list[str] = []
    current: list[str] = []
    in_section = False
    for line in text_plain.splitlines():
        if line.startswith("## "):
            if in_section:
                break
            in_section = line.startswith("## Needs your attention")
            continue
        if not in_section:
            continue
        if line.startswith("- "):
            if current:
                items.append("\n".join(current))
            current = [line[2:]]
        elif line.startswith("  ") and current:
            current.append(line.strip())
    if current:
        items.append("\n".join(current))
    return items


def extract_story_leads(text_plain: str, limit: int = 5) -> list[str]:
    """Story headlines from the digest sections (bold lead of each item)."""
    leads: list[str] = []
    skip = ("## Needs your attention", "## Also received", "## Processing notes")
    in_story_section = False
    for line in text_plain.splitlines():
        if line.startswith("## "):
            in_story_section = not line.startswith(skip)
            continue
        if not in_story_section:
            continue
        m = _STORY_LEAD.match(line)
        if m:
            leads.append(m.group(1))
        if len(leads) >= limit:
            break
    return leads


def _pack(blocks: list[str], header: str, limit: int = TELEGRAM_LIMIT) -> list[list[str]]:
    """Group blocks into messages without ever splitting a block. The header
    rides in the first group. (Attention fields are length-capped by the
    models, so a single block can never approach the limit.)"""
    groups: list[list[str]] = []
    current: list[str] = [header]
    size = len(header)
    for block in blocks:
        if size + 2 + len(block) > limit and current:
            groups.append(current)
            current = []
            size = 0
        current.append(block)
        size += (2 if size else 0) + len(block)
    if current:
        groups.append(current)
    return groups


def build_messages(subject: str, text_plain: str, include_story_highlights: bool = True) -> list[str]:
    """Compose ≤MAX_MESSAGES Telegram-HTML messages from the rendered briefing."""
    header = f"<b>{html_mod.escape(subject)}</b>"
    attention = [to_telegram_html(item) for item in extract_attention_items(text_plain)]
    if not attention:
        attention = ["Nothing needs your attention today."]

    groups = _pack(attention, header)
    if len(groups) > MAX_MESSAGES:
        dropped = sum(len(g) for g in groups[MAX_MESSAGES:])
        groups = groups[:MAX_MESSAGES]
        trailer = f"…plus {dropped} more — full briefing in your inbox."
        while sum(len(b) + 2 for b in groups[-1]) + len(trailer) > TELEGRAM_LIMIT and len(groups[-1]) > 1:
            groups[-1].pop()
            dropped += 1
            trailer = f"…plus {dropped} more — full briefing in your inbox."
        groups[-1].append(trailer)

    messages = ["\n\n".join(g) for g in groups]

    if include_story_highlights and len(messages) < MAX_MESSAGES:
        leads = extract_story_leads(text_plain)
        if leads:
            lines = "\n".join(f"• {html_mod.escape(lead)}" for lead in leads)
            messages.append(f"<b>Top stories</b>\n{lines}\n\nFull briefing in your inbox.")
    return messages


class TelegramDelivery:
    """DeliveryAdapter (src/faro/delivery/base.py contract). The recipient is
    not a parameter: chat_id comes from config once, at construction."""

    def __init__(self, chat_id: int, transport: Transport, include_story_highlights: bool = True):
        if not chat_id:
            raise ValueError("telegram chat_id must be pinned via `faro auth telegram` before use")
        self._chat_id = chat_id
        self._transport = transport
        self._include_story_highlights = include_story_highlights

    def send(self, subject: str, text_plain: str, html: str) -> SendReceipt:
        messages = build_messages(subject, text_plain, self._include_story_highlights)
        ids: list[str] = []
        for text in messages:
            resp = self._transport(
                "sendMessage",
                {
                    "chat_id": self._chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            if not resp.get("ok"):
                raise TelegramSendError(f"sendMessage failed: {resp.get('description', 'unknown')}")
            ids.append(str(resp.get("result", {}).get("message_id", "")))
        return SendReceipt(gmail_message_id="telegram:" + ",".join(ids), sent_at=datetime.now(UTC))


def deliver_telegram(
    adapter: TelegramDelivery, rendered: Rendered, audit: AuditWriter | None = None
) -> SendReceipt | None:
    """Fire-and-report: a Telegram failure never blocks or retracts the email
    send (specs/06 §2). Every send and failure is audited; payloads carry ids
    and counts only, never content."""
    try:
        receipt = adapter.send(rendered.subject, rendered.text_plain, rendered.html)
    except Exception as exc:
        if audit:
            audit.emit(SEND_FAILED, channel="telegram", error=type(exc).__name__)
        return None
    if audit:
        audit.emit(BRIEFING_SENT, channel="telegram", receipt=receipt.gmail_message_id)
    return receipt
