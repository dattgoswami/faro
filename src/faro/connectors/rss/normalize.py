"""Normalize: RSS entry content bytes → NormalizedEmail (specs/07 §3 mapping).

Feed content is untrusted input: HTML is parsed to text (never rendered or
executed), links are canonicalized with tracking params stripped, and injection
payloads survive only as inert text for the injection-safe renderer downstream.
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import urlparse

from faro.config import TriageConfig
from faro.connectors.gmail.normalize import BODY_CAP, canonicalize_url, html_to_text
from faro.pipeline.models import (
    EmailSignals,
    ItemMeta,
    Link,
    NormalizedEmail,
    RawBody,
    SenderStats,
)

_URL_RE = re.compile(r"https?://[^\s<>\")\]]+")


def extract_text_and_links(raw: bytes) -> tuple[str, list[Link]]:
    """Entry content (HTML or plain) → text + canonicalized, deduped links."""
    text, link_pairs = html_to_text(raw.decode("utf-8", errors="replace"))
    for url in _URL_RE.findall(text):
        link_pairs.append((url, ""))

    seen: set[str] = set()
    links: list[Link] = []
    for href, label in link_pairs:
        canonical = canonicalize_url(href.rstrip(".,;"))
        if canonical in seen:
            continue
        seen.add(canonical)
        try:
            domain = urlparse(canonical).netloc
        except ValueError:
            domain = ""
        links.append(Link(url=canonical, domain=domain, text=label or None))
    return text, links[:50]


def normalize(
    meta: ItemMeta,
    raw: RawBody | None,
    history: SenderStats,
    triage_cfg: TriageConfig,
    item_id: str,
) -> NormalizedEmail:
    text = ""
    links: list[Link] = []
    truncated = False

    if raw is not None:
        try:
            text, links = extract_text_and_links(raw.raw)
        except Exception:
            text = meta.snippet  # decoding disaster → snippet, never a crash
        if not text.strip():
            text = meta.snippet
        if len(text) > BODY_CAP:
            text = text[: BODY_CAP - 2_000] + "\n…\n" + text[-2_000:]  # head+tail (specs/02 §5)
            truncated = True
    else:
        text = meta.snippet

    from_email = meta.from_email.lower()
    from_domain = meta.from_domain.lower()
    signals = EmailSignals(
        gmail_categories=[],
        has_list_unsubscribe=False,
        list_id=meta.list_id,  # feed URL — the feed is the "list"
        precedence_bulk=meta.precedence_bulk,
        auth=meta.auth_results,
        is_noreply=False,
        sender_prior_count=history.prior_count,
        sender_is_vip=from_email in {v.lower() for v in triage_cfg.vip},
        sender_is_muted=(
            from_email in {m.lower() for m in triage_cfg.mute_senders}
            or from_domain in {m.lower() for m in triage_cfg.mute_domains}
        ),
    )
    return NormalizedEmail(
        item_id=item_id,
        from_email=from_email,
        from_name=meta.from_name,
        subject=unescape(meta.subject),
        received_at=meta.received_at,
        text=text,
        truncated=truncated,
        links=links,
        signals=signals,
        reply_to=None,
        snippet=unescape(meta.snippet),
        rfc822_message_id=None,
    )
