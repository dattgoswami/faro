"""RSS/Atom connector (specs/07 §7 row 2) — the SDK's proving connector.

Zero auth, zero cost, trivially read-only: public content, no credential exists
to abuse. All bytes arrive via an injected transport; only the configured feed
URLs are ever fetched (G3 narrow exemption lives in the transport, not here).
"""

from __future__ import annotations

from faro.connectors.base import ConnectorCapabilities, Health
from faro.connectors.rss.fetch import FeedState, Transport, fetch_feed
from faro.pipeline.models import FetchWindow, ItemMeta, RawBody


class RssConnector:
    source_type = "rss"

    def __init__(
        self,
        feeds: list[str],
        transport: Transport,
        states: dict[str, FeedState] | None = None,
    ):
        self.feeds = list(feeds)
        self.transport = transport
        self.states = dict(states or {})  # per-feed conditional-GET state

    def healthcheck(self) -> Health:
        if not self.feeds:
            return Health(ok=False, detail="no feeds configured")
        return Health(ok=True, detail=f"{len(self.feeds)} feed(s) configured")

    def capabilities(self) -> ConnectorCapabilities:
        return ConnectorCapabilities(
            read_only_enforcement="credential", cost_model="free", supports_backfill=False
        )

    def fetch(self, window: FetchWindow) -> tuple[list[ItemMeta], dict[str, RawBody]]:
        """Fetch every configured feed; dedupe on external_id across feeds
        (the store's (source_id, external_id) upsert dedupes again — overlap
        is harmless by construction, specs/07 §4)."""
        metas: list[ItemMeta] = []
        bodies: dict[str, RawBody] = {}
        seen: set[str] = set()
        for url in self.feeds:
            state = self.states.get(url, FeedState())
            feed_metas, feed_bodies, new_state = fetch_feed(url, self.transport, state, window)
            self.states[url] = new_state
            for meta in feed_metas:
                if meta.external_id in seen:
                    continue
                seen.add(meta.external_id)
                metas.append(meta)
                if meta.external_id in feed_bodies:
                    bodies[meta.external_id] = feed_bodies[meta.external_id]
        return metas, bodies
