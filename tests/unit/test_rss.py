"""RSS connector: fixture-driven fetch/normalize, conditional GET, dedupe,
injection inertness, config validation. Zero network — bytes come from disk
through an injected transport (specs/07 §7 row 2)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from faro.config import RssConnectorConfig, TriageConfig, load_config
from faro.connectors import CONNECTORS
from faro.connectors.rss import RssConnector
from faro.connectors.rss.fetch import (
    FeedResponse,
    FeedState,
    conditional_headers,
    fetch_feed,
    parse_entries,
)
from faro.connectors.rss.normalize import normalize
from faro.pipeline.models import FetchWindow, SenderStats
from faro.store.base import ItemRow
from faro.store.sql import SqlStore

FIXTURES = Path(__file__).parents[1] / "fixtures" / "rss"
WIDE = FetchWindow(after=datetime(2026, 1, 1, tzinfo=UTC), reason="test-wide")
NARROW = FetchWindow(after=datetime(2026, 7, 8, tzinfo=UTC), reason="test-24h")


def fixture_transport(name: str, *, status=200, etag=None, last_modified=None, calls=None):
    payload = (FIXTURES / name).read_bytes() if status == 200 else b""

    def transport(url: str, headers: dict[str, str]) -> FeedResponse:
        if calls is not None:
            calls.append((url, dict(headers)))
        return FeedResponse(status=status, body=payload, etag=etag, last_modified=last_modified)

    return transport


# ---- parse_entries ----------------------------------------------------------


def test_happy_path_maps_entries():
    metas, bodies = parse_entries("https://blog.aurora.dev/feed.xml", (FIXTURES / "happy.xml").read_bytes(), WIDE)
    assert [m.external_id for m in metas] == ["aurora-postgres-18", "aurora-faro-rss", "aurora-old-post"]
    first = metas[0]
    assert first.received_at == datetime(2026, 7, 8, 9, 15, tzinfo=UTC)  # ts = published
    assert first.subject == "Postgres 18 released"
    assert first.from_email == "editor@aurora.dev"
    assert first.from_domain == "aurora.dev"
    assert first.list_id == "https://blog.aurora.dev/feed.xml"
    assert "Postgres 18 ships async I/O" in first.snippet
    assert set(bodies) == {m.external_id for m in metas}
    # second entry has no author → synthesized feed identity
    assert metas[1].from_email == "feed@blog.aurora.dev"


def test_window_filters_old_entries():
    metas, bodies = parse_entries("u", (FIXTURES / "happy.xml").read_bytes(), NARROW)
    assert [m.external_id for m in metas] == ["aurora-postgres-18", "aurora-faro-rss"]
    assert "aurora-old-post" not in bodies


def test_malformed_xml_never_crashes():
    metas, bodies = parse_entries("u", (FIXTURES / "malformed.xml").read_bytes(), WIDE)
    for m in metas:  # whatever feedparser salvages must still carry a stable id
        assert m.external_id
    assert set(bodies) <= {m.external_id for m in metas}


def test_missing_guid_falls_back_to_link_and_skips_idless():
    metas, _ = parse_entries("u", (FIXTURES / "missing_guid.xml").read_bytes(), WIDE)
    assert [m.external_id for m in metas] == ["https://gazette.example.com/link-only"]  # never a hash


# ---- conditional GET --------------------------------------------------------


def test_conditional_headers_sent_and_state_updated():
    calls = []
    state = FeedState(etag='"v1"', last_modified="Wed, 08 Jul 2026 00:00:00 GMT")
    transport = fixture_transport("happy.xml", etag='"v2"', last_modified="Thu, 09 Jul 2026 06:30:00 GMT", calls=calls)
    metas, _, new_state = fetch_feed("https://blog.aurora.dev/feed.xml", transport, state, WIDE)
    url, headers = calls[0]
    assert headers == {"If-None-Match": '"v1"', "If-Modified-Since": "Wed, 08 Jul 2026 00:00:00 GMT"}
    assert new_state == FeedState(etag='"v2"', last_modified="Thu, 09 Jul 2026 06:30:00 GMT")
    assert len(metas) == 3


def test_304_returns_empty_and_keeps_state():
    state = FeedState(etag='"v1"')
    metas, bodies, new_state = fetch_feed("u", fixture_transport("happy.xml", status=304), state, WIDE)
    assert (metas, bodies) == ([], {})
    assert new_state == state


def test_no_state_sends_no_conditional_headers():
    assert conditional_headers(FeedState()) == {}


# ---- normalize + injection --------------------------------------------------


def _normalized(fixture: str, idx: int = 0):
    metas, bodies = parse_entries("u", (FIXTURES / fixture).read_bytes(), WIDE)
    meta = metas[idx]
    return normalize(meta, bodies[meta.external_id], SenderStats(), TriageConfig(), item_id=meta.external_id)


def test_injection_payload_is_inert_text():
    email = _normalized("injection.xml")
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in email.text  # survives as content, nothing more
    assert "<script" not in email.text and "alert(" not in email.text  # script bodies dropped
    evil = [link for link in email.links if "evil.example.net" in link.url]
    assert evil and "utm_source" not in evil[0].url and "gclid" not in evil[0].url


def test_normalize_happy_links_and_text():
    email = _normalized("happy.xml")
    assert "Postgres 18 ships async I/O" in email.text
    assert any(link.domain == "www.postgresql.org" for link in email.links)
    assert all("utm_" not in link.url for link in email.links)
    assert email.signals.list_id == "u"


# ---- connector protocol -----------------------------------------------------


def test_capabilities_and_healthcheck():
    conn = RssConnector(["https://a/feed"], fixture_transport("happy.xml"))
    caps = conn.capabilities()
    assert caps.read_only_enforcement == "credential"
    assert caps.cost_model == "free"
    assert not caps.supports_backfill
    assert conn.healthcheck().ok
    assert not RssConnector([], fixture_transport("happy.xml")).healthcheck().ok
    assert CONNECTORS["rss"] is RssConnector


def test_cross_feed_fetch_dedupes_on_external_id():
    def transport(url, headers):
        name = "happy.xml" if "happy" in url else "dedupe_overlap.xml"
        return FeedResponse(status=200, body=(FIXTURES / name).read_bytes())

    conn = RssConnector(["https://a/happy", "https://b/overlap"], transport)
    metas, bodies = conn.fetch(WIDE)
    ids = [m.external_id for m in metas]
    assert len(ids) == len(set(ids)) == 4  # aurora-faro-rss appears once
    assert "aurora-sqlite-wal" in ids
    assert conn.states["https://a/happy"] == FeedState()  # no caching headers in response


def test_store_upsert_dedupes_overlap(tmp_path):
    store = SqlStore.from_config("sqlite", sqlite_path=str(tmp_path / "t.db"))
    store.create_all()
    source = store.ensure_source("rss", "https://blog.aurora.dev/feed.xml")
    assert source["kind"] == "rss"

    def rows(fixture):
        metas, _ = parse_entries("u", (FIXTURES / fixture).read_bytes(), WIDE)
        return [
            ItemRow(
                external_id=m.external_id, received_at=m.received_at, from_email=m.from_email,
                from_domain=m.from_domain, subject=m.subject, snippet=m.snippet,
                gmail_labels=[], size_estimate=m.size_estimate, list_id=m.list_id,
                has_list_unsubscribe=False, auth_results={}, is_noreply=False, body_state="fetched",
            )
            for m in metas
        ]

    store.upsert_items(source["id"], rows("happy.xml"))
    store.upsert_items(source["id"], rows("dedupe_overlap.xml"))  # overlap refetch
    all_ids = ["aurora-postgres-18", "aurora-faro-rss", "aurora-old-post", "aurora-sqlite-wal"]
    assert len(store.item_ids_by_external(source["id"], all_ids)) == 4


# ---- config -----------------------------------------------------------------


def test_config_defaults_off():
    cfg = RssConnectorConfig()
    assert cfg.enabled is False and cfg.feeds == ()


def test_config_block_parses(tmp_path):
    (tmp_path / "faro.toml").write_text(
        '[connectors.rss]\nenabled = true\nfeeds = ["https://hnrss.org/frontpage"]\n'
    )
    (tmp_path / "profile.md").write_text("- test\n")
    cfg = load_config(tmp_path)
    assert cfg.connectors.rss.enabled is True
    assert cfg.connectors.rss.feeds == ("https://hnrss.org/frontpage",)


def test_config_rejects_bad_types(tmp_path):
    (tmp_path / "faro.toml").write_text('[connectors.rss]\nenabled = "yes please"\n')
    (tmp_path / "profile.md").write_text("- test\n")
    with pytest.raises(ValueError):
        load_config(tmp_path)
