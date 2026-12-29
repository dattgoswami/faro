"""Append-only audit writer. Event taxonomy: specs/04 §6.1.

Payload rule: NEVER email content — ids, enums, and counts only.
"""

from __future__ import annotations

from typing import Any

from faro.store.base import Store

RUN_STARTED = "run_started"
SCOPE_CHECK_PASSED = "scope_check_passed"
SCOPE_CHECK_FAILED = "scope_check_failed"
FETCH_COMPLETED = "fetch_completed"
ITEM_TRIAGED = "item_triaged"
FALLBACK_USED = "fallback_used"
CHAIN_ENTRY_SKIPPED = "chain_entry_skipped"
STORY_EXTRACTED = "story_extracted"
DIGEST_COMPOSED = "digest_composed"
BRIEFING_COMPOSED = "briefing_composed"
BRIEFING_SENT = "briefing_sent"
BRIEFING_RESENT = "briefing_resent"
SEND_FAILED = "send_failed"
CONSERVATION_VIOLATION = "conservation_violation"
BUDGET_EXCEEDED = "budget_exceeded"
PURGE_COMPLETED = "purge_completed"
PRIVACY_GATE_APPLIED = "privacy_gate_applied"
RUN_FINISHED = "run_finished"


class AuditWriter:
    def __init__(self, store: Store, run_id: str | None = None):
        self.store = store
        self.run_id = run_id

    def emit(self, event: str, item_id: str | None = None, **payload: Any) -> None:
        self.store.audit(self.run_id, event, item_id=item_id, payload=payload)
