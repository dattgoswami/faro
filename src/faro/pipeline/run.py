"""Run orchestrator (specs/02 §13): fixed stage order, checkpoints, conservation,
idempotent delivery, failure notice, dead-man ping. An email is never silently
dropped — every fetched item lands in exactly one bucket of the briefing.
"""

from __future__ import annotations

import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

from faro import PROMPT_VERSION
from faro.audit import (
    BRIEFING_COMPOSED,
    BRIEFING_RESENT,
    BRIEFING_SENT,
    CONSERVATION_VIOLATION,
    FETCH_COMPLETED,
    ITEM_TRIAGED,
    PURGE_COMPLETED,
    RUN_FINISHED,
    RUN_STARTED,
    SCOPE_CHECK_FAILED,
    SCOPE_CHECK_PASSED,
    SEND_FAILED,
    AuditWriter,
)
from faro.config import FaroConfig
from faro.connectors.fixture_source import FixtureSource
from faro.connectors.gmail.fetch import BodyPolicy, fetch_bodies, fetch_metadata, make_window
from faro.connectors.gmail.normalize import normalize, parse_authentication_results
from faro.llm.router import RouterSet
from faro.pipeline.attention import build_also_received, build_attention, select_attention
from faro.pipeline.digest import (
    compose_digest,
    dedupe_stories,
    extract_stories,
    fingerprints_for,
    make_processing_error,
)
from faro.pipeline.models import (
    AuthResults,
    Briefing,
    Deadline,
    ItemMeta,
    NormalizedEmail,
    ProcessingError,
    RawBody,
    Rendered,
    RunStats,
    SenderStats,
    Story,
    TriageResult,
)
from faro.pipeline.render import render
from faro.pipeline.rules import apply_rules
from faro.pipeline.triage import triage
from faro.store.base import BodyRow, BriefingRow, ItemRow, Store, TriageRow


class Sender(Protocol):
    def send(self, subject: str, text_plain: str, html: str): ...


@dataclass
class RunOutcome:
    status: str  # succeeded | partial | failed | skipped
    run_id: str | None = None
    briefing: Briefing | None = None
    rendered: Rendered | None = None
    sent: bool = False
    error: str | None = None


def _now_local(cfg: FaroConfig, now_utc: datetime | None = None) -> datetime:
    tz = ZoneInfo(cfg.schedule.timezone)
    return (now_utc or datetime.now(UTC)).astimezone(tz)


def _meta_from_row(row: dict) -> ItemMeta:
    auth = row.get("auth_results") or {}
    received = row["received_at"]
    if isinstance(received, str):
        received = datetime.fromisoformat(received)
    if received.tzinfo is None:
        received = received.replace(tzinfo=UTC)
    return ItemMeta(
        external_id=row["external_id"],
        thread_id=row.get("thread_id"),
        rfc822_message_id=row.get("rfc822_message_id"),
        received_at=received,
        from_email=row["from_email"],
        from_name=row.get("from_name"),
        from_domain=row["from_domain"],
        reply_to=row.get("reply_to"),
        subject=row.get("subject", ""),
        snippet=row.get("snippet", ""),
        gmail_labels=row.get("gmail_labels") or [],
        size_estimate=row.get("size_estimate", 0),
        list_id=row.get("list_id"),
        has_list_unsubscribe=bool(row.get("has_list_unsubscribe")),
        auth_results=AuthResults(**auth) if auth else parse_authentication_results(None),
        is_noreply=bool(row.get("is_noreply")),
        precedence_bulk=False,
    )


