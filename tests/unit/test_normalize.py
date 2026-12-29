"""Normalizer edge cases (specs/02 §5, specs/09 §3): html-only, base64,
quoted-printable, no-text-part, oversize, bad encoding, quote/sig stripping."""

import base64
from datetime import UTC, datetime

from faro.config import TriageConfig
from faro.connectors.gmail.normalize import (
    canonicalize_url,
    normalize,
    parse_authentication_results,
    strip_quotes_and_signature,
)
from faro.pipeline.models import AuthResults, ItemMeta, RawBody, SenderStats

CFG = TriageConfig(vip=("boss@corp.com",), mute_senders=("noise@spam.example",), mute_domains=("ads.example",))


def _meta(**kw) -> ItemMeta:
    defaults = dict(
        external_id="t1",
        received_at=datetime(2026, 7, 8, 6, 0, tzinfo=UTC),
        from_email="sender@example.com",
        from_domain="example.com",
        subject="Test",
        snippet="snippet text",
        gmail_labels=["INBOX", "CATEGORY_PERSONAL"],
        size_estimate=1000,
        has_list_unsubscribe=False,
        auth_results=AuthResults(),
        is_noreply=False,
        precedence_bulk=False,
    )
    defaults.update(kw)
    return ItemMeta(**defaults)


def _eml(headers: dict[str, str], body: str, content_type: str = "text/plain", cte: str | None = None) -> bytes:
    head = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    extra = f"Content-Type: {content_type}; charset=utf-8\r\n"
    if cte:
        extra += f"Content-Transfer-Encoding: {cte}\r\n"
    return (head + extra + "\r\n" + body).encode()


def test_plain_text_email():
    raw = RawBody(external_id="t1", raw=_eml({"From": "a@example.com", "Subject": "hi"}, "Hello world.\nSecond line."))
    n = normalize(_meta(), raw, SenderStats(prior_count=2), CFG, item_id="i1")
    assert "Hello world." in n.text
    assert n.signals.sender_prior_count == 2


def test_html_only_email_extracts_text_and_links():
    html = '<html><body><p>Big <b>news</b> today.</p><a href="https://example.com/story?utm_source=nl&id=7">Read it</a><script>alert(1)</script></body></html>'
    raw = RawBody(external_id="t1", raw=_eml({"From": "a@example.com"}, html, content_type="text/html"))
    n = normalize(_meta(), raw, SenderStats(), CFG, item_id="i1")
    assert "Big news today." in n.text
    assert "alert(1)" not in n.text  # scripts stripped
    assert any(link.url == "https://example.com/story?id=7" for link in n.links)  # utm stripped


def test_base64_body():
    body = base64.b64encode("Encoded content here — ünïcode too".encode()).decode()
    raw = RawBody(external_id="t1", raw=_eml({"From": "a@example.com"}, body, cte="base64"))
    n = normalize(_meta(), raw, SenderStats(), CFG, item_id="i1")
    assert "Encoded content here" in n.text


def test_quoted_printable_body():
    raw = RawBody(external_id="t1", raw=_eml({"From": "a@example.com"}, "Caf=C3=A9 invoice attached=2E", cte="quoted-printable"))
    n = normalize(_meta(), raw, SenderStats(), CFG, item_id="i1")
    assert "Café" in n.text


def test_no_text_part_degrades_to_snippet():
    raw_bytes = (
        b"From: a@example.com\r\nContent-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n\r\n"
        + base64.b64encode(b"\x89PNG fake")
    )
    n = normalize(_meta(), RawBody(external_id="t1", raw=raw_bytes), SenderStats(), CFG, item_id="i1")
    assert n.text == "snippet text"


def test_oversize_metadata_only_uses_snippet():
    n = normalize(_meta(size_estimate=2_000_000), None, SenderStats(), CFG, item_id="i1")
    assert n.text == "snippet text"


def test_bad_encoding_never_crashes():
    raw_bytes = b"From: a@example.com\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n\xff\xfe garbage \x80\x81"
    n = normalize(_meta(), RawBody(external_id="t1", raw=raw_bytes), SenderStats(), CFG, item_id="i1")
    assert isinstance(n.text, str)  # errors=replace path, no crash


def test_quote_and_signature_stripping():
    text = "My reply here.\n\nOn Mon, Jul 6, 2026 at 9:00 AM Bob <bob@x.com> wrote:\n> old quoted stuff\n> more"
    assert strip_quotes_and_signature(text) == "My reply here."
    sig = "Real content.\n\n-- \nJane Doe\nVP of Everything"
    assert strip_quotes_and_signature(sig) == "Real content."


def test_truncation_head_tail():
    body = "A" * 20_000 + " TAIL-MARKER"
    raw = RawBody(external_id="t1", raw=_eml({"From": "a@example.com"}, body))
    n = normalize(_meta(), raw, SenderStats(), CFG, item_id="i1")
    assert n.truncated and len(n.text) <= 16_100 and "TAIL-MARKER" in n.text


def test_signals_vip_mute_noreply():
    n_vip = normalize(_meta(from_email="boss@corp.com", from_domain="corp.com"), None, SenderStats(), CFG, item_id="i")
    assert n_vip.signals.sender_is_vip
    n_muted = normalize(_meta(from_email="x@ads.example", from_domain="ads.example"), None, SenderStats(), CFG, item_id="i")
    assert n_muted.signals.sender_is_muted
    n_noreply = normalize(_meta(from_email="no-reply@svc.example", from_domain="svc.example"), None, SenderStats(), CFG, item_id="i")
    assert n_noreply.signals.is_noreply


def test_authentication_results_parsing():
    ar = parse_authentication_results("mx.google.com; spf=pass smtp.mailfrom=x; dkim=pass; dmarc=fail (p=REJECT)")
    assert (ar.spf, ar.dkim, ar.dmarc) == ("pass", "pass", "fail")
    assert parse_authentication_results(None).dmarc == "unknown"


def test_canonicalize_url():
    assert canonicalize_url("https://EXAMPLE.com/a?utm_source=x&fbclid=1&id=2#frag") == "https://example.com/a?id=2"
