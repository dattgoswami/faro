"""Pipeline stage contracts — the normative interfaces from specs/02 §3."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

Verdict = Literal["pass", "fail", "none", "unknown"]
Category = Literal[
    "newsletter",
    "direct_ask",
    "deadline_renewal",
    "invoice_receipt",
    "security_auth",
    "travel_calendar",
    "finance",
    "job_recruiting",
    "promotion",
    "notification",
    "social_bookmark",  # taxonomy extension: curated social items (specs/05 §5)
    "other",
]

CATEGORIES: tuple[str, ...] = (
    "newsletter",
    "direct_ask",
    "deadline_renewal",
    "invoice_receipt",
    "security_auth",
    "travel_calendar",
    "finance",
    "job_recruiting",
    "promotion",
    "notification",
    "social_bookmark",
    "other",
)

BandName = Literal["critical", "high", "moderate", "low", "noise"]


def band_of(importance: int) -> BandName:
    """Importance bands per specs/02 §7."""
    if importance >= 90:
        return "critical"
    if importance >= 70:
        return "high"
    if importance >= 40:
        return "moderate"
    if importance >= 10:
        return "low"
    return "noise"


class AuthResults(BaseModel):
    spf: Verdict = "unknown"
    dkim: Verdict = "unknown"
    dmarc: Verdict = "unknown"


class Link(BaseModel):
    url: str
    domain: str
    text: str | None = None


class EmailSignals(BaseModel):
    gmail_categories: list[str] = []
    has_list_unsubscribe: bool = False
    list_id: str | None = None
    precedence_bulk: bool = False
    auth: AuthResults = AuthResults()
    is_noreply: bool = False
    sender_prior_count: int = 0
    sender_is_vip: bool = False
    sender_is_muted: bool = False


class NormalizedEmail(BaseModel):
    item_id: str
    from_email: str
    from_name: str | None = None
    subject: str
    received_at: AwareDatetime
    text: str  # cleaned body; "" when body_state != fetched
    truncated: bool = False
    links: list[Link] = []
    signals: EmailSignals = EmailSignals()
    reply_to: str | None = None
    snippet: str = ""
    rfc822_message_id: str | None = None


class RuleVerdict(BaseModel):
    decided_category: Category | None = None
    suppress: bool = False
    importance_floor: int | None = None
    hints: list[str] = []


class Deadline(BaseModel):
    at: AwareDatetime | None = None
    text: str


class TriageResult(BaseModel):
    item_id: str
    category: Category
    importance: Annotated[int, Field(ge=0, le=100)]
    action_required: bool = False
    deadline: Deadline | None = None
    summary: Annotated[str, StringConstraints(max_length=280)]
    rationale: Annotated[str, StringConstraints(max_length=500)]


class Story(BaseModel):
    source_item_id: str
    title: str
    url: str | None = None
    entities: list[str] = []
    topic: str = ""
    summary: Annotated[str, StringConstraints(max_length=600)]


class SourceRef(BaseModel):
    item_id: str
    label: str


class BriefingItem(BaseModel):
    headline: Annotated[str, StringConstraints(max_length=160)]
    body: Annotated[str, StringConstraints(max_length=700)]
    relevance_note: Annotated[str, StringConstraints(max_length=200)] | None = None
    action_note: Annotated[str, StringConstraints(max_length=200)] | None = None
    source_refs: list[SourceRef] = []


class Section(BaseModel):
    name: str
    items: list[BriefingItem] = []


class AttentionItem(BaseModel):
    item_id: str
    headline: Annotated[str, StringConstraints(max_length=160)]
    why: Annotated[str, StringConstraints(max_length=280)]
    deadline: Deadline | None = None
    gmail_link: str = ""
    possible_spoof: bool = False


class OneLiner(BaseModel):
    item_id: str
    text: Annotated[str, StringConstraints(max_length=120)]


class ProcessingError(BaseModel):
    item_id: str
    stage: str
    message: str


class RunStats(BaseModel):
    fetched: int = 0
    newsletters: int = 0
    stories_extracted: int = 0
    stories_after_dedupe: int = 0
    llm_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    providers_used: list[str] = []
    degraded: bool = False
    suppressed_low: int = 0
    suppressed_muted: int = 0
    skipped_oversize: int = 0


class Briefing(BaseModel):
    briefing_date: date
    attention: list[AttentionItem] = []
    sections: list[Section] = []
    also_received: list[OneLiner] = []
    suppressed_count: int = 0
    errors: list[ProcessingError] = []
    stats: RunStats = RunStats()
    conservation_ok: bool = True
    quiet_day: bool = False


# ---- fetch-side supporting models (specs/02 §4) ----------------------------


class FetchWindow(BaseModel):
    after: datetime
    reason: str = "watermark-2h"


class ItemMeta(BaseModel):
    external_id: str
    thread_id: str | None = None
    rfc822_message_id: str | None = None
    received_at: AwareDatetime
    from_email: str
    from_name: str | None = None
    from_domain: str
    reply_to: str | None = None
    subject: str
    snippet: str = ""
    gmail_labels: list[str] = []
    size_estimate: int = 0
    list_id: str | None = None
    has_list_unsubscribe: bool = False
    auth_results: AuthResults = AuthResults()
    is_noreply: bool = False
    precedence_bulk: bool = False


class RawBody(BaseModel):
    external_id: str
    raw: bytes


class SenderStats(BaseModel):
    prior_count: int = 0


class Rendered(BaseModel):
    subject: str
    text_plain: str
    html: str
    html_bytes: int


class SendReceipt(BaseModel):
    gmail_message_id: str
    sent_at: AwareDatetime


# ---- LLM structured-output envelopes ---------------------------------------


class StoryList(BaseModel):
    stories: list[Story] = []


class SectionList(BaseModel):
    sections: list[Section] = []


class AttentionPolishItem(BaseModel):
    item_id: str
    headline: Annotated[str, StringConstraints(max_length=160)]
    why: Annotated[str, StringConstraints(max_length=280)]


class AttentionPolish(BaseModel):
    items: list[AttentionPolishItem] = []
