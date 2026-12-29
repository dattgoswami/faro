"""Connector SDK protocol (specs/07 §2). Gmail is the first implementation; the
fixture source implements the same shape for tests and offline runs."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import BaseModel

from faro.pipeline.models import FetchWindow, ItemMeta, RawBody


class ConnectorCapabilities(BaseModel):
    read_only_enforcement: Literal["credential", "code"]
    cost_model: Literal["free", "per_item", "subscription"] = "free"
    supports_backfill: bool = False


class Health(BaseModel):
    ok: bool
    detail: str = ""


class Connector(Protocol):
    source_type: str

    def healthcheck(self) -> Health: ...

    def capabilities(self) -> ConnectorCapabilities: ...

    def fetch(self, window: FetchWindow) -> tuple[list[ItemMeta], dict[str, RawBody]]: ...
