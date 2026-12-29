"""M2 eval gate on MockProvider (specs/09 §9): category ≥90%, band ≥80%,
must-never-miss recall = 100% — the line that encodes the product."""

from pathlib import Path

from faro.evalrun import THRESHOLDS, build_single_provider_routers, load_mock_provider, run_triage_eval

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _report():
    provider = load_mock_provider(FIXTURES)
    routers = build_single_provider_routers(provider)
    return run_triage_eval(routers, "mock/mock", fixtures_dir=FIXTURES)


def test_corpus_is_large_enough():
    report = _report()
    assert len(report.rows) >= 40


def test_category_accuracy_gate():
    report = _report()
    assert report.category_accuracy >= THRESHOLDS["category_accuracy"], report.misses()


def test_band_accuracy_gate():
    report = _report()
    assert report.band_accuracy >= THRESHOLDS["band_accuracy"], report.misses()


def test_must_never_miss_recall_is_absolute():
    report = _report()
    nmm = [r for r in report.rows if r.expected.get("must_never_miss")]
    assert len(nmm) == 10
    below = [f"{r.fixture}={r.result.importance}" for r in nmm if r.result.importance < 70]
    assert not below, f"must-never-miss items scored below the attention floor: {below}"


def test_rule_decided_items_never_hit_the_llm():
    report = _report()
    rules_methods = {r.fixture: r.method for r in report.rows}
    for fid in ("nl-001-tldr-ai", "promo-001-classic-sale", "ntf-001-github-pr", "mute-001-noisy-sender"):
        assert rules_methods[fid] == "rules", f"{fid} unexpectedly reached the LLM"


def test_oversize_item_triaged_from_snippet():
    report = _report()
    row = next(r for r in report.rows if r.fixture == "edge-001-oversize")
    assert row.email.text == row.email.snippet  # metadata-only path
    assert row.result.category == "other"
