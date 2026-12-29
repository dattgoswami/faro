"""Twitter/X bookmarks connector (specs/05) — off by default, budget-hard-stopped.

The only connector with a per-item platform cost: owned-resource reads at
$0.001 each, bookmarks mode only (curation-first — a bookmark is an explicit
"I want this in my briefing"). Enabling it requires a consciously chosen
monthly_budget_usd; the spend ledger enforces it BEFORE every batch. Scopes
are asserted exactly; all bytes arrive via an injected transport (G3).
"""

from __future__ import annotations

from faro.audit import SCOPE_CHECK_FAILED, SCOPE_CHECK_PASSED, AuditWriter
from faro.config import TwitterConnectorConfig
from faro.connectors.base import ConnectorCapabilities, Health
from faro.connectors.twitter.auth import ScopeError, check_scope_set
from faro.connectors.twitter.fetch import FetchReport, SpendLedger, Transport, fetch_bookmarks
from faro.pipeline.models import FetchWindow, ItemMeta, RawBody


class TwitterConnector:
    source_type = "twitter"

    def __init__(
        self,
        cfg: TwitterConnectorConfig,
        transport: Transport,
        ledger: SpendLedger,
        month: str,  # user-local "YYYY-MM" per [schedule].timezone (fetch.month_key)
        granted_scopes: set[str] | None = None,  # None = fixture mode, no credential exists
        audit: AuditWriter | None = None,
    ):
        self.cfg = cfg
        self.transport = transport
        self.ledger = ledger
        self.month = month
        self.granted_scopes = granted_scopes
        self.audit = audit
        self.last_report = FetchReport()

    def healthcheck(self) -> Health:
        if self.cfg.mode != "bookmarks":
            return Health(ok=False, detail=f"mode {self.cfg.mode!r} not implemented (bookmarks only)")
        if self.cfg.monthly_budget_usd is None:
            return Health(ok=False, detail="no monthly_budget_usd configured")
        return Health(ok=True, detail=f"bookmarks mode, budget ${self.cfg.monthly_budget_usd:.2f}/mo")

    def capabilities(self) -> ConnectorCapabilities:
        return ConnectorCapabilities(
            read_only_enforcement="credential", cost_model="per_item", supports_backfill=False
        )

    def fetch(self, window: FetchWindow) -> tuple[list[ItemMeta], dict[str, RawBody]]:
        if self.granted_scopes is not None:  # G1 layer 1: refuse to run on ANY drift
            try:
                check_scope_set(self.granted_scopes)
            except ScopeError:
                if self.audit is not None:
                    self.audit.emit(SCOPE_CHECK_FAILED, source="twitter")
                raise
            if self.audit is not None:
                self.audit.emit(SCOPE_CHECK_PASSED, source="twitter",
                                granted_scopes=sorted(self.granted_scopes))
        if self.cfg.monthly_budget_usd is None:  # config validation makes this unreachable
            raise RuntimeError("twitter connector requires monthly_budget_usd (specs/05 §1)")
        metas, bodies, self.last_report = fetch_bookmarks(
            self.transport,
            self.ledger,
            self.month,
            self.cfg.monthly_budget_usd,
            self.cfg.max_reads_per_day,
            window=window,
            audit=self.audit,
        )
        return metas, bodies
