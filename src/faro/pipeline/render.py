"""Render: Briefing → (subject, plaintext/markdown, HTML) — specs/02 §10.

G3 at the render boundary: the LLM never emits markup. All layout is composed
here; every LLM-authored string is URL-stripped and (in HTML) autoescaped.
Attacker URLs never get the briefing's authority — the only links are
renderer-built Gmail deep links.
"""

from __future__ import annotations

import re

from jinja2 import Environment

from faro.pipeline.models import Briefing, Rendered

MAX_HTML_BYTES = 90_000  # Gmail clips at ~102KB; budget 90 (specs/02 §10)
_URL_RE = re.compile(r"https?://\S+")


def sanitize(text: str | None) -> str:
    """Strip URLs from LLM-authored text; renderer-built links are the only links."""
    if not text:
        return ""
    return _URL_RE.sub("[link removed]", text).strip()


def subject_line(briefing: Briefing) -> str:
    day = briefing.briefing_date.strftime("%a, %b %-d")
    stories = sum(len(s.items) for s in briefing.sections)
    if briefing.quiet_day:
        return f"Faro — {day}: quiet day · 0 need attention"
    return f"Faro — {day}: {len(briefing.attention)} need attention · {stories} stories"


def _footer(briefing: Briefing) -> str:
    st = briefing.stats
    conservation = "all items accounted for ✓" if briefing.conservation_ok else "⚠ conservation mismatch — see errors"
    degraded = " · ⚠ ran in degraded mode (rules-only where noted)" if st.degraded else ""
    oversize = f" · {st.skipped_oversize} oversize (metadata-only)" if st.skipped_oversize else ""
    return (
        f"Faro run report: {st.fetched} fetched · {st.newsletters} newsletters → {st.stories_extracted} stories "
        f"→ {st.stories_after_dedupe} after dedupe{oversize} · suppressed: {st.suppressed_low} low + "
        f"{st.suppressed_muted} muted · providers: {', '.join(st.providers_used) or 'rules-only'} · "
        f"tokens {st.tokens_in // 1000}k in / {st.tokens_out // 1000}k out · {conservation}{degraded}"
    )


def to_markdown(briefing: Briefing, trim_level: int = 0) -> str:
    lines: list[str] = [f"# Faro — {briefing.briefing_date.strftime('%A, %B %-d')}", ""]

    lines.append(f"## Needs your attention ({len(briefing.attention)})")
    lines.append("")
    if not briefing.attention:
        lines.append("Nothing needs you today." if briefing.quiet_day else "Nothing urgent surfaced today.")
    for item in briefing.attention:
        spoof = " ⚠ possible spoof (failed authentication)" if item.possible_spoof else ""
        link = f" [Open in Gmail]({item.gmail_link})" if item.gmail_link else ""
        lines.append(f"- **{sanitize(item.headline)}**{spoof}")
        lines.append(f"  Why surfaced: {sanitize(item.why)}{link}")
    lines.append("")

    for section in briefing.sections:
        if not section.items:
            continue
        lines.append(f"## {section.name}")
        lines.append("")
        for item in section.items:
            body = sanitize(item.body)
            if trim_level >= 2:
                body = body.split(". ")[0][:180]
            lines.append(f"**{sanitize(item.headline)}** — {body}")
            if item.relevance_note:
                lines.append(f"*{sanitize(item.relevance_note)}*")
            if item.action_note:
                lines.append(f"*Action: {sanitize(item.action_note)}*")
            refs = ", ".join(ref.label for ref in item.source_refs)
            if refs:
                lines.append(f"(via {refs})")
            lines.append("")

    if trim_level >= 1:
        lines.append(f"## Also received ({len(briefing.also_received)})")
        lines.append("(trimmed for size — see the archive for the full list)")
    else:
        lines.append(f"## Also received ({len(briefing.also_received)})")
        lines.append("")
        lines.append(" · ".join(sanitize(one.text) for one in briefing.also_received) or "—")
    lines.append("")

    if briefing.errors:
        lines.append(f"## Processing notes ({len(briefing.errors)})")
        for err in briefing.errors:
            lines.append(f"- item {err.item_id}: {err.stage} — {err.message}")
        lines.append("")

    lines.append("---")
    lines.append(_footer(briefing))
    return "\n".join(lines)


