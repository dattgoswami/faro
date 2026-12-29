"""MockProvider — deterministic canned outputs keyed by fixture id (specs/09 §7).

- Triage/story outputs are PRE-modifier values, so the deterministic post-
  modifiers are exercised on top of them in unit tests.
- Failure injection per id ("behaviors") drives the repair/failover/fallback
  and budget-degrade paths without a network.
- AttentionPolish echoes its input deterministically — no canned data needed.
"""

from __future__ import annotations

import json
import re

from pydantic import BaseModel

from faro.llm.provider import ProviderMeta, RateLimited, SchemaFailure, Usage

_ITEM_RE = re.compile(r"^item:\s*(\S+)", re.M)


class MockProvider:
    name = "mock"

    def __init__(self, outputs: dict | None = None, meta: ProviderMeta | None = None):
        self.outputs = outputs or {}
        self.meta = meta or ProviderMeta(trains_on_data=False, locality="local", json_mode="native_schema")
        self.calls: list[str] = []

    def has_key(self) -> bool:
        return True

    def _item_id(self, messages) -> str | None:
        for m in reversed(messages):
            if m["role"] == "user":
                if match := _ITEM_RE.search(m["content"]):
                    return match.group(1)
        return None

    def _usage(self, messages, model: str) -> Usage:
        tokens_in = sum(len(m["content"]) for m in messages) // 4
        return Usage(provider="mock", model=model, input_tokens=tokens_in, output_tokens=64, latency_ms=1)

    def complete_structured(
        self,
        messages,
        schema: type[BaseModel],
        *,
        model: str,
        max_tokens: int = 1024,
        temperature: float = 0.1,
    ) -> tuple[BaseModel, Usage]:
        item_id = self._item_id(messages)
        self.calls.append(f"{schema.__name__}:{item_id}")

        behavior = self.outputs.get("behaviors", {}).get(item_id)
        if behavior == "rate_limit":
            raise RateLimited("mock 429")
        if behavior == "malformed_json":
            raise SchemaFailure(raw="{not json", error="mock malformed output")

        kind = schema.__name__
        if kind == "TriageResult":
            data = dict(self.outputs.get("triage", {}).get(item_id) or {})
            if not data:
                raise SchemaFailure(raw="{}", error=f"no mock triage output for {item_id}")
            data.setdefault("item_id", item_id)
            return schema.model_validate(data), self._usage(messages, model)

        if kind == "StoryList":
            stories = self.outputs.get("stories", {}).get(item_id, [])
            for st in stories:
                st.setdefault("source_item_id", item_id)
            return schema.model_validate({"stories": stories}), self._usage(messages, model)

        if kind == "SectionList":
            return schema.model_validate(self.outputs.get("digest_reduce", {"sections": []})), self._usage(
                messages, model
            )

        if kind == "AttentionPolish":
            # Deterministic echo: polish = draft headline + rationale, verbatim.
            payload = None
            for m in reversed(messages):
                if m["role"] == "user":
                    start, end = m["content"].find("["), m["content"].rfind("]")
                    if start != -1 and end > start:
                        payload = json.loads(m["content"][start : end + 1])
                    break
            items = [
                {
                    "item_id": entry["item_id"],
                    "headline": entry["headline_draft"][:160],
                    "why": entry["rationale"][:280],
                }
                for entry in (payload or [])
            ]
            return schema.model_validate({"items": items}), self._usage(messages, model)

        raise SchemaFailure(raw="", error=f"MockProvider has no handler for schema {kind}")
