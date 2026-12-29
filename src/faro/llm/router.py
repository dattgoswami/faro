"""Stage router: per-stage chains, privacy gate, throttle, failover ladder,
budget ledger (specs/03 §4–6, §9).

Ladder per call: native structured attempt → validate → one repair retry →
failover to next chain entry → ChainExhausted (caller applies the deterministic
fallback — an email never disappears because a model failed).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from pydantic import BaseModel

from faro.audit import BUDGET_EXCEEDED, CHAIN_ENTRY_SKIPPED, FALLBACK_USED, AuditWriter
from faro.config import STAGE_TAGS, FaroConfig
from faro.llm import presets as preset_mod
from faro.llm.provider import (
    LLMProvider,
    Message,
    ProviderTimeout,
    RateLimited,
    SchemaFailure,
    ServerError,
    Usage,
)


class ChainExhausted(RuntimeError):
    pass


class BudgetExceededError(RuntimeError):
    pass


@dataclass
class BudgetLedger:
    max_input_tokens: int
    tokens_in: int = 0
    tokens_out: int = 0
    llm_calls: int = 0
    providers_used: set[str] = field(default_factory=set)
    per_stage: dict[str, dict[str, int]] = field(default_factory=dict)
    degraded: bool = False
    _budget_audited: bool = False

    def add(self, stage: str, usage: Usage) -> None:
        self.tokens_in += usage.input_tokens
        self.tokens_out += usage.output_tokens
        self.llm_calls += 1
        self.providers_used.add(f"{usage.provider}/{usage.model}")
        bucket = self.per_stage.setdefault(stage, {"calls": 0, "tokens_in": 0, "tokens_out": 0})
        bucket["calls"] += 1
        bucket["tokens_in"] += usage.input_tokens
        bucket["tokens_out"] += usage.output_tokens

    def exceeded(self) -> bool:
        return self.tokens_in >= self.max_input_tokens


@dataclass
class ChainEntry:
    ref: str  # "preset/model"
    provider: LLMProvider
    model: str


class Throttle:
    def __init__(self, sleep=time.sleep, clock=time.monotonic):
        self._last: dict[str, float] = {}
        self._sleep = sleep
        self._clock = clock

    def wait(self, provider_name: str, rpm: int | None) -> None:
        if not rpm:
            return
        interval = 60.0 / rpm
        last = self._last.get(provider_name)
        now = self._clock()
        if last is not None and now - last < interval:
            self._sleep(interval - (now - last))
        self._last[provider_name] = self._clock()


REPAIR_INSTRUCTION = (
    "Your previous response failed schema validation with this error:\n{error}\n"
    "Respond again with ONLY corrected JSON matching the schema. No prose, no code fences."
)


class StageRouter:
    def __init__(
        self,
        stage: str,
        entries: list[ChainEntry],
        ledger: BudgetLedger,
        audit: AuditWriter,
        throttle: Throttle | None = None,
    ):
        self.stage = stage
        self.entries = entries
        self.ledger = ledger
        self.audit = audit
        self.throttle = throttle or Throttle()

    def call(
        self,
        messages: list[Message],
        schema: type[BaseModel],
        *,
        max_tokens: int = 1024,
        temperature: float = 0.1,
        item_id: str | None = None,
    ) -> tuple[BaseModel, str]:
        if self.ledger.exceeded():
            self.ledger.degraded = True
            if not self.ledger._budget_audited:
                self.audit.emit(BUDGET_EXCEEDED, stage=self.stage, tokens_used=self.ledger.tokens_in,
                                cap=self.ledger.max_input_tokens)
                self.ledger._budget_audited = True
            raise BudgetExceededError(self.stage)
        if not self.entries:
            raise ChainExhausted(f"{self.stage}: no usable chain entries")

        reasons: list[str] = []
        for idx, entry in enumerate(self.entries):
            try:
                return self._attempt(entry, messages, schema, max_tokens, temperature), entry.ref
            except (RateLimited, ServerError, ProviderTimeout, SchemaFailure) as e:
                reason = {
                    RateLimited: "429",
                    ServerError: "5xx",
                    ProviderTimeout: "timeout",
                    SchemaFailure: "schema",
                }[type(e)]
                reasons.append(f"{entry.ref}:{reason}")
                nxt = self.entries[idx + 1].ref if idx + 1 < len(self.entries) else "fallback"
                self.audit.emit(
                    FALLBACK_USED, item_id=item_id, stage=self.stage, from_=entry.ref, to=nxt, reason=reason
                )
        raise ChainExhausted(f"{self.stage}: {reasons}")

    def _attempt(
        self,
        entry: ChainEntry,
        messages: list[Message],
        schema: type[BaseModel],
        max_tokens: int,
        temperature: float,
    ) -> BaseModel:
        rpm = entry.provider.meta.rpm_throttle
        backoffs = [2.0, 8.0]
        attempt = 0
        while True:
            self.throttle.wait(entry.provider.name, rpm)
            try:
                parsed, usage = entry.provider.complete_structured(
                    messages, schema, model=entry.model, max_tokens=max_tokens, temperature=temperature
                )
                self.ledger.add(self.stage, usage)
                return parsed
            except RateLimited:
                if attempt < len(backoffs):
                    time.sleep(backoffs[attempt])
                    attempt += 1
                    continue
                raise
            except ServerError:
                if attempt < 1:
                    attempt += 1
                    continue
                raise
            except SchemaFailure as e:
                # one repair retry with the validator error echoed (specs/03 §4)
                repair = messages + [
                    {"role": "assistant", "content": e.raw[:2000]},
                    {"role": "user", "content": REPAIR_INSTRUCTION.format(error=e.error)},
                ]
                parsed, usage = entry.provider.complete_structured(
                    repair, schema, model=entry.model, max_tokens=max_tokens, temperature=temperature
                )
                self.ledger.add(self.stage, usage)
                return parsed


@dataclass
class RouterSet:
    stages: dict[str, StageRouter]
    ledger: BudgetLedger

    def __getitem__(self, stage: str) -> StageRouter:
        return self.stages[stage]


def build_routers(cfg: FaroConfig, audit: AuditWriter, throttle: Throttle | None = None) -> RouterSet:
    """Resolve every stage chain: privacy gate + key/reachability skips happen
    here, at chain-build time, each with an audited chain_entry_skipped event."""
    ledger = BudgetLedger(max_input_tokens=cfg.llm.budget.max_input_tokens_per_run)
    providers: dict[str, LLMProvider] = {}
    probe_cache: dict[str, bool] = {}
    routers: dict[str, StageRouter] = {}
    shared_throttle = throttle or Throttle()

    for stage, chain_cfg in cfg.llm.stages.items():
        tag = STAGE_TAGS.get(stage, "personal")  # unknown stages get the stricter tag
        entries: list[ChainEntry] = []
        for ref in chain_cfg.chain:
            preset_name, _, model = ref.partition("/")
            overrides = cfg.llm.presets.get(preset_name)
            try:
                provider = providers.setdefault(preset_name, preset_mod.build_provider(preset_name, overrides))
            except KeyError:
                audit.emit(CHAIN_ENTRY_SKIPPED, stage=stage, provider=ref, reason="unknown_preset")
                continue

            trains = provider.meta.trains_on_data
            if tag == "personal" and trains is not False and not cfg.privacy.allow_training_tier_for_personal:
                audit.emit(CHAIN_ENTRY_SKIPPED, stage=stage, provider=ref, reason="privacy_tier")
                continue
            if hasattr(provider, "has_key") and not provider.has_key():
                audit.emit(CHAIN_ENTRY_SKIPPED, stage=stage, provider=ref, reason="missing_key")
                continue
            if preset_mod.needs_probe(preset_name, overrides):
                if preset_name not in probe_cache:
                    probe_cache[preset_name] = getattr(provider, "reachable", lambda: True)()
                if not probe_cache[preset_name]:
                    audit.emit(CHAIN_ENTRY_SKIPPED, stage=stage, provider=ref, reason="unreachable")
                    continue
            entries.append(ChainEntry(ref=ref, provider=provider, model=model))
        routers[stage] = StageRouter(stage, entries, ledger, audit, throttle=shared_throttle)

    return RouterSet(stages=routers, ledger=ledger)