_HTML_TEMPLATE = """<div style="max-width:640px;margin:0 auto;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#1c1e21;line-height:1.5;padding:16px">
<h1 style="font-size:22px;margin:0 0 16px">Faro — {{ date_long }}</h1>

<h2 style="font-size:17px;border-bottom:2px solid #e8b93c;padding-bottom:4px">Needs your attention ({{ briefing.attention|length }})</h2>
{% if not briefing.attention %}<p style="color:#5f6368">{{ "Nothing needs you today." if briefing.quiet_day else "Nothing urgent surfaced today." }}</p>{% endif %}
{% for item in briefing.attention %}
<div style="margin:0 0 12px;padding:10px 12px;background:#fdf7e8;border-left:3px solid #e8b93c;border-radius:4px">
  <div style="font-weight:600">{{ s(item.headline) }}{% if item.possible_spoof %} <span style="color:#b3261e;font-weight:700">⚠ possible spoof</span>{% endif %}</div>
  <div style="font-size:13px;color:#5f6368;margin-top:2px">Why surfaced: {{ s(item.why) }}
  {% if item.gmail_link %} · <a href="{{ item.gmail_link }}" style="color:#1a73e8">Open in Gmail</a>{% endif %}</div>
</div>
{% endfor %}

{% for section in briefing.sections if section.items %}
<h2 style="font-size:17px;border-bottom:1px solid #dadce0;padding-bottom:4px;margin-top:24px">{{ section.name }}</h2>
{% for item in section.items %}
<p style="margin:0 0 14px"><strong>{{ s(item.headline) }}</strong> — {{ body(item) }}
{% if item.relevance_note %}<br><em style="color:#7a5d00">{{ s(item.relevance_note) }}</em>{% endif %}
{% if item.action_note %}<br><em style="color:#0b57d0">Action: {{ s(item.action_note) }}</em>{% endif %}
{% if item.source_refs %}<br><span style="font-size:12px;color:#80868b">(via {{ item.source_refs|map(attribute='label')|join(', ') }})</span>{% endif %}</p>
{% endfor %}
{% endfor %}

<h2 style="font-size:15px;color:#5f6368;margin-top:24px">Also received ({{ briefing.also_received|length }})</h2>
{% if trim_level >= 1 %}<p style="font-size:13px;color:#80868b">(trimmed for size — see the archive for the full list)</p>
{% else %}<p style="font-size:13px;color:#5f6368">{{ liners }}</p>{% endif %}

{% if briefing.errors %}
<h2 style="font-size:15px;color:#b3261e">Processing notes ({{ briefing.errors|length }})</h2>
<ul style="font-size:13px;color:#5f6368">{% for e in briefing.errors %}<li>item {{ e.item_id }}: {{ e.stage }} — {{ e.message }}</li>{% endfor %}</ul>
{% endif %}

<hr style="border:none;border-top:1px solid #dadce0;margin:24px 0 8px">
<p style="font-size:11px;color:#80868b">{{ footer }}</p>
</div>"""


def to_html(briefing: Briefing, trim_level: int = 0) -> str:
    env = Environment(autoescape=True)

    def body(item):
        text = sanitize(item.body)
        return text.split(". ")[0][:180] if trim_level >= 2 else text

    template = env.from_string(_HTML_TEMPLATE)
    return template.render(
        briefing=briefing,
        date_long=briefing.briefing_date.strftime("%A, %B %-d"),
        s=sanitize,
        body=body,
        liners=" · ".join(sanitize(one.text) for one in briefing.also_received) or "—",
        footer=_footer(briefing),
        trim_level=trim_level,
    )


def render(briefing: Briefing) -> Rendered:
    """Trim ladder (specs/02 §10): full → drop also-received detail → truncate
    digest bodies. The attention section is NEVER trimmed."""
    for trim_level in (0, 1, 2):
        html = to_html(briefing, trim_level)
        html_bytes = len(html.encode())
        if html_bytes <= MAX_HTML_BYTES:
            return Rendered(
                subject=subject_line(briefing),
                text_plain=to_markdown(briefing, trim_level),
                html=html,
                html_bytes=html_bytes,
            )
    return Rendered(  # trim level 2 result even if still over budget — never drop attention
        subject=subject_line(briefing),
        text_plain=to_markdown(briefing, 2),
        html=html,
        html_bytes=html_bytes,
    )
