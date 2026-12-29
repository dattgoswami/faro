"""Two-phase windowed fetch (specs/02 §4): metadata for every id, raw bodies for
survivors. Windowed list + overlap + upsert — no History API in the MVP.
"""

from __future__ import annotations

import base64
import time
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr

from pydantic import BaseModel

from faro.connectors.gmail.client import GmailReadOnly
from faro.connectors.gmail.normalize import parse_authentication_results
from faro.pipeline.models import FetchWindow, ItemMeta, RawBody

OVERLAP = timedelta(hours=2)
DEFAULT_LOOKBACK = timedelta(hours=24)


class BodyPolicy(BaseModel):
    max_bytes: int = 1_000_000  # oversize guard: attachments blow up format=raw


def make_window(watermark: datetime | None, now: datetime) -> FetchWindow:
    if watermark is None:
        return FetchWindow(after=now - DEFAULT_LOOKBACK, reason="first-run-24h")
    return FetchWindow(after=watermark - OVERLAP, reason="watermark-2h")


def _with_backoff(fn, attempts: int = 5):
    from googleapiclient.errors import HttpError

    delay = 1.0
    for attempt in range(attempts):
        try:
            return fn()
        except HttpError as e:
            status = getattr(e.resp, "status", None)
            if status in (429, 500, 502, 503) and attempt < attempts - 1:
                time.sleep(delay)
                delay *= 2
                continue
            raise


def _header_map(meta: dict) -> dict[str, str]:
    headers = meta.get("payload", {}).get("headers", [])
    return {h["name"].lower(): h["value"] for h in headers}


def parse_meta(msg: dict) -> ItemMeta:
    h = _header_map(msg)
    from_name, from_email = parseaddr(h.get("from", ""))
    from_email = from_email or "unknown@unknown"
    _, reply_to = parseaddr(h.get("reply-to", "")) if h.get("reply-to") else (None, None)
    internal_ms = int(msg.get("internalDate", "0"))
    return ItemMeta(
        external_id=msg["id"],
        thread_id=msg.get("threadId"),
        rfc822_message_id=h.get("message-id"),
        received_at=datetime.fromtimestamp(internal_ms / 1000, tz=UTC),
        from_email=from_email,
        from_name=from_name or None,
        from_domain=from_email.rsplit("@", 1)[-1].lower(),
        reply_to=reply_to,
        subject=h.get("subject", ""),
        snippet=msg.get("snippet", ""),
        gmail_labels=msg.get("labelIds", []),
        size_estimate=int(msg.get("sizeEstimate", 0)),
        list_id=h.get("list-id"),
        has_list_unsubscribe="list-unsubscribe" in h,
        auth_results=parse_authentication_results(h.get("authentication-results")),
        is_noreply=False,  # computed in normalize
        precedence_bulk=h.get("precedence", "").lower() in ("bulk", "list"),
    )


def fetch_metadata(gmail: GmailReadOnly, window: FetchWindow) -> list[ItemMeta]:
    """Phase 1: list ids in the window, then metadata-format get for each.
    `after:` takes epoch seconds (hour-granular); `newer_than:` is day-granular — never use it."""
    epoch = int(window.after.timestamp())
    query = f"after:{epoch} -in:chats"
    ids: list[str] = []
    page_token: str | None = None
    while True:
        resp = _with_backoff(lambda t=page_token: gmail.list_messages(query, page_token=t))
        ids.extend(m["id"] for m in resp.get("messages", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    metas: list[ItemMeta] = []
    for mid in ids:
        msg = _with_backoff(lambda i=mid: gmail.get_message(i, format="metadata"))
        metas.append(parse_meta(msg))
    return metas


def fetch_bodies(
    gmail: GmailReadOnly, items: list[ItemMeta], policy: BodyPolicy | None = None
) -> dict[str, RawBody]:
    """Phase 2: format=raw for items under the size guard. Oversize items are
    triaged from metadata + snippet (body_state=skipped_oversize)."""
    policy = policy or BodyPolicy()
    bodies: dict[str, RawBody] = {}
    for meta in items:
        if meta.size_estimate > policy.max_bytes:
            continue
        msg = _with_backoff(lambda i=meta.external_id: gmail.get_message(i, format="raw"))
        raw = base64.urlsafe_b64decode(msg["raw"].encode())
        bodies[meta.external_id] = RawBody(external_id=meta.external_id, raw=raw)
    return bodies
