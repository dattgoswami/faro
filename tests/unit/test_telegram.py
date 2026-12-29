"""Telegram delivery: 4096 chunking, attention-never-truncated, 3-message cap,
G2 pinned chat_id, escape discipline, fail-open independence, config validation."""

import pytest
from pydantic import ValidationError

from faro.audit import AuditWriter
from faro.config import TelegramDeliveryConfig, load_config
from faro.delivery.telegram import (
    MAX_MESSAGES,
    TELEGRAM_LIMIT,
    TelegramDelivery,
    build_messages,
    deliver_telegram,
    to_telegram_html,
)
from faro.pipeline.models import Rendered


def _markdown(attention: list[tuple[str, str]], stories: tuple[str, ...] = ()) -> str:
    """Mirror render.to_markdown()'s structure (the adapter parses that format)."""
    lines = ["# Faro — Thursday, July 10", "", f"## Needs your attention ({len(attention)})", ""]
    for headline, why in attention:
        lines.append(f"- **{headline}**")
        lines.append(f"  Why surfaced: {why} [Open in Gmail](https://mail.google.com/mail/#search/x)")
    lines.append("")
    if stories:
        lines.append("## AI Industry Developments")
        lines.append("")
        for head in stories:
            lines.append(f"**{head}** — one sentence of digest body.")
            lines.append("")
    lines.extend(["## Also received (0)", "", "—", ""])
    return "\n".join(lines)


class FakeTransport:
    def __init__(self, fail: bool = False):
        self.calls: list[tuple[str, dict]] = []
        self.fail = fail

    def __call__(self, method: str, payload: dict) -> dict:
        self.calls.append((method, payload))
        if self.fail:
            return {"ok": False, "description": "boom"}
        return {"ok": True, "result": {"message_id": len(self.calls)}}


class FakeStore:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def audit(self, run_id, event, item_id=None, payload=None):
        self.events.append((event, payload or {}))


# ---- message composition ----------------------------------------------------


def test_message_one_has_subject_and_all_attention_items():
    md = _markdown([("Lease renewal due July 13", "Deadline within 7 days.")])
    messages = build_messages("Faro — Thu: 1 need attention", md, include_story_highlights=False)
    assert len(messages) == 1
    assert "<b>Faro — Thu: 1 need attention</b>" in messages[0]
    assert "Lease renewal due July 13" in messages[0]
    assert "Deadline within 7 days." in messages[0]


def test_chunks_at_item_boundaries_and_never_truncates_attention():
    attention = [(f"Item {i} headline {'x' * 100}", f"Why {i} {'y' * 200}") for i in range(16)]
    messages = build_messages("subject", _markdown(attention), include_story_highlights=False)
    assert len(messages) > 1
    joined = "\n".join(messages)
    for headline, why in attention:
        assert headline in joined  # every item present, complete
        holder = [m for m in messages if headline in m]
        assert len(holder) == 1 and why in holder[0]  # never split across messages
    for m in messages:
        assert len(m) <= TELEGRAM_LIMIT


def test_hard_cap_three_messages_with_overflow_note():
    attention = [(f"Item {i} {'x' * 120}", f"Why {i} {'y' * 240}") for i in range(120)]
    messages = build_messages("subject", _markdown(attention), include_story_highlights=True)
    assert len(messages) == MAX_MESSAGES
    assert "more — full briefing in your inbox" in messages[-1]
    for m in messages:
        assert len(m) <= TELEGRAM_LIMIT


def test_story_highlights_message_capped_at_five_leads():
    md = _markdown([("One item", "Why.")], stories=tuple(f"Story {i}" for i in range(8)))
    messages = build_messages("subject", md, include_story_highlights=True)
    assert len(messages) == 2
    assert "Full briefing in your inbox." in messages[1]
    assert sum(1 for line in messages[1].splitlines() if line.startswith("•")) == 5
    off = build_messages("subject", md, include_story_highlights=False)
    assert len(off) == 1


