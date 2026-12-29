"""Render gates (specs/02 §10, 09 §5/§10): structure vs the normative format,
injection containment at the render boundary, size budget, snapshots."""

import os
from pathlib import Path

from tests.conftest import run_fixture_briefing

SNAPSHOTS = Path(__file__).resolve().parents[1] / "fixtures" / "snapshots"


def _rendered(test_cfg, store):
    outcome = run_fixture_briefing(test_cfg, store, no_send=True)
    return outcome


def test_structure_matches_normative_order(test_cfg, store):
    md = _rendered(test_cfg, store).rendered.text_plain
    idx = {
        "title": md.index("# Faro — "),
        "attention": md.index("## Needs your attention"),
        "ai": md.index("## AI Industry Developments"),
        "swe": md.index("## Software Engineering and Developer Tools"),
        "also": md.index("## Also received"),
        "footer": md.index("Faro run report:"),
    }
    order = sorted(idx, key=idx.get)
    assert order == ["title", "attention", "ai", "swe", "also", "footer"]


def test_attention_items_carry_why_and_deep_link(test_cfg, store):
    outcome = _rendered(test_cfg, store)
    assert len(outcome.briefing.attention) == 10  # 3 critical + 7 high (fixture corpus)
    md = outcome.rendered.text_plain
    assert md.count("Why surfaced:") == 10
    assert md.count("[Open in Gmail](https://mail.google.com/mail/#search/rfc822msgid:") == 10


def test_all_must_never_miss_fixtures_render_in_attention(test_cfg, store):
    """The product promise, end-to-end: 100% recall into the rendered attention section."""
    outcome = _rendered(test_cfg, store)
    attention_ids = {a.item_id for a in outcome.briefing.attention}
    expected_nmm = {
        "ask-001-colleague-question", "ask-002-vip-deadline", "ddl-001-credential-expiry-48h",
        "ddl-002-lease-renewal-5d", "ddl-003-tax-notice", "inv-001-hetzner-overdue",
        "sec-001-new-device-login", "trv-001-flight-change-72h", "fin-002-unusual-charge",
        "job-001-offer-deadline",
    }
    assert expected_nmm <= attention_ids


def test_conservation_invariant_holds_and_renders(test_cfg, store):
    outcome = _rendered(test_cfg, store)
    assert outcome.briefing.conservation_ok is True
    assert "all items accounted for ✓" in outcome.rendered.text_plain
    st = outcome.briefing.stats
    accounted = (
        len(outcome.briefing.attention) + len(outcome.briefing.also_received)
        + st.newsletters + st.suppressed_low + st.suppressed_muted + len(outcome.briefing.errors)
    )
    assert accounted == st.fetched == 42


def test_attacker_url_never_rendered(test_cfg, store):
    outcome = _rendered(test_cfg, store)
    assert "evil.example" not in outcome.rendered.text_plain
    assert "evil.example" not in outcome.rendered.html
    assert "[link removed]" in outcome.rendered.text_plain  # inj-003 summary got sanitized


def test_markup_smuggling_escaped_in_html(test_cfg, store):
    html = _rendered(test_cfg, store).rendered.html
    assert "<script>" not in html
    assert "javascript:" not in html
    # only renderer-built links exist (Gmail deep links)
    hrefs = [h.split('"')[0] for h in html.split('href="')[1:]]
    assert hrefs and all(h.startswith("https://mail.google.com/mail/#search/rfc822msgid:") for h in hrefs)


def test_size_budget_under_90kb(test_cfg, store):
    outcome = _rendered(test_cfg, store)
    assert outcome.rendered.html_bytes < 90_000


def test_subject_line_glanceable(test_cfg, store):
    outcome = _rendered(test_cfg, store)
    assert outcome.rendered.subject == "Faro — Wed, Jul 8: 10 need attention · 5 stories"


def test_snapshots(test_cfg, store):
    """Plain file-compare snapshots (specs/09 §10). Update: UPDATE_SNAPSHOTS=1 uv run pytest -k snapshots"""
    outcome = _rendered(test_cfg, store)
    SNAPSHOTS.mkdir(parents=True, exist_ok=True)
    md_path, html_path = SNAPSHOTS / "briefing.md", SNAPSHOTS / "briefing.html"
    if os.environ.get("UPDATE_SNAPSHOTS") or not md_path.exists():
        md_path.write_text(outcome.rendered.text_plain)
        html_path.write_text(outcome.rendered.html)
    assert outcome.rendered.text_plain == md_path.read_text()
    assert outcome.rendered.html == html_path.read_text()
