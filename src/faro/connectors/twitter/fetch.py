"""Twitter/X bookmarks fetch (specs/05 §2.1). Owned-resource reads only.

Budget enforcement is a HARD STOP, not advisory (specs/05 §1.1): before each
batch the cost is projected against the `twitter_spend` ledger, and a batch
that would cross `monthly_budget_usd` never executes — a `budget_exceeded`
event is audited instead. `max_reads_per_day` is the second, tighter bound.
All bytes arrive via an injected transport callable; this module never
constructs an HTTP client (G3).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel

from faro.audit import BUDGET_EXCEEDED, AuditWriter
from faro.pipeline.models import FetchWindow, ItemMeta, RawBody

READ_COST_USD = 0.001  # owned-resource read (specs/05 §1) — re-verify against the invoice
PAGE_SIZE = 100  # bookmarks page upper bound; also the projected batch size

BOOKMARKS_ENDPOINT = "/2/users/:id/bookmarks"
BOOKMARKS_PARAMS = {
    "tweet.fields": "created_at,author_id,entities,conversation_id,public_metrics,note_tweet",
    "expansions": "author_id,attachments.media_keys",
    "media.fields": "type,alt_text,duration_ms",
}

# transport(endpoint, params) -> raw response JSON bytes. Tests inject a
# fixture-reading callable; a live transport is operator wiring, not this module.
Transport = Callable[[str, dict[str, str]], bytes]


class SpendLedger(Protocol):
    """The `twitter_spend` table surface (SqlStore implements it)."""

    def twitter_spend_for(self, month: str) -> tuple[int, float]: ...

    def add_twitter_spend(self, month: str, reads: int, estimated_usd: float) -> None: ...


def month_key(local_now: datetime) -> str:
    """Ledger key: user-local calendar month (resets on the 1st, specs/05 §1.1)."""
    return f"{local_now.year:04d}-{local_now.month:02d}"


class Bookmark(BaseModel):
    """One bookmarked tweet, author/media joined from `includes`."""

    id: str
    conversation_id: str | None = None
    created_at: datetime
    text: str  # note-tweet expanded, t.co links replaced by expanded_url
    author_username: str = "unknown"
    author_name: str | None = None
    media: list[str] = []  # API-provided descriptors only: "photo — alt", "video, 2:31"
    metrics: dict = {}


class FetchReport(BaseModel):
    reads_charged: int = 0
    pages: int = 0
    budget_exceeded: bool = False
    truncated_daily: bool = False  # reported in the run footer — no silent drops


def _parse_created_at(value: str) -> datetime:
    ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _media_descriptor(m: dict) -> str:
    kind = m.get("type", "media")
    if m.get("alt_text"):
        return f"{kind} — {m['alt_text']}"
    if m.get("duration_ms"):
        secs = int(m["duration_ms"]) // 1000
        return f"{kind}, {secs // 60}:{secs % 60:02d}"
    return kind


def parse_bookmarks_page(payload: bytes) -> tuple[list[Bookmark], str | None]:
    """One `GET /2/users/:id/bookmarks` response page → (bookmarks, next_token)."""
    doc = json.loads(payload.decode("utf-8"))
    users = {u["id"]: u for u in doc.get("includes", {}).get("users", [])}
    media = {m["media_key"]: m for m in doc.get("includes", {}).get("media", [])}

    bookmarks: list[Bookmark] = []
    for t in doc.get("data", []):
        note = t.get("note_tweet") or {}
        text = note.get("text") or t.get("text", "")
        for u in (t.get("entities") or {}).get("urls", []):
            # expanded_url in place of t.co; tracking params die in the canonicalizer
            if u.get("url") and u.get("expanded_url"):
                text = text.replace(u["url"], u["expanded_url"])
        author = users.get(t.get("author_id"), {})
        keys = (t.get("attachments") or {}).get("media_keys", [])
        bookmarks.append(
            Bookmark(
                id=t["id"],
                conversation_id=t.get("conversation_id"),
                created_at=_parse_created_at(t.get("created_at", "1970-01-01T00:00:00Z")),
                text=text,
                author_username=author.get("username", "unknown"),
                author_name=author.get("name"),
                media=[_media_descriptor(media[k]) for k in keys if k in media],
                metrics=t.get("public_metrics") or {},
            )
        )
    return bookmarks, doc.get("meta", {}).get("next_token")


def _body_text(b: Bookmark) -> str:
    """Digest works from tweet text alone (G3): media described, never fetched."""
    lines = [b.text]
    lines.extend(f"[{m}]" for m in b.media)
    return "\n".join(lines)


def to_item_meta(b: Bookmark, raw_len: int) -> ItemMeta:
    """NormalizedItem mapping per specs/05 §4, onto the code-authoritative ItemMeta."""
    handle = b.author_username.lower()
    lead = " ".join(b.text.split())
    return ItemMeta(
        external_id=b.id,  # tweet id — NEVER a content hash
        thread_id=b.conversation_id,
        rfc822_message_id=None,
        received_at=b.created_at,  # ts = created_at
        from_email=f"{handle}@x.com",  # synthesized identity; tweets have no email
        from_name=f"@{b.author_username} ({b.author_name})" if b.author_name else f"@{b.author_username}",
        from_domain="x.com",
        reply_to=None,
        subject=lead[:80],  # tweets are untitled; first ~80 chars = display lead
        snippet=lead[:90],
        gmail_labels=[],
        size_estimate=raw_len,
        list_id=None,
        has_list_unsubscribe=False,
        is_noreply=False,
        precedence_bulk=False,
    )


def fetch_bookmarks(
    transport: Transport,
    ledger: SpendLedger,
    month: str,
    monthly_budget_usd: float,
    max_reads_per_day: int,
    window: FetchWindow | None = None,
    audit: AuditWriter | None = None,
    page_size: int = PAGE_SIZE,
) -> tuple[list[ItemMeta], dict[str, RawBody], FetchReport]:
    """Paginate the bookmarks feed until the watermark is passed, projecting the
    batch cost against the ledger BEFORE every request. Reads are charged for
    what the platform returned, watermark-filtered or not — the invoice doesn't
    care what we kept."""
    after: datetime | None = None
    if window is not None:
        after = window.after if window.after.tzinfo else window.after.replace(tzinfo=UTC)

    metas: list[ItemMeta] = []
    bodies: dict[str, RawBody] = {}
    report = FetchReport()
    next_token: str | None = None

    while True:
        batch = min(page_size, max_reads_per_day - report.reads_charged)
        if batch <= 0:
            report.truncated_daily = True
            break

        _reads, spent_usd = ledger.twitter_spend_for(month)
        projection = batch * READ_COST_USD
        if spent_usd + projection > monthly_budget_usd:
            report.budget_exceeded = True  # the batch does not execute
            if audit is not None:
                audit.emit(
                    BUDGET_EXCEEDED,
                    month=month,
                    spent_usd=round(spent_usd, 6),
                    projected_usd=round(projection, 6),
                    budget_usd=monthly_budget_usd,
                )
            break

        params = dict(BOOKMARKS_PARAMS, max_results=str(batch))
        if next_token:
            params["pagination_token"] = next_token
        bookmarks, next_token = parse_bookmarks_page(transport(BOOKMARKS_ENDPOINT, params))
        ledger.add_twitter_spend(month, len(bookmarks), len(bookmarks) * READ_COST_USD)
        report.reads_charged += len(bookmarks)
        report.pages += 1

        passed_watermark = False
        for b in bookmarks:
            if after is not None and b.created_at < after:
                passed_watermark = True  # keep dropping; stop paginating after this page
                continue
            raw = _body_text(b).encode("utf-8")
            metas.append(to_item_meta(b, len(raw)))
            bodies[b.id] = RawBody(external_id=b.id, raw=raw)

        if passed_watermark or not next_token or not bookmarks:
            break

    return metas, bodies, report
