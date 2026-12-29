"""Normalize: RFC-822 bytes → NormalizedEmail (specs/02 §5).

Untrusted input handling: decode with errors="replace", never execute or render
source HTML, degrade to the Gmail snippet on parse disasters — never crash.
"""

from __future__ import annotations

import email
import email.policy
import re
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from faro.config import TriageConfig
from faro.pipeline.models import (
    AuthResults,
    EmailSignals,
    ItemMeta,
    Link,
    NormalizedEmail,
    RawBody,
    SenderStats,
)

BODY_CAP = 16_000  # newsletter digest cap; triage uses the first 4k (specs/02 §5)
_TRACKING_PARAMS = re.compile(r"^(utm_|fbclid|gclid|mc_|mkt_|ref_src|cmpid)")
_NOREPLY = re.compile(r"no-?reply|do-?not-?reply", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\")\]]+")
_QUOTE_INTRO = re.compile(r"^On .{5,120} wrote:\s*$", re.M)
_SIG_MARKERS = ("\n-- \n", "\nSent from my iPhone", "\nSent from my iPad", "\nGet Outlook for")


def parse_authentication_results(value: str | None) -> AuthResults:
    if not value:
        return AuthResults()
    results: dict[str, str] = {}
    for mech in ("spf", "dkim", "dmarc"):
        m = re.search(rf"\b{mech}=([a-zA-Z]+)", value)
        if not m:
            results[mech] = "unknown"
            continue
        verdict = m.group(1).lower()
        if verdict == "pass":
            results[mech] = "pass"
        elif verdict in ("fail", "permerror", "softfail"):
            results[mech] = "fail"
        elif verdict == "none":
            results[mech] = "none"
        else:
            results[mech] = "unknown"
    return AuthResults(**results)


class _HtmlToText(HTMLParser):
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table", "ul", "ol"}
    _SKIP = {"script", "style", "head", "title"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []
        self.links: list[tuple[str, str]] = []  # (href, text)
        self._skip_depth = 0
        self._href: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag == "a":
            self._href = dict(attrs).get("href")
            self._link_text = []
        elif tag in self._BLOCK:
            self.chunks.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "a" and self._href:
            text = "".join(self._link_text).strip()
            if self._href.startswith(("http://", "https://")):
                self.links.append((self._href, text))
                self.chunks.append(f"{text} ({self._href})" if text else self._href)
            else:
                self.chunks.append(text)
            self._href = None
        elif tag in self._BLOCK:
            self.chunks.append("\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._href is not None:
            self._link_text.append(data)
        else:
            self.chunks.append(data)


def html_to_text(html: str) -> tuple[str, list[tuple[str, str]]]:
    parser = _HtmlToText()
    try:
        parser.feed(html)
    except Exception:
        return re.sub(r"<[^>]+>", " ", html), []
    text = "".join(parser.chunks)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(), parser.links


def canonicalize_url(url: str) -> str:
    """Strip tracking params, lowercase host. NO network calls (G3) — redirect
    hosts stay unresolved by design; title fingerprints carry dedupe weight."""
    try:
        p = urlparse(url)
        query = [(k, v) for k, v in parse_qsl(p.query) if not _TRACKING_PARAMS.match(k)]
        return urlunparse((p.scheme, p.netloc.lower(), p.path, p.params, urlencode(query), ""))
    except ValueError:
        return url


def strip_quotes_and_signature(text: str) -> str:
    m = _QUOTE_INTRO.search(text)
    if m:
        text = text[: m.start()]
    for marker in _SIG_MARKERS:
        idx = text.find(marker)
        if idx > 0:
            text = text[:idx]
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    out = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def extract_text_and_links(raw: bytes) -> tuple[str, list[Link]]:
    """MIME walk: prefer text/plain, else html→text. Raises on unparseable input
    (caller degrades to snippet)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    body_part = msg.get_body(preferencelist=("plain",))
    html_part = msg.get_body(preferencelist=("html",))

    text = ""
    link_pairs: list[tuple[str, str]] = []
    if body_part is not None:
        text = body_part.get_content()
    if not text.strip() and html_part is not None:
        text, link_pairs = html_to_text(html_part.get_content())
    elif html_part is not None:
        _, link_pairs = html_to_text(html_part.get_content())

    for url in _URL_RE.findall(text):
        link_pairs.append((url, ""))

    seen: set[str] = set()
    links: list[Link] = []
    for href, label in link_pairs:
        canonical = canonicalize_url(href.rstrip(".,;"))
        if canonical in seen:
            continue
        seen.add(canonical)
        try:
            domain = urlparse(canonical).netloc
        except ValueError:
            domain = ""
        links.append(Link(url=canonical, domain=domain, text=label or None))
    return text, links[:50]


def normalize(
    meta: ItemMeta,
    raw: RawBody | None,
    history: SenderStats,
    triage_cfg: TriageConfig,
    item_id: str,
) -> NormalizedEmail:
    text = ""
    links: list[Link] = []
    truncated = False

    if raw is not None:
        try:
            text, links = extract_text_and_links(raw.raw)
        except Exception:
            text = meta.snippet  # decoding disaster → snippet, never a crash
        text = strip_quotes_and_signature(text)
        if not text.strip():
            text = meta.snippet  # no-text-part (image-only) → snippet-only triage
        if len(text) > BODY_CAP:
            text = text[: BODY_CAP - 2_000] + "\n…\n" + text[-2_000:]  # head+tail (specs/02 §5)
            truncated = True
    else:
        text = meta.snippet  # metadata-only triage (oversize / suppressed)

    from_email = meta.from_email.lower()
    from_domain = meta.from_domain.lower()
    signals = EmailSignals(
        gmail_categories=[label for label in meta.gmail_labels if label.startswith("CATEGORY_")],
        has_list_unsubscribe=meta.has_list_unsubscribe,
        list_id=meta.list_id,
        precedence_bulk=meta.precedence_bulk,
        auth=meta.auth_results,
        is_noreply=bool(_NOREPLY.search(from_email) or (meta.reply_to and _NOREPLY.search(meta.reply_to))),
        sender_prior_count=history.prior_count,
        sender_is_vip=from_email in {v.lower() for v in triage_cfg.vip},
        sender_is_muted=(
            from_email in {m.lower() for m in triage_cfg.mute_senders}
            or from_domain in {m.lower() for m in triage_cfg.mute_domains}
        ),
    )
    return NormalizedEmail(
        item_id=item_id,
        from_email=from_email,
        from_name=meta.from_name,
        subject=unescape(meta.subject),
        received_at=meta.received_at,
        text=text,
        truncated=truncated,
        links=links,
        signals=signals,
        reply_to=meta.reply_to,
        snippet=unescape(meta.snippet),
        rfc822_message_id=meta.rfc822_message_id,
    )
