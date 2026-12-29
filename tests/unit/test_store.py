"""Store invariants: upsert idempotency, run guard, send CAS, append-only audit, purge."""

from datetime import UTC, date, datetime, timedelta

import pytest
import sqlalchemy as sa

from faro.pipeline.models import RunStats
from faro.store.base import BodyRow, BriefingRow, ItemRow
from faro.store.sql import SqlStore


@pytest.fixture()
def store(tmp_path):
    st = SqlStore.from_config("sqlite", sqlite_path=str(tmp_path / "t.db"))
    st.create_all()
    return st


def _item(external_id: str, **kw) -> ItemRow:
    base: ItemRow = ItemRow(
        external_id=external_id,
        received_at=datetime.now(UTC),
        from_email="a@example.com",
        from_domain="example.com",
        subject="s",
        snippet="sn",
        gmail_labels=["INBOX"],
        size_estimate=100,
        has_list_unsubscribe=False,
        auth_results={},
        is_noreply=False,
        body_state="pending",
    )
    base.update(kw)  # type: ignore[typeddict-item]
    return base


def test_upsert_items_idempotent(store):
    src = store.ensure_source("gmail", "me@example.com")
    store.upsert_items(src["id"], [_item("x1"), _item("x2")])
    store.upsert_items(src["id"], [_item("x1"), _item("x2")])  # refetch overlap
    ids = store.item_ids_by_external(src["id"], ["x1", "x2"])
    assert len(ids) == 2


def test_start_run_guard_and_replay_bypass(store):
    d = date(2026, 7, 8)
    run = store.start_run(d, "morning", "cron", "h", "p1")
    assert run is not None
    store.finish_run(run["id"], "succeeded", RunStats())
    assert store.start_run(d, "morning", "cron", "h", "p1") is None  # dual-cron guard
    assert store.start_run(d, "morning", "replay", "h", "p1") is not None  # replay bypasses


def test_mark_sent_cas_exactly_once(store):
    d = date(2026, 7, 8)
    run = store.start_run(d, "morning", "cron", "h", "p1")
    bid = store.record_briefing(
        BriefingRow(
            run_id=run["id"], briefing_date=d, kind="morning", subject="s",
            markdown="m", html_bytes=10, counts={}, rendered_at=datetime.now(UTC),
        )
    )
    assert store.mark_sent(bid, "gm-1") is True
    assert store.mark_sent(bid, "gm-2") is False  # second send blocked
    assert store.mark_sent(bid, "gm-3", force=True) is True  # audited --force-resend path


def test_record_briefing_upsert_protects_sent_content(store):
    d = date(2026, 7, 8)
    run = store.start_run(d, "morning", "cron", "h", "p1")
    row = BriefingRow(
        run_id=run["id"], briefing_date=d, kind="morning", subject="v1",
        markdown="v1", html_bytes=1, counts={}, rendered_at=datetime.now(UTC),
    )
    bid = store.record_briefing(row)
    row2 = dict(row) | {"subject": "v2", "markdown": "v2"}
    assert store.record_briefing(row2) == bid  # unsent → replaced in place
    assert store.get_briefing(d, "morning")["subject"] == "v2"
    store.mark_sent(bid, "gm-1")
    row3 = dict(row) | {"subject": "v3", "markdown": "v3"}
    store.record_briefing(row3)
    assert store.get_briefing(d, "morning")["subject"] == "v2"  # sent content is history


def test_audit_is_append_only(store):
    store.audit(None, "run_started", payload={"trigger": "manual"})
    with store.engine.begin() as cx:
        with pytest.raises(sa.exc.DatabaseError):
            cx.exec_driver_sql("UPDATE audit_log SET event = 'tampered'")
    with store.engine.begin() as cx:
        with pytest.raises(sa.exc.DatabaseError):
            cx.exec_driver_sql("DELETE FROM audit_log")


def test_purge_keeps_metadata_and_audit(store):
    src = store.ensure_source("gmail", "me@example.com")
    store.upsert_items(src["id"], [_item("old1")])
    ids = store.item_ids_by_external(src["id"], ["old1"])
    old = datetime.now(UTC) - timedelta(days=30)
    store.save_bodies([BodyRow(item_id=ids["old1"], text_content="secret", links=[], fetched_at=old)])
    store.audit(None, "item_triaged", item_id=ids["old1"], payload={"category": "other"})

    assert store.purge_bodies(7) == 1
    assert store.load_bodies([ids["old1"]]) == {}  # body gone
    with store.engine.begin() as cx:
        state = cx.exec_driver_sql("SELECT body_state FROM items").scalar()
        audit_count = cx.exec_driver_sql("SELECT count(*) FROM audit_log").scalar()
    assert state == "purged"  # metadata retained with purged marker
    assert audit_count == 1  # audit untouched


def test_sender_stats_rare_sender_signal(store):
    src = store.ensure_source("gmail", "me@example.com")
    store.upsert_items(src["id"], [_item(f"m{i}", from_email="often@example.com") for i in range(5)])
    store.upsert_items(src["id"], [_item("r1", from_email="rare@example.net", from_domain="example.net")])
    stats = store.sender_stats(["often@example.com", "rare@example.net", "never@x.com"])
    assert stats["often@example.com"].prior_count == 5
    assert stats["rare@example.net"].prior_count == 1
    assert stats["never@x.com"].prior_count == 0
