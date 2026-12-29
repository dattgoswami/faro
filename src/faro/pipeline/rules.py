"""Deterministic pre-rules (before any LLM) and post-LLM modifiers (specs/02 §6–7).

The modifiers OUTRANK the model: a spoofed "urgent" alert cannot buy an attention
slot, and a VIP can't be buried, no matter what the LLM says.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from faro.config import TriageConfig
from faro.pipeline.models import NormalizedEmail, RuleVerdict, TriageResult

_NOTIFICATION_SENDERS = re.compile(
    r"(notifications?@|builds?@|ci@|alerts?@)|(@(github\.com|gitlab\.com|circleci\.com|"
    r"travis-ci\.com|vercel\.com|netlify\.com|calendar-server\.bounces\.google\.com))",
    re.I,
)
_URGENT_TONE = re.compile(r"urgent|immediately|act now|verify (your )?account|suspend|locked|final notice", re.I)
_NEWSLETTERISH_CATEGORIES = {"CATEGORY_UPDATES", "CATEGORY_FORUMS", "CATEGORY_PROMOTIONS"}


def apply_rules(email: NormalizedEmail, cfg: TriageConfig) -> RuleVerdict:
    sig = email.signals
    verdict = RuleVerdict()

    if sig.sender_is_muted:
        verdict.suppress = True
        verdict.hints.append("muted")
        return verdict

    if sig.sender_is_vip:
        verdict.importance_floor = 70
        verdict.hints.append("vip_sender")

    sender = email.from_email
    if sender in {s.lower() for s in cfg.newsletter_senders}:
        verdict.decided_category = "newsletter"
        verdict.hints.append("configured_newsletter")
        return verdict

    if (
        "CATEGORY_PROMOTIONS" in sig.gmail_categories
        and sig.precedence_bulk
        and sig.is_noreply
        and not sig.list_id
    ):
        verdict.decided_category = "promotion"
        verdict.hints.append("bulk_promo")
        return verdict

    newsletterish_sender = (
        sig.is_noreply
        or sig.precedence_bulk
        or bool(_NEWSLETTERISH_CATEGORIES & set(sig.gmail_categories))
    )
    if (sig.list_id or sig.has_list_unsubscribe) and newsletterish_sender:
        verdict.decided_category = "newsletter"
        verdict.hints.append("list_headers")
        return verdict

    if _NOTIFICATION_SENDERS.search(sender):
        verdict.decided_category = "notification"
        verdict.hints.append("notification_sender")
        return verdict

    return verdict  # falls through to LLM triage


# social_bookmark: bookmarking IS the triage — importance 55, never LLM (specs/05 §5)
RULE_CATEGORY_IMPORTANCE = {"newsletter": 20, "promotion": 15, "notification": 20, "social_bookmark": 55}


def apply_modifiers(
    result: TriageResult,
    email: NormalizedEmail,
    verdict: RuleVerdict,
    now: datetime,
) -> tuple[int, dict]:
    """Deterministic post-LLM modifiers, in spec order (specs/02 §7). Returns
    (final_importance, applied-signals dict for the audit trail)."""
    sig = email.signals
    importance = result.importance
    applied: dict = {"base": result.importance}

    if sig.sender_is_vip:
        importance += 15
        applied["vip_boost"] = 15

    bulk_ish = sig.precedence_bulk or sig.has_list_unsubscribe or sig.is_noreply
    if (
        sig.sender_prior_count < 3
        and not bulk_ish
        # social_bookmark: a bookmarked author isn't a rare sender writing to you
        and result.category not in ("newsletter", "promotion", "notification", "social_bookmark")
    ):
        importance += 10
        applied["rare_sender_boost"] = 10

    if result.deadline and result.deadline.at is not None:
        if result.deadline.at <= now + timedelta(days=7):
            importance = max(importance, 70)
            applied["deadline_floor"] = 70

    if verdict.importance_floor is not None:
        importance = max(importance, verdict.importance_floor)
        applied["rule_floor"] = verdict.importance_floor

    urgent_tone = bool(_URGENT_TONE.search(result.summary) or _URGENT_TONE.search(email.subject))
    if sig.auth.dmarc == "fail" and (result.category == "security_auth" or urgent_tone):
        importance = min(importance, 65)
        applied["dmarc_cap"] = 65
        applied["possible_spoof"] = True

    if sig.sender_is_muted:
        importance = 0
        applied["muted"] = True

    return max(0, min(100, importance)), applied