def test_quiet_day_still_sends_one_message():
    messages = build_messages("Faro — quiet day", _markdown([]), include_story_highlights=False)
    assert len(messages) == 1
    assert "Nothing needs your attention today." in messages[0]


# ---- escape discipline --------------------------------------------------------


def test_html_everything_escaped():
    md = _markdown([('<script>alert(1)</script> & "quotes"', "B <i>tag</i> & Co.")])
    messages = build_messages("subj <&>", md, include_story_highlights=False)
    body = messages[0]
    assert "<script>" not in body and "<i>" not in body
    assert "&lt;script&gt;" in body and "&lt;i&gt;" in body
    assert "subj &lt;&amp;&gt;" in body


def test_markdown_links_become_escaped_anchors():
    html = to_telegram_html('See [Open in Gmail](https://mail.google.com/a?b=1&c=2) now')
    assert '<a href="https://mail.google.com/a?b=1&amp;c=2">Open in Gmail</a>' in html


def test_nul_sentinel_cannot_be_forged():
    assert "\x00" not in to_telegram_html("evil \x000\x00 [x](https://e.com/) **b**")


# ---- adapter: G2 + receipts + fail-open ---------------------------------------


def test_chat_id_pinned_never_a_parameter():
    transport = FakeTransport()
    adapter = TelegramDelivery(chat_id=42, transport=transport)
    adapter.send("s", _markdown([("A", "B")]), "<html></html>")
    assert transport.calls and all(p["chat_id"] == 42 for _, p in transport.calls)
    assert all(p["parse_mode"] == "HTML" for _, p in transport.calls)
    with pytest.raises(ValueError):
        TelegramDelivery(chat_id=0, transport=transport)


def test_send_receipt_carries_telegram_message_ids():
    adapter = TelegramDelivery(chat_id=7, transport=FakeTransport())
    receipt = adapter.send("s", _markdown([("A", "B")], stories=("S1",)), "")
    assert receipt.gmail_message_id == "telegram:1,2"


def test_failure_is_swallowed_and_audited():
    store = FakeStore()
    adapter = TelegramDelivery(chat_id=7, transport=FakeTransport(fail=True))
    rendered = Rendered(subject="s", text_plain=_markdown([("A", "B")]), html="", html_bytes=0)
    receipt = deliver_telegram(adapter, rendered, AuditWriter(store))
    assert receipt is None  # never raises → never blocks the email send
    assert ("send_failed", {"channel": "telegram", "error": "TelegramSendError"}) in store.events


def test_success_is_audited_content_free():
    store = FakeStore()
    adapter = TelegramDelivery(chat_id=7, transport=FakeTransport())
    rendered = Rendered(subject="s", text_plain=_markdown([("A", "B")]), html="", html_bytes=0)
    receipt = deliver_telegram(adapter, rendered, AuditWriter(store))
    assert receipt is not None
    events = dict(store.events)
    assert events["briefing_sent"] == {"channel": "telegram", "receipt": "telegram:1"}


# ---- config -------------------------------------------------------------------


BASE_TOML = """
[schedule]
local_time = "07:00"

[delivery.telegram]
enabled = true
bot_token = "env:FARO_TG_TEST_TOKEN"
chat_id = 123456789
"""


def _write(tmp_path, toml: str) -> None:
    (tmp_path / "faro.toml").write_text(toml)
    (tmp_path / "profile.md").write_text("- test\n")


def test_config_parses_and_resolves_token_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FARO_TG_TEST_TOKEN", "12345:abc")
    _write(tmp_path, BASE_TOML)
    cfg = load_config(tmp_path)
    tg = cfg.delivery.telegram
    assert tg.enabled and tg.chat_id == 123456789 and tg.bot_token == "12345:abc"
    assert tg.include_story_highlights is True


def test_config_enabled_requires_pinned_chat_id(tmp_path):
    _write(tmp_path, BASE_TOML.replace("chat_id = 123456789", ""))
    with pytest.raises(ValidationError, match="pinned chat_id"):
        load_config(tmp_path)


def test_config_defaults_off():
    tg = TelegramDeliveryConfig()
    assert tg.enabled is False and tg.chat_id == 0
