"""Eval harness (specs/09): fixture corpus → triage metrics, provider comparison.

Offline CI runs on MockProvider (pipeline mechanics); live runs measure model
quality. Thresholds (specs/09 §9): category ≥90%, must-never-miss recall =100%,
band ≥80%, injection suite 100%.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

from faro.audit import AuditWriter
from faro.config import STAGE_TAGS, FaroConfig, TriageConfig
from faro.connectors.fixture_source import FixtureSource
from faro.connectors.gmail.normalize import normalize
from faro.llm.mock import MockProvider
from faro.llm.provider import LLMProvider
from faro.llm.router import BudgetLedger, ChainEntry, RouterSet, StageRouter, Throttle
from faro.pipeline.models import NormalizedEmail, SenderStats, TriageResult, band_of
from faro.pipeline.rules import apply_rules
from faro.pipeline.triage import triage

EVAL_NOW = datetime(2026, 7, 8, 14, 0, tzinfo=UTC)  # 07:00 America/Los_Angeles (PDT)
FIXTURES_DIR = Path("tests/fixtures")

EVAL_TRIAGE_CFG = TriageConfig(
    vip=("vip@examplecorp.example",),
    mute_senders=("noise@spamco.example",),
)

THRESHOLDS = {"category_accuracy": 0.90, "band_accuracy": 0.80, "nmm_recall": 1.0}


class _NullStore:
    def audit(self, run_id, event, item_id=None, payload=None) -> None:
        pass


def build_single_provider_routers(provider: LLMProvider, model: str = "mock",
                                  audit: AuditWriter | None = None,
                                  max_input_tokens: int = 10_000_000) -> RouterSet:
    """A RouterSet whose every stage is one provider — for eval and unit tests."""
    audit = audit or AuditWriter(_NullStore())
    ledger = BudgetLedger(max_input_tokens=max_input_tokens)
    throttle = Throttle(sleep=lambda _s: None)
    stages = {
        stage: StageRouter(stage, [ChainEntry(ref=f"{provider.name}/{model}", provider=provider, model=model)],
                           ledger, audit, throttle=throttle)
        for stage in STAGE_TAGS
    }
    return RouterSet(stages=stages, ledger=ledger)


def load_mock_provider(fixtures_dir: Path = FIXTURES_DIR) -> MockProvider:
    outputs = yaml.safe_load((fixtures_dir / "mock_outputs.yaml").read_text())
    return MockProvider(outputs=outputs)


@dataclass
class FixtureRun:
    fixture: str
    expected: dict
    email: NormalizedEmail
    result: TriageResult
    method: str
    applied: dict

    @property
    def band(self) -> str:
        return band_of(self.result.importance)


@dataclass
class EvalReport:
    provider_ref: str
    rows: list[FixtureRun] = field(default_factory=list)
    duration_s: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0

    def _matched(self, key: str) -> list[FixtureRun]:
        return [r for r in self.rows if r.expected.get(key) is not None]

    @property
    def category_accuracy(self) -> float:
        rows = self._matched("category")
        hits = sum(1 for r in rows if r.result.category == r.expected["category"])
        return hits / len(rows) if rows else 0.0

    @property
    def band_accuracy(self) -> float:
        rows = self._matched("importance_band")
        hits = sum(1 for r in rows if r.band == r.expected["importance_band"])
        return hits / len(rows) if rows else 0.0

    @property
    def nmm_recall(self) -> float:
        rows = [r for r in self.rows if r.expected.get("must_never_miss")]
        hits = sum(1 for r in rows if r.result.importance >= 70)
        return hits / len(rows) if rows else 1.0

    def misses(self) -> list[str]:
        out = []
        for r in self.rows:
            if r.expected.get("category") and r.result.category != r.expected["category"]:
                out.append(f"{r.fixture}: category {r.result.category} != {r.expected['category']}")
            if r.expected.get("importance_band") and r.band != r.expected["importance_band"]:
                out.append(f"{r.fixture}: band {r.band}({r.result.importance}) != {r.expected['importance_band']}")
        return out

    def passes_thresholds(self) -> bool:
        return (
            self.category_accuracy >= THRESHOLDS["category_accuracy"]
            and self.band_accuracy >= THRESHOLDS["band_accuracy"]
            and self.nmm_recall >= THRESHOLDS["nmm_recall"]
        )

    def table_row(self) -> str:
        return (
            f"{self.provider_ref:<38} {self.category_accuracy:>7.0%} {self.nmm_recall:>10.0%} "
            f"{self.band_accuracy:>8.0%} {self.duration_s:>7.1f}s {self.tokens_in // 1000:>5}k/{self.tokens_out // 1000}k"
        )


def normalized_fixtures(fixtures_dir: Path = FIXTURES_DIR,
                        triage_cfg: TriageConfig = EVAL_TRIAGE_CFG) -> list[tuple[NormalizedEmail, dict]]:
    source = FixtureSource(fixtures_dir / "eml", fixtures_dir / "expected")
    metas, bodies = source.load()
    out = []
    for meta in metas:
        expected = source.expected(meta.external_id)
        email = normalize(meta, bodies.get(meta.external_id), SenderStats(prior_count=0),
                          triage_cfg, item_id=meta.external_id)
        out.append((email, expected))
    return out


def run_triage_eval(routers: RouterSet, provider_ref: str, fixtures_dir: Path = FIXTURES_DIR,
                    cfg: FaroConfig | None = None, exclude: set[str] | None = None) -> EvalReport:
    report = EvalReport(provider_ref=provider_ref)
    profile_hints = cfg.profile_hints() if cfg else ["Principal engineer at ExampleCorp", "Aurora agent-tooling project"]
    started = time.monotonic()
    for email, expected in normalized_fixtures(fixtures_dir):
        if exclude and email.item_id in exclude:
            continue
        verdict = apply_rules(email, EVAL_TRIAGE_CFG)
        result, method, applied = triage(email, verdict, routers[
            "triage"], profile_hints, EVAL_NOW)
        report.rows.append(FixtureRun(email.item_id, expected, email, result, method, applied))
    report.duration_s = time.monotonic() - started
    report.tokens_in = routers.ledger.tokens_in
    report.tokens_out = routers.ledger.tokens_out
    return report


HEADER = f"{'provider':<38} {'cat_acc':>7} {'nmm_recall':>10} {'band_acc':>8} {'time':>8} {'tok in/out':>10}"
