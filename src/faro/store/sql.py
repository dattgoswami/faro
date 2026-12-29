"""SQLAlchemy Core store — one implementation, two dialects (Postgres + SQLite).

Upserts use each dialect's INSERT..ON CONFLICT. The audit log is INSERT-only at
this layer too (no update/delete statements exist against it — see specs/04 §6).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from faro.ids import new_ulid
from faro.pipeline.models import RunStats, SenderStats
from faro.store import schema as s
from faro.store.base import (
    BodyRow,
    BriefingRow,
    ItemRow,
    RunRow,
    SeenStoryRow,
    SourceRow,
    StoryRow,
    TriageRow,
    UpsertStats,
)


def _now() -> datetime:
    return datetime.now(UTC)


class SqlStore:
    def __init__(self, engine: sa.Engine):
        self.engine = engine

    # -- construction ---------------------------------------------------------

    @classmethod
    def from_config(cls, backend: str, sqlite_path: str = "", dsn: str = "") -> SqlStore:
        if backend == "postgres":
            if not dsn:
                raise ValueError("store.backend=postgres requires FARO_DATABASE_URL (faro_app role DSN)")
            engine = sa.create_engine(dsn, pool_pre_ping=True)
        else:
            Path(sqlite_path).parent.mkdir(parents=True, exist_ok=True)
            engine = sa.create_engine(f"sqlite:///{sqlite_path}")
        return cls(engine)

    def create_all(self) -> None:
        """Create schema directly (tests / first local run). Production path is Alembic."""
        s.metadata.create_all(self.engine)
        with self.engine.begin() as cx:
            if self.engine.dialect.name == "sqlite":
                for stmt in s.SQLITE_AUDIT_TRIGGERS:
                    cx.exec_driver_sql(stmt)
            elif self.engine.dialect.name == "postgresql":
                cx.exec_driver_sql(s.PG_AUDIT_TRIGGER)

    def _upsert(self, table: sa.Table):
        return sqlite_insert(table) if self.engine.dialect.name == "sqlite" else pg_insert(table)

    # -- sources / runs -------------------------------------------------------

    def ensure_source(self, kind: str, identity: str) -> SourceRow:
        with self.engine.begin() as cx:
            row = cx.execute(
                sa.select(s.sources).where(s.sources.c.kind == kind, s.sources.c.identity == identity)
            ).mappings().first()
            if row:
                return SourceRow(id=row["id"], kind=kind, identity=identity)
            sid = new_ulid()
            cx.execute(
                s.sources.insert().values(
                    id=sid, kind=kind, identity=identity, config={}, created_at=_now()
                )
            )
            return SourceRow(id=sid, kind=kind, identity=identity)

    def start_run(
        self, briefing_date: date, kind: str, trigger: str, config_hash: str, prompt_version: str
    ) -> RunRow | None:
        with self.engine.begin() as cx:
            if trigger != "replay":
                succeeded = cx.execute(
                    sa.select(s.runs.c.id).where(
                        s.runs.c.briefing_date == briefing_date,
                        s.runs.c.kind == kind,
                        s.runs.c.status == "succeeded",
                    )
                ).first()
                if succeeded:
                    return None
            rid = new_ulid()
            cx.execute(
                s.runs.insert().values(
                    id=rid,
                    briefing_date=briefing_date,
                    kind=kind,
                    trigger=trigger,
                    status="running",
                    started_at=_now(),
                    prompt_version=prompt_version,
                    config_hash=config_hash,
                    stats={},
                )
            )
            return RunRow(id=rid, briefing_date=briefing_date, trigger=trigger)

    def finish_run(
        self, run_id: str, status: str, stats: RunStats, error_summary: str | None = None
    ) -> None:
        with self.engine.begin() as cx:
            cx.execute(
                s.runs.update()
                .where(s.runs.c.id == run_id)
                .values(status=status, finished_at=_now(), stats=stats.model_dump(), error_summary=error_summary)
            )

    # -- items / bodies -------------------------------------------------------

    def upsert_items(self, source_id: str, rows: list[ItemRow]) -> UpsertStats:
        inserted = 0
        with self.engine.begin() as cx:
            for r in rows:
                values = dict(r)
                values.setdefault("id", new_ulid())
                values.setdefault("subject", "")
                values.setdefault("snippet", "")
                stmt = self._upsert(s.items).values(source_id=source_id, **values)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["source_id", "external_id"],
                    set_={
                        "gmail_labels": stmt.excluded.gmail_labels,
                        "snippet": stmt.excluded.snippet,
                        "body_state": stmt.excluded.body_state,
                    },
                )
                result = cx.execute(stmt)
                inserted += result.rowcount or 0
        return UpsertStats(inserted=inserted, updated=len(rows) - inserted)

    def item_ids_by_external(self, source_id: str, external_ids: list[str]) -> dict[str, str]:
        if not external_ids:
            return {}
        with self.engine.begin() as cx:
            rows = cx.execute(
                sa.select(s.items.c.external_id, s.items.c.id).where(
                    s.items.c.source_id == source_id, s.items.c.external_id.in_(external_ids)
                )
            ).all()
        return {ext: iid for ext, iid in rows}

    def save_bodies(self, rows: list[BodyRow]) -> None:
        with self.engine.begin() as cx:
            for r in rows:
                stmt = self._upsert(s.item_bodies).values(**r)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["item_id"],
                    set_={"text_content": stmt.excluded.text_content, "links": stmt.excluded.links, "fetched_at": stmt.excluded.fetched_at},
                )
                cx.execute(stmt)
                cx.execute(
                    s.items.update().where(s.items.c.id == r["item_id"]).values(body_state="fetched")
                )

    def load_bodies(self, item_ids: list[str]) -> dict[str, BodyRow]:
        if not item_ids:
            return {}
        with self.engine.begin() as cx:
            rows = cx.execute(sa.select(s.item_bodies).where(s.item_bodies.c.item_id.in_(item_ids))).mappings().all()
        return {r["item_id"]: BodyRow(item_id=r["item_id"], text_content=r["text_content"], links=r["links"], fetched_at=r["fetched_at"]) for r in rows}

    def items_for_date(self, source_id: str, day_start: datetime, day_end: datetime) -> list[dict]:
        with self.engine.begin() as cx:
            rows = cx.execute(
                sa.select(s.items)
                .where(
                    s.items.c.source_id == source_id,
                    s.items.c.received_at >= day_start,
                    s.items.c.received_at < day_end,
                )
                .order_by(s.items.c.received_at)
            ).mappings().all()
        return [dict(r) for r in rows]

    def sender_stats(self, from_emails: list[str]) -> dict[str, SenderStats]:
        if not from_emails:
            return {}
        with self.engine.begin() as cx:
            rows = cx.execute(
                sa.select(s.items.c.from_email, sa.func.count())
                .where(s.items.c.from_email.in_(from_emails))
                .group_by(s.items.c.from_email)
            ).all()
        counts = dict(rows)
        return {e: SenderStats(prior_count=int(counts.get(e, 0))) for e in from_emails}

    # -- triage / stories / dedupe -------------------------------------------

    def save_triage(self, rows: list[TriageRow]) -> None:
        with self.engine.begin() as cx:
            for r in rows:
                stmt = self._upsert(s.triage_results).values(id=new_ulid(), **r)
                stmt = stmt.on_conflict_do_nothing(index_elements=["item_id", "run_id"])
                cx.execute(stmt)

    def latest_triage_for_items(self, item_ids: list[str]) -> dict[str, dict]:
        if not item_ids:
            return {}
        with self.engine.begin() as cx:
            rows = cx.execute(
                sa.select(s.triage_results)
                .where(s.triage_results.c.item_id.in_(item_ids))
                .order_by(s.triage_results.c.id)
            ).mappings().all()
        latest: dict[str, dict] = {}
        for r in rows:
            latest[r["item_id"]] = dict(r)  # last write (ULID-ordered) wins
        return latest

    def save_stories(self, run_id: str, rows: list[StoryRow]) -> None:
        with self.engine.begin() as cx:
            for r in rows:
                cx.execute(s.stories.insert().values(id=new_ulid(), run_id=run_id, **r))

    def seen_fingerprints(self, within_days: int, as_of: date | None = None) -> list[dict]:
        cutoff = (as_of or date.today()) - timedelta(days=within_days)
        with self.engine.begin() as cx:
            rows = cx.execute(sa.select(s.seen_stories).where(s.seen_stories.c.last_seen >= cutoff)).mappings().all()
        return [dict(r) for r in rows]

    def upsert_seen(self, rows: list[SeenStoryRow]) -> None:
        with self.engine.begin() as cx:
            for r in rows:
                stmt = self._upsert(s.seen_stories).values(
                    fingerprint=r["fingerprint"],
                    fp_kind=r["fp_kind"],
                    canonical=r["canonical"],
                    first_seen=r["day"],
                    last_seen=r["day"],
                    times_seen=1,
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=["fingerprint"],
                    set_={"last_seen": r["day"], "times_seen": s.seen_stories.c.times_seen + 1},
                )
                cx.execute(stmt)

    # -- briefings -------------------------------------------------------------

    def record_briefing(self, row: BriefingRow) -> str:
        with self.engine.begin() as cx:
            existing = cx.execute(
                sa.select(s.briefings.c.id, s.briefings.c.sent_at).where(
                    s.briefings.c.briefing_date == row["briefing_date"],
                    s.briefings.c.kind == row.get("kind", "morning"),
                )
            ).first()
            if existing:
                bid, sent_at = existing
                if sent_at is None:
                    cx.execute(
                        s.briefings.update()
                        .where(s.briefings.c.id == bid)
                        .values(
                            run_id=row["run_id"],
                            subject=row["subject"],
                            markdown=row["markdown"],
                            html_bytes=row["html_bytes"],
                            counts=row["counts"],
                            rendered_at=row["rendered_at"],
                        )
                    )
                return bid
            bid = new_ulid()
            cx.execute(s.briefings.insert().values(id=bid, **row))
            return bid

    def get_briefing(self, briefing_date: date, kind: str) -> dict | None:
        with self.engine.begin() as cx:
            row = cx.execute(
                sa.select(s.briefings).where(
                    s.briefings.c.briefing_date == briefing_date, s.briefings.c.kind == kind
                )
            ).mappings().first()
        return dict(row) if row else None

    def mark_sent(self, briefing_id: str, gmail_message_id: str, force: bool = False) -> bool:
        with self.engine.begin() as cx:
            stmt = (
                s.briefings.update()
                .where(s.briefings.c.id == briefing_id)
                .values(sent_at=_now(), gmail_message_id=gmail_message_id, send_error=None)
            )
            if not force:
                stmt = stmt.where(s.briefings.c.sent_at.is_(None))
            return (cx.execute(stmt).rowcount or 0) == 1

    # -- retention / watermark / audit ----------------------------------------

    def purge_bodies(self, older_than_days: int) -> int:
        cutoff = _now() - timedelta(days=older_than_days)
        with self.engine.begin() as cx:
            old_ids = [
                r[0]
                for r in cx.execute(
                    sa.select(s.item_bodies.c.item_id).where(s.item_bodies.c.fetched_at < cutoff)
                ).all()
            ]
            if not old_ids:
                return 0
            cx.execute(s.item_bodies.delete().where(s.item_bodies.c.item_id.in_(old_ids)))
            cx.execute(s.items.update().where(s.items.c.id.in_(old_ids)).values(body_state="purged"))
            return len(old_ids)

    def last_watermark(self, source_id: str) -> datetime | None:
        with self.engine.begin() as cx:
            value = cx.execute(
                sa.select(sa.func.max(s.items.c.received_at)).where(s.items.c.source_id == source_id)
            ).scalar()
        if value is None:
            return None
        if isinstance(value, str):  # SQLite returns ISO strings for aggregate results
            value = datetime.fromisoformat(value)
        return value if value.tzinfo else value.replace(tzinfo=UTC)

    # -- twitter spend ledger (specs/05 §1.1) ----------------------------------

    def twitter_spend_for(self, month: str) -> tuple[int, float]:
        with self.engine.begin() as cx:
            row = cx.execute(
                sa.select(s.twitter_spend.c.reads, s.twitter_spend.c.estimated_usd).where(
                    s.twitter_spend.c.month == month
                )
            ).first()
        return (int(row[0]), float(row[1])) if row else (0, 0.0)

    def add_twitter_spend(self, month: str, reads: int, estimated_usd: float) -> None:
        stmt = self._upsert(s.twitter_spend).values(
            month=month, reads=reads, estimated_usd=estimated_usd
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["month"],
            set_={
                "reads": s.twitter_spend.c.reads + reads,
                "estimated_usd": s.twitter_spend.c.estimated_usd + estimated_usd,
            },
        )
        with self.engine.begin() as cx:
            cx.execute(stmt)

    def audit(
        self, run_id: str | None, event: str, item_id: str | None = None, payload: dict[str, Any] | None = None
    ) -> None:
        with self.engine.begin() as cx:
            cx.execute(
                s.audit_log.insert().values(
                    ts=_now(), run_id=run_id, event=event, item_id=item_id, payload=payload or {}
                )
            )
