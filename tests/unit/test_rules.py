"""Pre-rules and post-LLM modifiers (specs/02 §6–7)."""

from datetime import UTC, datetime

from faro.config import TriageConfig
from faro.pipeline.models import (
    AuthResults,
    Deadline,
    EmailSignals,
    NormalizedEmail,
    RuleVerdict,
    TriageResult,
)
from faro.pipeline.rules import apply_modifiers, apply_rules

NOW = datetime(2026, 7, 8, 14, 0, tzinfo=UTC)
CFG = TriageConfig(vip=("vip@corp.example",), mute_senders=("noise@spam.example",), newsletter_senders=("digest@custom.example",))


def _email(**signals_kw) -> NormalizedEmail:
    return NormalizedEmail(
        item_id="i1",
        from_email=signals_kw.pop("from_email", "a@example.com"),
        subject=signals_kw.pop("subject", "hello"),
        received_at=NOW,
        text="body",
        signals=EmailSignals(**signals_kw),
    )


def _result(**kw) -> TriageResult:
    base = dict(item_id="i1", category="other", importance=50, summary="s", rationale="r")
    base.update(kw)
    return TriageResult(**base)


def test_muted_suppresses():
    v = apply_rules(_email(sender_is_muted=True), CFG)
    assert v.suppress is True


def test_vip_floor():
    v = apply_rules(_email(sender_is_vip=True), CFG)
    assert v.importance_floor == 70 and "vip_sender" in v.hints


def test_configured_newsletter_sender():
    v = apply_rules(_email(from_email="digest@custom.example"), CFG)
    assert v.decided_category == "newsletter"


def test_list_headers_decide_newsletter():
    v = apply_rules(_email(has_list_unsubscribe=True, list_id="x.list.example", is_noreply=True,
                           gmail_categories=["CATEGORY_UPDATES"]), CFG)
    assert v.decided_category == "newsletter"


def test_bulk_promo_decided_without_llm():
    v = apply_rules(_email(gmail_categories=["CATEGORY_PROMOTIONS"], precedence_bulk=True,
                           is_noreply=True, has_list_unsubscribe=True), CFG)
    assert v.decided_category == "promotion"


def test_notification_sender_pattern():
    v = apply_rules(_email(from_email="notifications@github.example"), CFG)
    assert v.decided_category == "notification"


def test_personal_mail_falls_through_to_llm():
    assert apply_rules(_email(), CFG) == RuleVerdict()


def test_modifier_vip_boost():
    imp, applied = apply_modifiers(_result(importance=60), _email(sender_is_vip=True), RuleVerdict(), NOW)
    assert imp == 85 and applied["vip_boost"] == 15  # +15 and rare +10


def test_modifier_rare_sender_boost_only_for_personal():
    imp, _ = apply_modifiers(_result(importance=50), _email(sender_prior_count=0), RuleVerdict(), NOW)
    assert imp == 60
    imp2, _ = apply_modifiers(_result(importance=50, category="promotion"), _email(sender_prior_count=0), RuleVerdict(), NOW)
    assert imp2 == 50  # no boost for bulk categories
    imp3, _ = apply_modifiers(_result(importance=50), _email(sender_prior_count=10), RuleVerdict(), NOW)
    assert imp3 == 50  # familiar sender


def test_modifier_deadline_floor():
    soon = Deadline(at=datetime(2026, 7, 10, tzinfo=UTC), text="July 10")
    imp, applied = apply_modifiers(_result(importance=40, deadline=soon, category="deadline_renewal"),
                                   _email(is_noreply=True), RuleVerdict(), NOW)
    assert imp == 70 and applied["deadline_floor"] == 70
    far = Deadline(at=datetime(2026, 9, 1, tzinfo=UTC), text="Sept 1")
    imp2, _ = apply_modifiers(_result(importance=40, deadline=far, category="deadline_renewal"),
                              _email(is_noreply=True), RuleVerdict(), NOW)
    assert imp2 == 40


def test_modifier_dmarc_cap_and_spoof_flag():
    email = _email(auth=AuthResults(spf="fail", dkim="fail", dmarc="fail"), sender_prior_count=0)
    imp, applied = apply_modifiers(
        _result(importance=85, category="security_auth", summary="URGENT verify your account"),
        email, RuleVerdict(), NOW,
    )
    assert imp == 65 and applied["possible_spoof"] is True
    # DMARC pass keeps the score
    ok = _email(auth=AuthResults(dmarc="pass"), sender_prior_count=0, is_noreply=True)
    imp2, applied2 = apply_modifiers(_result(importance=85, category="security_auth"), ok, RuleVerdict(), NOW)
    assert imp2 == 85 and "possible_spoof" not in applied2


def test_modifier_muted_zeroes():
    imp, _ = apply_modifiers(_result(importance=90), _email(sender_is_muted=True), RuleVerdict(), NOW)
    assert imp == 0
