"""Run lifecycle: exactly-one-send, resume after failure, force-resend, audit
completeness, failure notice, dead-man ping (specs/02 §13)."""

import yaml

import faro.pipeline.run as run_mod
from faro.evalrun import build_single_provider_routers
from faro.llm.mock import MockProvider
from tests.conftest import FIXTURES_DIR, FakeSender, run_fixture_briefing


def _events(store):
    with store.engine.begin() as cx:
        rows = cx.exec_driver_sql("SELECT event, item_id FROM audit_log ORDER BY seq").all()
    return rows


def test_run_twice_sends_exactly_once(test_cfg, store):
    sender = FakeSender()
    first = run_fixture_briefing(test_cfg, store, sender=sender)
    assert first.status == "succeeded" and first.sent is True
    second = run_fixture_briefing(test_cfg, store, sender=sender)
    assert second.status == "skipped"  # dual-cron / DST double-fire guard
    assert len(sender.sent) == 1


def test_send_failure_then_resume_completes(test_cfg, store):
    broken = FakeSender(fail_times=10)  # both attempts fail
    outcome = run_fixture_briefing(test_cfg, store, sender=broken)
    assert outcome.status == "failed"
    events = [e for e, _ in _events(store)]
    assert "send_failed" in events

    working = FakeSender()
    resumed = run_fixture_briefing(test_cfg, store, sender=working)
    assert resumed.status == "succeeded" and resumed.sent is True
    assert len(working.sent) == 1
    # resume reused stored triage instead of re-triaging every item
    with store.engine.begin() as cx:
        methods = {r[0] for r in cx.exec_driver_sql(
            "SELECT DISTINCT method FROM triage_results"
        ).all()}
    assert "reused" in methods


def test_force_resend_is_audited(test_cfg, store):
    sender = FakeSender()
    run_fixture_briefing(test_cfg, store, sender=sender)
    again = run_fixture_briefing(test_cfg, store, sender=sender, trigger="replay", force_resend=True)
    assert again.sent is True and len(sender.sent) == 2
    events = [e for e, _ in _events(store)]
    assert "briefing_resent" in events


def test_replay_no_send_records_nothing_sent(test_cfg, store):
    outcome = run_fixture_briefing(test_cfg, store, no_send=True, trigger="replay")
    assert outcome.sent is False and outcome.rendered is not None


def test_audit_completeness(test_cfg, store):
    sender = FakeSender()
    run_fixture_briefing(test_cfg, store, sender=sender)
    events = _events(store)
    names = [e for e, _ in events]
    assert names[0] == "run_started" and "run_finished" in names
    assert "purge_completed" in names and "briefing_composed" in names and "briefing_sent" in names
    triaged_items = {i for e, i in events if e == "item_triaged"}
    with store.engine.begin() as cx:
        item_count = cx.exec_driver_sql("SELECT count(*) FROM items").scalar()
    assert len(triaged_items) == item_count == 42


def test_audit_payloads_never_contain_email_content(test_cfg, store):
    run_fixture_briefing(test_cfg, store, no_send=True)
    with store.engine.begin() as cx:
        payloads = [r[0] for r in cx.exec_driver_sql("SELECT payload FROM audit_log").all()]
    joined = "\n".join(payloads)
    # sentinel strings from fixture bodies/subjects must never appear in audit payloads
    for sentinel in ("Aurora eval harness", "EUR 43.20", "Sommerfest", "SECRETDATA", "sign-off"):
        assert sentinel not in joined


def test_digest_map_failure_yields_partial_with_notice_intact(test_cfg, store):
    outputs = yaml.safe_load((FIXTURES_DIR / "mock_outputs.yaml").read_text())
    outputs["behaviors"] = {"nl-004-bytes": "malformed_json"}  # map call always fails schema
    routers = build_single_provider_routers(MockProvider(outputs=outputs))
    sender = FakeSender()
    outcome = run_fixture_briefing(test_cfg, store, routers=routers, sender=sender)
    assert outcome.status == "partial"
    assert [e.item_id for e in outcome.briefing.errors] == ["nl-004-bytes"]
    assert outcome.sent is True  # a degraded briefing still ships (never silent)
    assert "Processing notes" in outcome.rendered.text_plain


def test_exception_sends_failure_notice(test_cfg, store, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("simulated stage crash")

    monkeypatch.setattr(run_mod, "fetch_metadata", boom)
    sender = FakeSender()
    outcome = run_fixture_briefing(test_cfg, store, sender=sender, fixtures_dir=None)
    assert outcome.status == "failed"
    assert len(sender.sent) == 1 and "FAILED" in sender.sent[0][0]


def test_healthchecks_ping_fires_only_on_delivery(test_cfg, store, monkeypatch):
    pings = []
    monkeypatch.setattr(run_mod, "ping_healthchecks", lambda url: pings.append(url))
    cfg = test_cfg.model_copy(update={"ops": test_cfg.ops.model_copy(update={"healthchecks_ping": "https://hc.example/ping"})})
    run_fixture_briefing(cfg, store, no_send=True)
    assert pings == []  # no send → no ping
    sender = FakeSender()
    run_fixture_briefing(cfg, store, sender=sender, trigger="replay", force_resend=True)
    assert pings == ["https://hc.example/ping"]
