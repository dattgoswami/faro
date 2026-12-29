"""Normalize: bookmark body text → NormalizedEmail, plus the rules-triage hook.

Bookmarking IS the triage (specs/05 §5): every bookmark carries the taxonomy
extension category `social_bookmark` at importance 55 (moderate band) by rule
(`method='rules'`) — the LLM is never consulted. Tweet content is untrusted
input: it survives only as inert text for the injection-safe renderer, and
linked articles are never fetched (G3).
"""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import urlparse

from faro.config import TriageConfig
from faro.connectors.gmail.normalize import canonicalize_url
from faro.pipeline.models import (
    EmailSignals,
    ItemMeta,
    Link,
    NormalizedEmail,
    RawBody,
    RuleVerdict,
    SenderStats,
)

_URL_RE = re.compile(r"https?://[^\s<>\")\]]+")


def extract_text_and_links(raw: bytes) -> tuple[str, list[Link]]:
    """Tweet text is plain text (API-entity-escaped), never HTML — no HTML
    parser runs here. URLs are already expanded by fetch; tracking params die
    in the standard canonicalizer."""
    text = unescape(raw.decode("utf-8", errors="replace"))
    seen: set[str] = set()
    links: list[Link] = []
    for url in _URL_RE.findall(text):
        canonical = canonicalize_url(url.rstrip(".,;"))
        if canonical in seen:
            continue
        seen.add(canonical)
        try:
            domain = urlparse(canonical).netloc
        except ValueError:
            domain = ""
        links.append(Link(url=canonical, domain=domain, text=None))
    return text, links[:50]


def bookmark_verdict() -> RuleVerdict:
    """Feed this to pipeline.triage.triage() in place of apply_rules() output:
    decided_category short-circuits straight to the rules path — no LLM call."""
    return RuleVerdict(decided_category="social_bookmark", hints=["bookmarked"])


def normalize(
    meta: ItemMeta,
    raw: RawBody | None,
    history: SenderStats,
    triage_cfg: TriageConfig,
    item_id: str,
) -> NormalizedEmail:
    text = ""
    links: list[Link] = []
    if raw is not None:
        try:
            text, links = extract_text_and_links(raw.raw)
        except Exception:
            text = meta.snippet  # decoding disaster → snippet, never a crash
    if not text.strip():
        text = meta.snippet

    from_email = meta.from_email.lower()
    signals = EmailSignals(
        gmail_categories=[],
        has_list_unsubscribe=False,
        list_id=None,
        precedence_bulk=False,
        auth=meta.auth_results,
        is_noreply=False,
        sender_prior_count=history.prior_count,
        sender_is_vip=from_email in {v.lower() for v in triage_cfg.vip},
        sender_is_muted=(
            from_email in {m.lower() for m in triage_cfg.mute_senders}
            or meta.from_domain.lower() in {m.lower() for m in triage_cfg.mute_domains}
        ),
    )
    return NormalizedEmail(
        item_id=item_id,
        from_email=from_email,
        from_name=meta.from_name,
        subject=unescape(meta.subject),
        received_at=meta.received_at,
        text=text,
        truncated=False,
        links=links,
        signals=signals,
        reply_to=None,
        snippet=unescape(meta.snippet),
        rfc822_message_id=None,
    )
