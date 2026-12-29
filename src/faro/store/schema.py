"""The nine tables (specs/02 §12), portable across Postgres and SQLite.

Portability choices (recorded in DECISIONS.md): JSON columns instead of PG-only
ARRAY/JSONB; BigInteger-with-SQLite-variant for the audit sequence.
"""

from __future__ import annotations

import sqlalchemy as sa

metadata = sa.MetaData()

sources = sa.Table(
    "sources",
    metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("kind", sa.String(32), nullable=False),
    sa.Column("identity", sa.String(320), nullable=False),
    sa.Column("config", sa.JSON, nullable=False, default=dict),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("kind", "identity", name="uq_sources_kind_identity"),
)

runs = sa.Table(
    "runs",
    metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("briefing_date", sa.Date, nullable=False),
    sa.Column("kind", sa.String(16), nullable=False, default="morning"),
    sa.Column("trigger", sa.String(16), nullable=False),  # cron | manual | replay
    sa.Column("status", sa.String(16), nullable=False),  # running|succeeded|partial|failed|skipped
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.Column("prompt_version", sa.String(16), nullable=False),
    sa.Column("config_hash", sa.String(32), nullable=False),
    sa.Column("stats", sa.JSON, nullable=False, default=dict),
    sa.Column("error_summary", sa.Text),
    sa.Index("ix_runs_date_status", "briefing_date", "status"),
)

items = sa.Table(
    "items",
    metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("source_id", sa.String(40), sa.ForeignKey("sources.id"), nullable=False),
    sa.Column("external_id", sa.String(128), nullable=False),
    sa.Column("thread_id", sa.String(128)),
    sa.Column("rfc822_message_id", sa.String(998)),
    sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("from_email", sa.String(320), nullable=False),
    sa.Column("from_name", sa.String(256)),
    sa.Column("from_domain", sa.String(256), nullable=False),
    sa.Column("reply_to", sa.String(320)),
    sa.Column("subject", sa.Text, nullable=False, default=""),
    sa.Column("snippet", sa.Text, nullable=False, default=""),
    sa.Column("gmail_labels", sa.JSON, nullable=False, default=list),
    sa.Column("size_estimate", sa.Integer, nullable=False, default=0),
    sa.Column("list_id", sa.String(256)),
    sa.Column("has_list_unsubscribe", sa.Boolean, nullable=False, default=False),
    sa.Column("auth_results", sa.JSON, nullable=False, default=dict),
    sa.Column("is_noreply", sa.Boolean, nullable=False, default=False),
    sa.Column("first_seen_run", sa.String(40)),
    sa.Column("body_state", sa.String(20), nullable=False, default="pending"),
    sa.UniqueConstraint("source_id", "external_id", name="uq_items_source_external"),
    sa.Index("ix_items_received_at", "received_at"),
    sa.Index("ix_items_from_email", "from_email"),
)

item_bodies = sa.Table(
    "item_bodies",
    metadata,
    sa.Column("item_id", sa.String(40), sa.ForeignKey("items.id"), primary_key=True),
    sa.Column("text_content", sa.Text, nullable=False, default=""),
    sa.Column("links", sa.JSON, nullable=False, default=list),
    sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
)

triage_results = sa.Table(
    "triage_results",
    metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("item_id", sa.String(40), sa.ForeignKey("items.id"), nullable=False),
    sa.Column("run_id", sa.String(40), sa.ForeignKey("runs.id"), nullable=False),
    sa.Column("method", sa.String(16), nullable=False),  # rules | llm | fallback
    sa.Column("model", sa.String(128)),
    sa.Column("category", sa.String(32), nullable=False),
    sa.Column("importance", sa.SmallInteger, nullable=False),
    sa.Column("action_required", sa.Boolean, nullable=False, default=False),
    sa.Column("deadline_at", sa.DateTime(timezone=True)),
    sa.Column("deadline_text", sa.Text),
    sa.Column("summary", sa.Text, nullable=False, default=""),
    sa.Column("rationale", sa.Text, nullable=False, default=""),
    sa.Column("signals", sa.JSON, nullable=False, default=dict),
    sa.UniqueConstraint("item_id", "run_id", name="uq_triage_item_run"),
)

stories = sa.Table(
    "stories",
    metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("run_id", sa.String(40), sa.ForeignKey("runs.id"), nullable=False),
    sa.Column("newsletter_item_id", sa.String(40), sa.ForeignKey("items.id"), nullable=False),
    sa.Column("title", sa.Text, nullable=False),
    sa.Column("url_canonical", sa.Text),
    sa.Column("domain", sa.String(256)),
    sa.Column("entities", sa.JSON, nullable=False, default=list),
    sa.Column("topic", sa.String(128), nullable=False, default=""),
    sa.Column("summary", sa.Text, nullable=False, default=""),
)

seen_stories = sa.Table(
    "seen_stories",
    metadata,
    sa.Column("fingerprint", sa.String(64), primary_key=True),
    sa.Column("fp_kind", sa.String(8), nullable=False),  # url | title
    sa.Column("canonical", sa.Text, nullable=False),
    sa.Column("first_seen", sa.Date, nullable=False),
    sa.Column("last_seen", sa.Date, nullable=False),
    sa.Column("times_seen", sa.Integer, nullable=False, default=1),
)

briefings = sa.Table(
    "briefings",
    metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("run_id", sa.String(40), sa.ForeignKey("runs.id"), nullable=False),
    sa.Column("briefing_date", sa.Date, nullable=False),
    sa.Column("kind", sa.String(16), nullable=False, default="morning"),
    sa.Column("subject", sa.Text, nullable=False),
    sa.Column("markdown", sa.Text, nullable=False),
    sa.Column("html_bytes", sa.Integer, nullable=False, default=0),
    sa.Column("counts", sa.JSON, nullable=False, default=dict),
    sa.Column("rendered_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("sent_at", sa.DateTime(timezone=True)),
    sa.Column("gmail_message_id", sa.String(128)),
    sa.Column("send_error", sa.Text),
    sa.UniqueConstraint("briefing_date", "kind", name="uq_briefings_date_kind"),
)

audit_log = sa.Table(
    "audit_log",
    metadata,
    sa.Column(
        "seq",
        sa.BigInteger().with_variant(sa.Integer, "sqlite"),
        sa.Identity(),
        primary_key=True,
    ),
    sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
    sa.Column("run_id", sa.String(40)),
    sa.Column("event", sa.String(64), nullable=False),
    sa.Column("item_id", sa.String(40)),
    sa.Column("payload", sa.JSON, nullable=False, default=dict),
)

# Spend ledger for the one non-free connector (specs/05 §1.1): keyed by
# user-local calendar month; enforcement reads it BEFORE every fetch batch.
twitter_spend = sa.Table(
    "twitter_spend",
    metadata,
    sa.Column("month", sa.String(7), primary_key=True),  # "YYYY-MM"
    sa.Column("reads", sa.Integer, nullable=False, default=0),
    sa.Column("estimated_usd", sa.Float, nullable=False, default=0.0),
)

SQLITE_AUDIT_TRIGGERS = [
    """
    CREATE TRIGGER IF NOT EXISTS audit_log_no_update
    BEFORE UPDATE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
    """,
    """
    CREATE TRIGGER IF NOT EXISTS audit_log_no_del
    BEFORE DELETE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
    """,
]

PG_AUDIT_TRIGGER = """
CREATE OR REPLACE FUNCTION audit_log_block_mutation() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only (blocked %)', TG_OP;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS audit_log_no_mutation ON audit_log;
CREATE TRIGGER audit_log_no_mutation
  BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION audit_log_block_mutation();
"""
