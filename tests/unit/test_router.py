"""Router: privacy gate, failover ladder, repair retry, budget degrade (specs/03 §4–6, §9)."""

import pytest
from pydantic import BaseModel

from faro.audit import AuditWriter
from faro.config import FaroConfig, LLMConfig, PrivacyConfig, StageChain
from faro.llm.mock import MockProvider
from faro.llm.provider import ProviderMeta, RateLimited, SchemaFailure, Usage
from faro.llm.router import (
    BudgetExceededError,
    BudgetLedger,
    ChainEntry,
    ChainExhausted,
    RouterSet,
    StageRouter,
    Throttle,
    build_routers,
)


class Out(BaseModel):
    value: str


class _RecordingStore:
    def __init__(self):
        self.events = []

    def audit(self, run_id, event, item_id=None, payload=None):
        self.events.append((event, payload or {}))


class _ScriptedProvider:
    """Raises the scripted exceptions in order, then succeeds."""

    def __init__(self, name="scripted", script=(), trains=False):
        self.name = name
        self.meta = ProviderMeta(trains_on_data=trains, locality="local", json_mode="native_schema")
        self.script = list(script)
        self.calls = 0

    def has_key(self):
        return True

    def complete_structured(self, messages, schema, *, model, max_tokens=1024, temperature=0.1):
        self.calls += 1
        if self.script:
            exc = self.script.pop(0)
            if exc is not None:
                raise exc
        return schema.model_validate({"value": f"ok-{self.name}"}), Usage(
            provider=self.name, model=model, input_tokens=100, output_tokens=10
        )


def _router(entries, store=None, cap=1_000_000):
    store = store or _RecordingStore()
    ledger = BudgetLedger(max_input_tokens=cap)
    return (
        StageRouter("triage", entries, ledger, AuditWriter(store), throttle=Throttle(sleep=lambda s: None)),
        store,
        ledger,
    )


def _entry(provider, model="m"):
    return ChainEntry(ref=f"{provider.name}/{model}", provider=provider, model=model)


def test_success_first_entry():
    router, _, ledger = _router([_entry(_ScriptedProvider())])
    out, ref = router.call([{"role": "user", "content": "x"}], Out)
    assert out.value == "ok-scripted" and ref == "scripted/m"
    assert ledger.llm_calls == 1 and ledger.tokens_in == 100


def test_schema_failure_repair_retry_then_success():
    p = _ScriptedProvider(script=[SchemaFailure(raw="{bad", error="boom")])
    router, _, ledger = _router([_entry(p)])
    out, _ = router.call([{"role": "user", "content": "x"}], Out)
    assert out.value == "ok-scripted"
    assert p.calls == 2  # original + repair retry
    assert ledger.llm_calls == 1  # only the successful call is ledgered


def test_failover_to_next_provider_audited():
    bad = _ScriptedProvider(name="bad", script=[SchemaFailure("x", "e"), SchemaFailure("x", "e")])
    good = _ScriptedProvider(name="good")
    router, store, _ = _router([_entry(bad), _entry(good)])
    out, ref = router.call([{"role": "user", "content": "x"}], Out)
    assert out.value == "ok-good" and ref == "good/m"
    events = [e for e, _ in store.events]
    assert "fallback_used" in events


def test_rate_limit_retries_in_provider_then_fails_over(monkeypatch):
    import faro.llm.router as router_mod

    monkeypatch.setattr(router_mod.time, "sleep", lambda s: None)
    always_429 = _ScriptedProvider(name="limited", script=[RateLimited("x")] * 10)
    good = _ScriptedProvider(name="good")
    router, _, _ = _router([_entry(always_429), _entry(good)])
    out, ref = router.call([{"role": "user", "content": "x"}], Out)
    assert ref == "good/m" and always_429.calls == 3  # 1 + 2 backoff retries


def test_chain_exhausted():
    bad = _ScriptedProvider(name="bad", script=[SchemaFailure("x", "e")] * 4)
    router, _, _ = _router([_entry(bad)])
    with pytest.raises(ChainExhausted):
        router.call([{"role": "user", "content": "x"}], Out)


def test_budget_exceeded_degrades_and_audits_once():
    router, store, ledger = _router([_entry(_ScriptedProvider())], cap=150)
    router.call([{"role": "user", "content": "x"}], Out)  # 100 tokens
    router.call([{"role": "user", "content": "x"}], Out)  # 200 > 150 → next call blocked
    with pytest.raises(BudgetExceededError):
        router.call([{"role": "user", "content": "x"}], Out)
    with pytest.raises(BudgetExceededError):
        router.call([{"role": "user", "content": "x"}], Out)
    assert ledger.degraded is True
    assert [e for e, _ in store.events].count("budget_exceeded") == 1


def _cfg(chain, allow_training=False, presets=None):
    return FaroConfig(
        llm=LLMConfig(stages={"triage": StageChain(chain=tuple(chain)),
                              "digest_map": StageChain(chain=tuple(chain))},
                      presets=presets or {}),
        privacy=PrivacyConfig(allow_training_tier_for_personal=allow_training),
    )


def test_privacy_gate_excludes_training_tier_from_personal_stage(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GROQ_API_KEY", "k")
    store = _RecordingStore()
    routers = build_routers(_cfg(["gemini/gemini-flash", "groq/llama-3.3-70b-versatile"]), AuditWriter(store))
    triage_refs = [e.ref for e in routers["triage"].entries]
    digest_refs = [e.ref for e in routers["digest_map"].entries]
    assert triage_refs == ["groq/llama-3.3-70b-versatile"]  # gemini gated off personal
    assert digest_refs == ["gemini/gemini-flash", "groq/llama-3.3-70b-versatile"]  # public keeps it
    skipped = [(e, p) for e, p in store.events if e == "chain_entry_skipped"]
    assert any(p.get("reason") == "privacy_tier" and p.get("stage") == "triage" for _, p in skipped)


def test_privacy_gate_override(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    store = _RecordingStore()
    routers = build_routers(_cfg(["gemini/gemini-flash"], allow_training=True), AuditWriter(store))
    assert [e.ref for e in routers["triage"].entries] == ["gemini/gemini-flash"]


def test_missing_key_skipped(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    store = _RecordingStore()
    routers = build_routers(_cfg(["groq/llama-3.3-70b-versatile"]), AuditWriter(store))
    assert routers["triage"].entries == []
    assert any(p.get("reason") == "missing_key" for e, p in store.events if e == "chain_entry_skipped")


def test_unknown_preset_skipped():
    store = _RecordingStore()
    routers = build_routers(_cfg(["nonexistent/model-x"]), AuditWriter(store))
    assert routers["triage"].entries == []
    assert any(p.get("reason") == "unknown_preset" for e, p in store.events if e == "chain_entry_skipped")


def test_mock_provider_chain_via_config():
    store = _RecordingStore()
    routers = build_routers(_cfg(["mock/mock"]), AuditWriter(store))
    assert isinstance(routers, RouterSet)
    assert isinstance(routers["triage"].entries[0].provider, MockProvider)