def _item_row(meta: ItemMeta, body_state: str, stable_id: bool = False) -> ItemRow:
    row = ItemRow(
        external_id=meta.external_id,
        thread_id=meta.thread_id,
        rfc822_message_id=meta.rfc822_message_id,
        received_at=meta.received_at,
        from_email=meta.from_email.lower(),
        from_name=meta.from_name,
        from_domain=meta.from_domain,
        reply_to=meta.reply_to,
        subject=meta.subject,
        snippet=meta.snippet,
        gmail_labels=meta.gmail_labels,
        size_estimate=meta.size_estimate,
        list_id=meta.list_id,
        has_list_unsubscribe=meta.has_list_unsubscribe,
        auth_results=meta.auth_results.model_dump(),
        is_noreply=meta.is_noreply,
        body_state=body_state,
    )
    if stable_id:
        row["id"] = meta.external_id  # fixture mode: ids == fixture ids (mock keying, readable audit)
    return row


def ping_healthchecks(url: str) -> None:
    """Content-free dead-man ping (specs/08 §3). Never raises."""
    if not url:
        return
    try:
        urllib.request.urlopen(url, timeout=10)  # noqa: S310 — fixed config URL, content-free
    except Exception:
        pass


def run_briefing(
    cfg: FaroConfig,
    store: Store,
    routers: RouterSet,
    *,
    gmail=None,
    sender: Sender | None = None,
    fixtures_dir: Path | None = None,
    scope_check: Callable[[], set[str]] | None = None,
    trigger: str = "manual",
    briefing_date: date | None = None,
    no_send: bool = False,
    from_store: bool = False,
    force_resend: bool = False,
    now_utc: datetime | None = None,
) -> RunOutcome:
    local_now = _now_local(cfg, now_utc)
    b_date = briefing_date or local_now.date()

    run = store.start_run(b_date, "morning", trigger, cfg.config_hash, PROMPT_VERSION)
    if run is None:
        return RunOutcome(status="skipped")
    run_id = run["id"]
    audit = AuditWriter(store, run_id)
    audit.emit(RUN_STARTED, trigger=trigger, briefing_date=str(b_date),
               config_hash=cfg.config_hash, prompt_version=PROMPT_VERSION)

    try:
        outcome = _run_stages(
            cfg, store, routers, audit, run_id, b_date, local_now,
            gmail=gmail, sender=sender, fixtures_dir=fixtures_dir, scope_check=scope_check,
            no_send=no_send, from_store=from_store, force_resend=force_resend, trigger=trigger,
        )
        stats = outcome.briefing.stats if outcome.briefing else RunStats()
        store.finish_run(run_id, outcome.status, stats)
        audit.emit(RUN_FINISHED, status=outcome.status, stats=stats.model_dump())
        if outcome.sent:
            ping_healthchecks(cfg.ops.healthchecks_ping)  # ping only after a real deliver (specs/08 §3)
        outcome.run_id = run_id
        return outcome
    except Exception as exc:  # failure path: notice + failed status; never silent
        error = f"{type(exc).__name__}: {exc}"[:400]
        store.finish_run(run_id, "failed", RunStats(), error_summary=error)
        audit.emit(RUN_FINISHED, status="failed", error_class=type(exc).__name__)
        if sender is not None and not no_send:
            try:
                sender.send(
                    subject=f"Faro run FAILED — {b_date}",
                    text_plain=(
                        f"The {b_date} briefing run failed with {type(exc).__name__}.\n"
                        "No briefing was sent. Runbooks: specs/08-deployment-and-ops.md §5.\n"
                        f"Replay after fixing: faro run --date {b_date}\n"
                    ),
                    html=f"<p>The {b_date} briefing run failed with <b>{type(exc).__name__}</b>. "
                    "No briefing was sent. See specs/08 runbooks.</p>",
                )
            except Exception:
                pass  # dead-man alert (missed ping) is the backstop
        return RunOutcome(status="failed", run_id=run_id, error=error)


