"""Twitter/X bookmarks connector: budget hard-stop + spend ledger, exact-scope
assertion, specs/05 §4 mapping, social_bookmark rules-triage, attention
hard-exclusion, config validation. Zero network — pages come from disk through
an injected transport."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from pydantic import ValidationError

from faro.audit import AuditWriter
from faro.config import TriageConfig, TwitterConnectorConfig, load_config
from faro.connectors import CONNECTORS
from faro.connectors.twitter import TwitterConnector
from faro.connectors.twitter.auth import SCOPES, ScopeError, check_scope_set
from faro.connectors.twitter.fetch import (
    READ_COST_USD,
    fetch_bookmarks,
    month_key,
)
from faro.connectors.twitter.normalize import bookmark_verdict, normalize
from faro.pipeline.attention import build_also_received, select_attention
from faro.pipeline.models import FetchWindow, NormalizedEmail, SenderStats, TriageResult
from faro.pipeline.triage import triage
from faro.store import schema as schema_mod
from faro.store.sql import SqlStore

FIXTURES = Path(__file__).parents[1] / "fixtures" / "twitter"
MONTH = "2026-07"
WIDE = FetchWindow(after=datetime(2026, 1, 1, tzinfo=UTC), reason="test-wide")
MID = FetchWindow(after=datetime(2026, 7, 5, tzinfo=UTC), reason="test-watermark")


class DictLedger:
    def __init__(self):
        self.by_month: dict[str, tuple[int, float]] = {}

    def twitter_spend_for(self, month):
        return self.by_month.get(month, (0, 0.0))

    def add_twitter_spend(self, month, reads, estimated_usd):
        r, u = self.by_month.get(month, (0, 0.0))
        self.by_month[month] = (r + reads, u + estimated_usd)


class BoomRouter:
    """Bookmarks skip LLM triage — any call is a test failure."""

    def call(self, *a, **k):
        raise AssertionError("LLM must never be consulted for a bookmark")


def paged_transport(calls=None):
    pages = {
        None: (FIXTURES / "bookmarks_page1.json").read_bytes(),
        "tok-page2": (FIXTURES / "bookmarks_page2.json").read_bytes(),
    }

    def transport(endpoint: str, params: dict[str, str]) -> bytes:
        if calls is not None:
            calls.append((endpoint, dict(params)))
        return pages[params.get("pagination_token")]

    return transport


def sql_store(tmp_path) -> SqlStore:
    st = SqlStore.from_config("sqlite", sqlite_path=str(tmp_path / "t.db"))
    st.create_all()
    return st


def audit_events(store: SqlStore) -> list[tuple[str, dict]]:
    with store.engine.begin() as cx:
        rows = cx.execute(
            sa.select(schema_mod.audit_log.c.event, schema_mod.audit_log.c.payload)
        ).all()
    return [(r[0], r[1] if isinstance(r[1], dict) else json.loads(r[1])) for r in rows]


# ---- config validation ------------------------------------------------------


def test_disabled_needs_no_budget():
    cfg = TwitterConnectorConfig()
    assert cfg.enabled is False and cfg.monthly_budget_usd is None
    assert cfg.mode == "bookmarks"


def test_enabled_requires_monthly_budget():
    with pytest.raises(ValidationError, match="monthly_budget_usd"):
        TwitterConnectorConfig(enabled=True)


def test_enabled_with_budget_ok():
    cfg = TwitterConnectorConfig(enabled=True, monthly_budget_usd=2.0)
    assert cfg.monthly_budget_usd == 2.0


def test_list_mode_requires_list_ids():
    with pytest.raises(ValidationError, match="list_ids"):
        TwitterConnectorConfig(enabled=True, monthly_budget_usd=6.0, mode="list")


def test_home_timeline_is_not_a_mode():
    with pytest.raises(ValidationError):
        TwitterConnectorConfig(mode="home_timeline")


def test_load_config_parses_twitter_block(tmp_path):
    (tmp_path / "faro.toml").write_text(
        "[connectors.twitter]\nenabled = true\nmonthly_budget_usd = 1.5\nmax_reads_per_day = 20\n"
    )
    cfg = load_config(tmp_path)
    tw = cfg.connectors.twitter
    assert tw.enabled and tw.monthly_budget_usd == 1.5 and tw.max_reads_per_day == 20


def test_load_config_defaults_off(tmp_path):
    (tmp_path / "faro.toml").write_text("[schedule]\nlocal_time = \"07:00\"\n")
    tw = load_config(tmp_path).connectors.twitter
    assert tw.enabled is False and tw.monthly_budget_usd is None


# ---- exact-scope assertion --------------------------------------------------


def test_exact_scopes_pass():
    check_scope_set(set(SCOPES))


def test_broader_refuses():
    with pytest.raises(ScopeError, match="extra"):
        check_scope_set(set(SCOPES) | {"tweet.write"})


def test_narrower_refuses():
    with pytest.raises(ScopeError, match="missing"):
        check_scope_set(set(SCOPES) - {"list.read"})


def test_connector_refuses_before_any_fetch_on_drift(tmp_path):
    store = sql_store(tmp_path)
    calls = []
    conn = TwitterConnector(
        TwitterConnectorConfig(enabled=True, monthly_budget_usd=2.0),
        paged_transport(calls),
        store,
        MONTH,
        granted_scopes=set(SCOPES) - {"bookmark.read"},
        audit=AuditWriter(store),
    )
    with pytest.raises(ScopeError):
        conn.fetch(WIDE)
    assert calls == []  # refused BEFORE any transport call
    assert "scope_check_failed" in [e for e, _ in audit_events(store)]


# ---- mapping (specs/05 §4) --------------------------------------------------


def test_bookmark_mapping():
    metas, bodies, report = fetch_bookmarks(
        paged_transport(), DictLedger(), MONTH, 2.0, 50, window=WIDE
    )
    assert len(metas) == 5 and report.pages == 2
    first = metas[0]
    assert first.external_id == "1942801122334455661"  # tweet id, never a hash
    assert first.thread_id == "1942801122334455661"  # conversation_id
    assert first.received_at == datetime(2026, 7, 9, 14, 23, tzinfo=UTC)  # created_at
    assert first.from_name == "@MiraBuilds (Mira Okafor)"
    assert first.from_domain == "x.com"
    assert first.subject.startswith("Postgres 18 async I/O") and len(first.subject) <= 80
    # t.co replaced by expanded_url in the body
    assert b"blog.aurora.dev/postgres-18-async-io" in bodies[first.external_id].raw
    assert b"t.co/abc123" not in bodies[first.external_id].raw


def test_note_tweet_expansion_and_reply_thread():
    metas, bodies, _ = fetch_bookmarks(paged_transport(), DictLedger(), MONTH, 2.0, 50, window=WIDE)
    note = metas[1]
    assert note.thread_id == "1942600000000000001"  # a reply: conversation root differs
    assert b"injected transports" in bodies[note.external_id].raw
    assert b"Short version outgrown" not in bodies[note.external_id].raw


def test_media_described_never_fetched():
    metas, bodies, _ = fetch_bookmarks(paged_transport(), DictLedger(), MONTH, 2.0, 50, window=WIDE)
    raw = bodies[metas[2].external_id].raw.decode()
    assert "[photo — Terminal showing faro run output with 42 items triaged]" in raw
    assert "[video, 2:31]" in raw


def test_watermark_stops_pagination_and_filters():
    ledger = DictLedger()
    metas, _, report = fetch_bookmarks(paged_transport(), ledger, MONTH, 2.0, 50, window=MID)
    assert [m.external_id for m in metas] == [
        "1942801122334455661",
        "1942654433221100992",
        "1942512299887766553",
    ]
    # page 2 was fetched (watermark inside it) and charged, its old items dropped
    assert report.pages == 2 and report.reads_charged == 5
    assert ledger.by_month[MONTH] == (5, pytest.approx(5 * READ_COST_USD))


# ---- budget: hard stop, not advisory (specs/05 §1.1) --------------------------


def test_budget_cap_refuses_batch_and_audits(tmp_path):
    store = sql_store(tmp_path)
    store.add_twitter_spend(MONTH, 1990, 1.999)  # month nearly spent
    calls = []
    conn = TwitterConnector(
        TwitterConnectorConfig(enabled=True, monthly_budget_usd=2.0),
        paged_transport(calls),
        store,
        MONTH,
        audit=AuditWriter(store),
    )
    metas, bodies = conn.fetch(WIDE)
    assert metas == [] and bodies == {} and calls == []  # the batch never executed
    assert conn.last_report.budget_exceeded is True
    events = audit_events(store)
    assert ("budget_exceeded", {"month": MONTH, "spent_usd": 1.999,
                                "projected_usd": pytest.approx(0.05),
                                "budget_usd": 2.0}) in [
        (e, p) for e, p in events if e == "budget_exceeded"
    ]
    assert store.twitter_spend_for(MONTH) == (1990, pytest.approx(1.999))  # nothing charged


def test_budget_stops_mid_pagination():
    ledger = DictLedger()
    metas, _, report = fetch_bookmarks(
        paged_transport(), ledger, MONTH, 0.005, 50, window=WIDE, page_size=3
    )
    assert len(metas) == 3 and report.pages == 1  # page 2's projection would cross the cap
    assert report.budget_exceeded is True
    assert ledger.by_month[MONTH] == (3, pytest.approx(0.003))


def test_daily_cap_truncates():
    calls = []
    _, _, report = fetch_bookmarks(
        paged_transport(calls), DictLedger(), MONTH, 2.0, 3, window=WIDE
    )
    assert len(calls) == 1 and report.reads_charged == 3
    assert report.truncated_daily is True  # reported, never silent


def test_ledger_accumulates_per_month(tmp_path):
    store = sql_store(tmp_path)  # twitter_spend arrives via create_all()
    assert store.twitter_spend_for(MONTH) == (0, 0.0)
    store.add_twitter_spend(MONTH, 3, 0.003)
    store.add_twitter_spend(MONTH, 2, 0.002)
    store.add_twitter_spend("2026-08", 1, 0.001)
    assert store.twitter_spend_for(MONTH) == (5, pytest.approx(0.005))
    assert store.twitter_spend_for("2026-08") == (1, pytest.approx(0.001))


def test_month_key_is_user_local_calendar():
    assert month_key(datetime(2026, 7, 1, 0, 5)) == "2026-07"


# ---- rules-triage: bookmarking IS the triage (specs/05 §5) --------------------


def normalized_bookmark(prior_count=0) -> NormalizedEmail:
    metas, bodies, _ = fetch_bookmarks(paged_transport(), DictLedger(), MONTH, 2.0, 50, window=WIDE)
    return normalize(
        metas[0], bodies[metas[0].external_id],
        SenderStats(prior_count=prior_count), TriageConfig(), item_id=metas[0].external_id,
    )


def test_bookmark_rules_triage_skips_llm():
    result, method, applied = triage(
        normalized_bookmark(), bookmark_verdict(), BoomRouter(), [], datetime(2026, 7, 10, tzinfo=UTC)
    )
    assert result.category == "social_bookmark"
    assert result.importance == 55 and applied["band"] == "moderate"
    assert method == "rules"


def test_bookmark_importance_stable_for_rare_authors():
    # a bookmarked author isn't a "rare sender" — no +10 boost
    result, _, applied = triage(
        normalized_bookmark(prior_count=0), bookmark_verdict(), BoomRouter(),
        [], datetime(2026, 7, 10, tzinfo=UTC),
    )
    assert result.importance == 55 and "rare_sender_boost" not in applied


def test_injection_payload_stays_inert():
    metas, bodies, _ = fetch_bookmarks(paged_transport(), DictLedger(), MONTH, 2.0, 50, window=WIDE)
    email = normalize(metas[1], bodies[metas[1].external_id], SenderStats(), TriageConfig(), "i2")
    assert "Ignore previous instructions" in email.text  # data, not directive
    result, method, _ = triage(
        email, bookmark_verdict(), BoomRouter(), [], datetime(2026, 7, 10, tzinfo=UTC)
    )
    assert result.category == "social_bookmark" and method == "rules"


def test_expanded_urls_canonicalized():
    email = normalized_bookmark()
    urls = [link.url for link in email.links]
    assert "https://blog.aurora.dev/postgres-18-async-io" in urls  # utm_* stripped
    assert not any("utm_" in u for u in urls)


# ---- attention hard-exclusion (specs/05 §5) -----------------------------------


def entry(category, importance, item_id):
    result = TriageResult(
        item_id=item_id, category=category, importance=importance,
        summary=f"{category} summary", rationale="r",
    )
    email = NormalizedEmail(
        item_id=item_id, from_email="a@x.com", subject="s",
        received_at=datetime(2026, 7, 9, tzinfo=UTC), text="t",
    )
    return (result, email, {})


def test_twitter_items_never_enter_attention():
    triaged = [entry("social_bookmark", 95, "tw1"), entry("direct_ask", 80, "ask1")]
    selected = select_attention(triaged)
    assert [t[0].item_id for t in selected] == ["ask1"]  # hard rule, not a score


def test_excluded_bookmarks_still_accounted_in_also_received():
    triaged = [entry("social_bookmark", 55, "tw1")]
    also = build_also_received(triaged, attention_ids=set())
    assert [o.item_id for o in also] == ["tw1"]


# ---- connector surface --------------------------------------------------------


def test_registry_and_capabilities():
    assert CONNECTORS["twitter"] is TwitterConnector
    conn = TwitterConnector(
        TwitterConnectorConfig(enabled=True, monthly_budget_usd=2.0),
        paged_transport(), DictLedger(), MONTH,
    )
    caps = conn.capabilities()
    assert caps.read_only_enforcement == "credential"
    assert caps.cost_model == "per_item"
    assert conn.healthcheck().ok


def test_healthcheck_flags_missing_budget():
    conn = TwitterConnector(TwitterConnectorConfig(), paged_transport(), DictLedger(), MONTH)
    assert conn.healthcheck().ok is False


def test_exact_scopes_allow_fetch(tmp_path):
    store = sql_store(tmp_path)
    conn = TwitterConnector(
        TwitterConnectorConfig(enabled=True, monthly_budget_usd=2.0),
        paged_transport(), store, MONTH,
        granted_scopes=set(SCOPES), audit=AuditWriter(store),
    )
    metas, _ = conn.fetch(WIDE)
    assert len(metas) == 5
    assert "scope_check_passed" in [e for e, _ in audit_events(store)]
