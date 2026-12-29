"""Store protocol — the narrow, typed state surface from specs/01 §5."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Protocol, TypedDict

from faro.pipeline.models import RunStats, SenderStats


class SourceRow(TypedDict):
    id: str
    kind: str
    identity: str


class RunRow(TypedDict):
    id: str
    briefing_date: date
    trigger: str


class ItemRow(TypedDict, total=False):
    id: str  # optional stable id (fixture mode); defaults to a fresh ULID
    external_id: str
    thread_id: str | None
    rfc822_message_id: str | None
    received_at: datetime
    from_email: str
    from_name: str | None
    from_domain: str
    reply_to: str | None
    subject: str
    snippet: str
    gmail_labels: list[str]
    size_estimate: int
    list_id: str | None
    has_list_unsubscribe: bool
    auth_results: dict
    is_noreply: bool
    body_state: str


class UpsertStats(TypedDict):
    inserted: int
    updated: int


class BodyRow(TypedDict):
    item_id: str
    text_content: str
    links: list[dict]
    fetched_at: datetime


class TriageRow(TypedDict, total=False):
    item_id: str
    run_id: str
    method: str
    model: str | None
    category: str
    importance: int
    action_required: bool
    deadline_at: datetime | None
    deadline_text: str | None
    summary: str
    rationale: str
    signals: dict


class StoryRow(TypedDict, total=False):
    newsletter_item_id: str
    title: str
    url_canonical: str | None
    domain: str | None
    entities: list[str]
    topic: str
    summary: str


class SeenStoryRow(TypedDict):
    fingerprint: str
    fp_kind: str
    canonical: str
    day: date


class BriefingRow(TypedDict, total=False):
    run_id: str
    briefing_date: date
    kind: str
    subject: str
    markdown: str
    html_bytes: int
    counts: dict
    rendered_at: datetime


class Store(Protocol):
    def ensure_source(self, kind: str, identity: str) -> SourceRow: ...

    def start_run(
        self,
        briefing_date: date,
        kind: str,
        trigger: str,
        config_hash: str,
        prompt_version: str,
    ) -> RunRow | None:
        """None when the date already succeeded (dual-cron guard). trigger='replay' bypasses."""
        ...

    def finish_run(
        self, run_id: str, status: str, stats: RunStats, error_summary: str | None = None
    ) -> None: ...

    def upsert_items(self, source_id: str, rows: list[ItemRow]) -> UpsertStats: ...

    def save_bodies(self, rows: list[BodyRow]) -> None: ...

    def item_ids_by_external(self, source_id: str, external_ids: list[str]) -> dict[str, str]: ...

    def load_bodies(self, item_ids: list[str]) -> dict[str, BodyRow]: ...

    def items_for_date(self, source_id: str, day_start: datetime, day_end: datetime) -> list[dict]: ...

    def sender_stats(self, from_emails: list[str]) -> dict[str, SenderStats]: ...

    def save_triage(self, rows: list[TriageRow]) -> None: ...

    def latest_triage_for_items(self, item_ids: list[str]) -> dict[str, dict]: ...

    def save_stories(self, run_id: str, rows: list[StoryRow]) -> None: ...

    def seen_fingerprints(self, within_days: int, as_of: date | None = None) -> list[dict]: ...

    def upsert_seen(self, rows: list[SeenStoryRow]) -> None: ...

    def record_briefing(self, row: BriefingRow) -> str:
        """Upsert on (briefing_date, kind); returns briefing id. Content is only
        replaced while sent_at is NULL — a sent briefing's stored content is history."""
        ...

    def get_briefing(self, briefing_date: date, kind: str) -> dict | None: ...

    def mark_sent(self, briefing_id: str, gmail_message_id: str, force: bool = False) -> bool:
        """Check-and-set on sent_at IS NULL; force=True re-stamps (audited --force-resend)."""
        ...

    def purge_bodies(self, older_than_days: int) -> int: ...

    def last_watermark(self, source_id: str) -> datetime | None: ...

    def twitter_spend_for(self, month: str) -> tuple[int, float]:
        """(reads, estimated_usd) for a user-local "YYYY-MM" month; (0, 0.0) if unseen."""
        ...

    def add_twitter_spend(self, month: str, reads: int, estimated_usd: float) -> None: ...

    def audit(
        self,
        run_id: str | None,
        event: str,
        item_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None: ...
