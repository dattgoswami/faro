"""Digest: fingerprints, cross-day dedupe, Update rule, callouts, sections (specs/02 §8, 09 §6)."""

from datetime import timedelta

from faro.pipeline.digest import (
    dedupe_stories,
    normalized_title,
    title_fingerprint,
    url_fingerprint,
)
from faro.pipeline.models import Story
from tests.conftest import RUN_DATE, run_fixture_briefing


def _story(title: str, url: str | None = "https://example.com/a", item="nl-x") -> Story:
    return Story(source_item_id=item, title=title, url=url, summary="s")


def test_normalized_title_stable_across_phrasings():
    a = normalized_title("OpenAI launches GPT-5.6 in three tiers!")
    b = normalized_title("openai launches gpt 5 6 in three tiers")
    assert a == b


def test_url_repeat_within_72h_dropped():
    seen = [{"fingerprint": url_fingerprint("https://openai.example/gpt-5-6"), "fp_kind": "url",
             "canonical": "https://openai.example/gpt-5-6"}]
    kept, dropped, _ = dedupe_stories(
        [_story("Old story", "https://openai.example/gpt-5-6"), _story("Fresh story", "https://new.example/x")],
        seen,
    )
    assert dropped == 1 and [s.title for s in kept] == ["Fresh story"]


def test_title_repeat_kept_but_marked_for_update_rule():
    seen = [{"fingerprint": title_fingerprint("OpenAI launches GPT-5.6 in three tiers"),
             "fp_kind": "title", "canonical": "openai launches gpt-5.6 three tiers"}]
    kept, dropped, seen_titles = dedupe_stories(
        [_story("OpenAI launches GPT-5.6 in three tiers", "https://different.example/url")], seen
    )
    assert dropped == 0 and len(kept) == 1
    assert seen_titles == ["OpenAI launches GPT-5.6 in three tiers"]  # reduce gets the Update: context


def test_in_run_merge_one_item_three_citations(test_cfg, store):
    outcome = run_fixture_briefing(test_cfg, store, no_send=True)
    items = [i for s in outcome.briefing.sections for i in s.items]
    gpt = [i for i in items if "GPT-5.6" in i.headline]
    assert len(gpt) == 1, "same story from 3 newsletters must merge into one item"
    labels = {r.label for r in gpt[0].source_refs}
    assert labels == {"TLDR AI", "The Neuron", "The Rundown"}


def test_cross_day_dedupe_shrinks_story_count(test_cfg, store):
    yesterday = RUN_DATE - timedelta(days=1)
    store.upsert_seen([{"fingerprint": url_fingerprint("https://openai.example/gpt-5-6"),
                        "fp_kind": "url", "canonical": "https://openai.example/gpt-5-6",
                        "day": yesterday}])
    outcome = run_fixture_briefing(test_cfg, store, no_send=True)
    # 8 mock stories total; the GPT-5.6 URL appears in 3 of them → 5 survive
    assert outcome.briefing.stats.stories_extracted == 8
    assert outcome.briefing.stats.stories_after_dedupe == 5


def test_seen_fingerprints_recorded_for_tomorrow(test_cfg, store):
    run_fixture_briefing(test_cfg, store, no_send=True)
    seen = store.seen_fingerprints(within_days=3, as_of=RUN_DATE)
    kinds = {r["fp_kind"] for r in seen}
    assert kinds == {"url", "title"} and len(seen) >= 10


def test_relevance_callout_only_where_profile_matches(test_cfg, store):
    outcome = run_fixture_briefing(test_cfg, store, no_send=True)
    items = [i for s in outcome.briefing.sections for i in s.items]
    with_note = [i for i in items if i.relevance_note]
    assert any("Aurora" in i.relevance_note for i in with_note)  # agent-tooling story matches profile
    gpt = next(i for i in items if "GPT-5.6" in i.headline)
    assert gpt.relevance_note is None  # no forced relevance


def test_sections_use_configured_names_in_order(test_cfg, store):
    outcome = run_fixture_briefing(test_cfg, store, no_send=True)
    names = [s.name for s in outcome.briefing.sections]
    assert names == ["AI Industry Developments", "Software Engineering and Developer Tools"]


def test_quiet_day_still_produces_briefing(test_cfg, store, tmp_path):
    empty = tmp_path / "empty"
    (empty / "eml").mkdir(parents=True)
    (empty / "expected").mkdir()
    outcome = run_fixture_briefing(test_cfg, store, no_send=True, fixtures_dir=empty)
    assert outcome.briefing.quiet_day is True
    assert outcome.rendered.subject.endswith("quiet day · 0 need attention")
    assert outcome.status == "succeeded"