def _run_stages(
    cfg: FaroConfig, store: Store, routers: RouterSet, audit: AuditWriter, run_id: str,
    b_date: date, local_now: datetime, *, gmail, sender, fixtures_dir, scope_check,
    no_send: bool, from_store: bool, force_resend: bool, trigger: str,
) -> RunOutcome:
    # -- purge first (specs/02 §16) -------------------------------------------
    purged = store.purge_bodies(cfg.retention.body_days)
    audit.emit(PURGE_COMPLETED, bodies_deleted=purged, cutoff=f"{cfg.retention.body_days}d")

    # -- scope assertion before any fetch (G1 layer 1) -------------------------
    if scope_check is not None:
        try:
            granted = scope_check()
            audit.emit(SCOPE_CHECK_PASSED, granted_scopes=sorted(granted))
        except Exception:
            audit.emit(SCOPE_CHECK_FAILED)
            raise

    # -- acquire items ----------------------------------------------------------
    mute_senders = {m.lower() for m in cfg.triage.mute_senders}
    mute_domains = {m.lower() for m in cfg.triage.mute_domains}

    if fixtures_dir is not None:
        source = store.ensure_source("gmail", "fixtures@example.com")
        metas, bodies = FixtureSource(fixtures_dir / "eml", fixtures_dir / "expected").load()
        oversize_ids = {m.external_id for m in metas if m.size_estimate > BodyPolicy().max_bytes}
    elif from_store:
        source = store.ensure_source("gmail", "primary")
        tz = ZoneInfo(cfg.schedule.timezone)
        day_start = datetime.combine(b_date - timedelta(days=1), dt_time(7, 0), tzinfo=tz)
        day_end = datetime.combine(b_date, dt_time(23, 59), tzinfo=tz)
        rows = store.items_for_date(source["id"], day_start, day_end)
        metas = [_meta_from_row(r) for r in rows]
        id_map = {r["external_id"]: r["id"] for r in rows}
        stored_bodies = store.load_bodies(list(id_map.values()))
        bodies = {}
        for ext, iid in id_map.items():
            if iid in stored_bodies:
                bodies[ext] = RawBody(external_id=ext, raw=b"")  # placeholder; text comes from store
        oversize_ids = {r["external_id"] for r in rows if r.get("body_state") == "skipped_oversize"}
    else:
        if gmail is None:
            raise RuntimeError("live run requires a GmailReadOnly client (or --fixtures/--from-store)")
        identity = gmail.get_profile()["emailAddress"]
        source = store.ensure_source("gmail", identity)
        window = make_window(store.last_watermark(source["id"]), local_now.astimezone(UTC))
        metas = fetch_metadata(gmail, window)
        not_muted = [
            m for m in metas
            if m.from_email.lower() not in mute_senders and m.from_domain.lower() not in mute_domains
        ]
        bodies = fetch_bodies(gmail, not_muted)
        oversize_ids = {m.external_id for m in not_muted if m.size_estimate > BodyPolicy().max_bytes}
        audit.emit(FETCH_COMPLETED, window_start=window.after.isoformat(), listed=len(metas),
                   bodies_fetched=len(bodies), skipped_oversize=len(oversize_ids))

    # -- persist items + bodies (idempotent upserts) ----------------------------
    now_utc_ts = datetime.now(UTC)
    store.upsert_items(source["id"], [
        _item_row(m, "skipped_oversize" if m.external_id in oversize_ids else
                  ("fetched" if m.external_id in bodies else "pending"),
                  stable_id=fixtures_dir is not None)
        for m in metas
    ])
    item_ids = store.item_ids_by_external(source["id"], [m.external_id for m in metas])

    # -- normalize ---------------------------------------------------------------
    stats_map = store.sender_stats([m.from_email.lower() for m in metas])
    normalized: dict[str, NormalizedEmail] = {}
    for meta in metas:
        iid = item_ids[meta.external_id]
        prior = stats_map.get(meta.from_email.lower(), SenderStats()).prior_count
        raw = bodies.get(meta.external_id) if bodies.get(meta.external_id) and bodies[meta.external_id].raw else None
        email = normalize(meta, raw, SenderStats(prior_count=max(0, prior - 1)), cfg.triage, item_id=iid)
        if from_store:  # bodies come from the store, already normalized text
            stored = store.load_bodies([iid]).get(iid)
            if stored:
                email = email.model_copy(update={"text": stored["text_content"]})
        normalized[iid] = email

    if not from_store and fixtures_dir is None:
        store.save_bodies([
            BodyRow(item_id=item_ids[ext], text_content=normalized[item_ids[ext]].text,
                    links=[link.model_dump() for link in normalized[item_ids[ext]].links],
                    fetched_at=now_utc_ts)
            for ext in bodies
        ])

    # -- rules + triage (checkpoint per item; resume reuses prior triage) --------
    reuse = store.latest_triage_for_items(list(normalized)) if trigger != "replay" else {}
    profile_hints = cfg.profile_hints()
    triaged: list[tuple[TriageResult, NormalizedEmail, dict]] = []
    triage_rows: list[TriageRow] = []
    for iid, email in normalized.items():
        verdict = apply_rules(email, cfg.triage)
        if iid in reuse:
            prior_row = reuse[iid]
            prior_deadline = None
            if prior_row.get("deadline_text"):
                at = prior_row.get("deadline_at")
                if isinstance(at, str):
                    at = datetime.fromisoformat(at)
                if at is not None and at.tzinfo is None:
                    at = at.replace(tzinfo=UTC)
                prior_deadline = Deadline(at=at, text=prior_row["deadline_text"])
            result = TriageResult(
                item_id=iid, category=prior_row["category"], importance=prior_row["importance"],
                action_required=bool(prior_row["action_required"]),
                deadline=prior_deadline,
                summary=prior_row["summary"], rationale=prior_row["rationale"],
            )
            method, applied = "reused", prior_row.get("signals") or {}
        else:
            result, method, applied = triage(email, verdict, routers["triage"], profile_hints, local_now)
        triaged.append((result, email, applied))
        triage_rows.append(TriageRow(
            item_id=iid, run_id=run_id, method=method.split(":")[0], model=method.partition(":")[2] or None,
            category=result.category, importance=result.importance, action_required=result.action_required,
            deadline_at=result.deadline.at if result.deadline else None,
            deadline_text=result.deadline.text if result.deadline else None,
            summary=result.summary, rationale=result.rationale, signals=applied,
        ))
        audit.emit(ITEM_TRIAGED, item_id=iid, method=method.split(":")[0], model=method.partition(":")[2] or None,
                   category=result.category, importance=result.importance,
                   action_required=result.action_required,
                   possible_spoof=bool(applied.get("possible_spoof")))
    store.save_triage(triage_rows)

    # -- digest (newsletters) ------------------------------------------------------
    newsletters = [(r, e) for r, e, _a in triaged if r.category == "newsletter"]
    labels = {r.item_id: (e.from_name or e.from_email) for r, e in newsletters}
    errors: list[ProcessingError] = []
    stories: list[Story] = []
    digested_item_ids: set[str] = set()
    for result, email in newsletters:
        if not email.text.strip():
            digested_item_ids.add(result.item_id)  # nothing to extract, still accounted
            continue
        try:
            extracted = extract_stories(email, routers["digest_map"], audit)
            stories.extend(extracted)
            digested_item_ids.add(result.item_id)
        except Exception as exc:
            errors.append(make_processing_error(result.item_id, exc))

    seen_rows = store.seen_fingerprints(within_days=3, as_of=b_date)
    kept, dropped, seen_titles = dedupe_stories(stories, seen_rows)
    sections = compose_digest(kept, seen_titles, cfg.profile_text, cfg.sections, labels,
                              routers["digest_reduce"], audit)
    store.save_stories(run_id, [
        {"newsletter_item_id": s.source_item_id, "title": s.title, "url_canonical": s.url,
         "domain": (s.url or "").split("/")[2] if s.url and "//" in s.url else None,
         "entities": s.entities, "topic": s.topic, "summary": s.summary}
        for s in kept
    ])
    store.upsert_seen(fingerprints_for(kept, b_date))

    # -- attention + also-received ---------------------------------------------------
    selected = select_attention(triaged)
    attention = build_attention(selected, routers["attention"])
    attention_ids = {a.item_id for a in attention}
    also = build_also_received(triaged, attention_ids)
    also_ids = {o.item_id for o in also}

    suppressed_muted = sum(1 for r, e, _a in triaged if e.signals.sender_is_muted)
    suppressed_low = sum(
        1 for r, e, _a in triaged
        if r.category != "newsletter" and r.item_id not in attention_ids and r.item_id not in also_ids
        and not e.signals.sender_is_muted
    )

    # -- conservation invariant (specs/02 §13) ------------------------------------------
    errored_ids = {err.item_id for err in errors}
    accounted = len(digested_item_ids) + len(attention_ids) + len(also_ids) + suppressed_muted + suppressed_low + len(errored_ids)
    conservation_ok = accounted == len(normalized)
    if not conservation_ok:
        missing = set(normalized) - digested_item_ids - attention_ids - also_ids - errored_ids
        audit.emit(CONSERVATION_VIOLATION, fetched=len(normalized), accounted=accounted,
                   missing_item_ids=sorted(missing)[:20])

    ledger = routers.ledger
    stats = RunStats(
        fetched=len(normalized),
        newsletters=len(newsletters),
        stories_extracted=len(stories),
        stories_after_dedupe=len(kept),
        llm_calls=ledger.llm_calls,
        tokens_in=ledger.tokens_in,
        tokens_out=ledger.tokens_out,
        providers_used=sorted(ledger.providers_used),
        degraded=ledger.degraded,
        suppressed_low=suppressed_low,
        suppressed_muted=suppressed_muted,
        skipped_oversize=len(oversize_ids),
    )
    quiet = not attention and not any(s.items for s in sections) and not also
    briefing = Briefing(
        briefing_date=b_date, attention=attention, sections=sections, also_received=also,
        suppressed_count=suppressed_low + suppressed_muted, errors=errors, stats=stats,
        conservation_ok=conservation_ok, quiet_day=quiet,
    )

    # -- render + record (idempotent on (date, kind)) --------------------------------------
    rendered = render(briefing)
    briefing_id = store.record_briefing(BriefingRow(
        run_id=run_id, briefing_date=b_date, kind="morning", subject=rendered.subject,
        markdown=rendered.text_plain, html_bytes=rendered.html_bytes,
        counts={"attention": len(attention), "digest": sum(len(s.items) for s in sections),
                "also_received": len(also), "suppressed": briefing.suppressed_count,
                "errors": len(errors)},
        rendered_at=datetime.now(UTC),
    ))
    audit.emit(BRIEFING_COMPOSED, briefing_id=briefing_id, html_bytes=rendered.html_bytes,
               counts=briefing.stats.model_dump())

    status = "partial" if (not conservation_ok or errors) else "succeeded"

    # -- deliver (exactly once; --force-resend is the audited exception) ---------------------
    sent = False
    if not no_send:
        existing = store.get_briefing(b_date, "morning")
        already_sent = bool(existing and existing.get("sent_at"))
        if already_sent and not force_resend:
            pass  # idempotent no-op: run-twice sends once
        else:
            if sender is None:
                raise RuntimeError("delivery requested but no sender configured")
            try:
                receipt = _send_with_retry(sender, rendered)
                store.mark_sent(briefing_id, receipt.gmail_message_id, force=force_resend)
                event = BRIEFING_RESENT if (already_sent and force_resend) else BRIEFING_SENT
                audit.emit(event, briefing_id=briefing_id, gmail_message_id=receipt.gmail_message_id)
                sent = True
            except Exception as exc:
                audit.emit(SEND_FAILED, briefing_id=briefing_id, error_class=type(exc).__name__,
                           will_retry=False)
                raise

    return RunOutcome(status=status, briefing=briefing, rendered=rendered, sent=sent)


def _send_with_retry(sender: Sender, rendered: Rendered):
    try:
        return sender.send(rendered.subject, rendered.text_plain, rendered.html)
    except Exception:
        return sender.send(rendered.subject, rendered.text_plain, rendered.html)  # one retry
