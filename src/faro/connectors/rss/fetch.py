"""RSS/Atom fetch (specs/07 §7 row 2). feedparser over bytes supplied by an
injected transport callable — this module never constructs an HTTP client (G3);
conditional-GET state (ETag/Last-Modified) is carried as stored values handed
to the transport, which is the only place a request could happen.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import urlparse

import feedparser
from pydantic import BaseModel

from faro.connectors.gmail.normalize import html_to_text
from faro.pipeline.models import FetchWindow, ItemMeta, RawBody


class FeedState(BaseModel):
    """Conditional-GET state persisted per feed between runs."""

    etag: str | None = None
    last_modified: str | None = None


class FeedResponse(BaseModel):
    """What a transport returns. status 304 → feed unchanged, body ignored."""

    status: int = 200
    body: bytes = b""
    etag: str | None = None
    last_modified: str | None = None


# transport(feed_url, request_headers) -> FeedResponse. Tests inject a
# fixture-reading callable; a live transport is operator wiring, not this module.
Transport = Callable[[str, dict[str, str]], FeedResponse]


def conditional_headers(state: FeedState) -> dict[str, str]:
    headers: dict[str, str] = {}
    if state.etag:
        headers["If-None-Match"] = state.etag
    if state.last_modified:
        headers["If-Modified-Since"] = state.last_modified
    return headers


def _entry_ts(entry, feed) -> datetime | None:
    """ts = published/updated (platform-authoritative, drives the watermark)."""
    for source in (entry, feed):
        for key in ("published_parsed", "updated_parsed"):
            st = source.get(key)
            if st:
                return datetime.fromtimestamp(calendar.timegm(st), tz=UTC)
    return None


def _entry_content(entry) -> str:
    content = entry.get("content")
    if content:
        return content[0].get("value", "") or ""
    return entry.get("summary", "") or ""


def _domain_of(url: str) -> str:
    try:
        return urlparse(url).netloc.lower() or "unknown"
    except ValueError:
        return "unknown"


def parse_entries(
    feed_url: str, payload: bytes | str, window: FetchWindow | None = None
) -> tuple[list[ItemMeta], dict[str, RawBody]]:
    """Parse feed bytes → (metas, bodies). Malformed input degrades to whatever
    feedparser salvages — never a crash. Entries without a guid/id fall back to
    the entry link; entries with neither are skipped (external_id is NEVER a
    content hash — replay safety beats coverage here).
    """
    parsed = feedparser.parse(payload)
    feed = parsed.feed
    feed_domain = _domain_of(feed.get("link") or feed_url)

    after: datetime | None = None
    if window is not None:
        after = window.after if window.after.tzinfo else window.after.replace(tzinfo=UTC)

    metas: list[ItemMeta] = []
    bodies: dict[str, RawBody] = {}
    seen: set[str] = set()
    for entry in parsed.entries:
        external_id = entry.get("id") or entry.get("link")
        if not external_id or external_id in seen:
            continue
        seen.add(external_id)

        ts = _entry_ts(entry, feed) or datetime.now(UTC)
        if after is not None and ts < after:
            continue

        author = entry.get("author_detail") or {}
        from_email = (author.get("email") or "").strip().lower()
        if "@" not in from_email:
            from_email = f"feed@{feed_domain}"
        from_name = author.get("name") or feed.get("title") or None

        summary_text, _ = html_to_text(entry.get("summary", "") or "")
        content = _entry_content(entry)
        raw = content.encode("utf-8")

        metas.append(
            ItemMeta(
                external_id=external_id,
                thread_id=None,
                rfc822_message_id=None,
                received_at=ts,
                from_email=from_email,
                from_name=from_name,
                from_domain=from_email.rsplit("@", 1)[-1],
                reply_to=None,
                subject=entry.get("title", "") or "",
                snippet=" ".join(summary_text.split())[:90],
                gmail_labels=[],
                size_estimate=len(raw),
                list_id=feed_url,
                has_list_unsubscribe=False,
                is_noreply=False,
                precedence_bulk=False,
            )
        )
        bodies[external_id] = RawBody(external_id=external_id, raw=raw)
    return metas, bodies


def fetch_feed(
    feed_url: str, transport: Transport, state: FeedState, window: FetchWindow | None = None
) -> tuple[list[ItemMeta], dict[str, RawBody], FeedState]:
    """One conditional fetch of one feed. 304 → ([], {}, unchanged state)."""
    resp = transport(feed_url, conditional_headers(state))
    if resp.status == 304:
        return [], {}, state
    new_state = FeedState(
        etag=resp.etag or state.etag,
        last_modified=resp.last_modified or state.last_modified,
    )
    metas, bodies = parse_entries(feed_url, resp.body, window)
    return metas, bodies, new_state
