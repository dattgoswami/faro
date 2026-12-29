"""Connector registry (specs/07 §2): source_type → connector class. Entry-point
discovery ("faro.connectors" group) comes later; built-ins register here and a
row in `sources` is store.ensure_source(source_type, identity)."""

from __future__ import annotations

from faro.connectors.rss import RssConnector
from faro.connectors.twitter import TwitterConnector

CONNECTORS: dict[str, type] = {
    RssConnector.source_type: RssConnector,
    TwitterConnector.source_type: TwitterConnector,
}
