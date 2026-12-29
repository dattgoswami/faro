"""Faro CLI — the operator surface (specs/01 §2).

Commands: auth gmail · run · preview · fetch · backfill · eval
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from faro.audit import AuditWriter
from faro.config import FaroConfig, load_config
from faro.store.sql import SqlStore


def _load_dotenv(path: Path = Path(".env")) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


def _store(cfg: FaroConfig) -> SqlStore:
    store = SqlStore.from_config(cfg.store.backend, cfg.store.sqlite_path, cfg.store.dsn)
    if cfg.store.backend == "sqlite":
        store.create_all()  # Postgres schema comes from Alembic + provision SQL (specs/08 §7)
    return store


def _routers(cfg: FaroConfig, store: SqlStore):
    from faro.llm.router import build_routers

    return build_routers(cfg, AuditWriter(store))


def _gmail_pair():
    from faro.connectors.gmail.auth import assert_scopes, runtime_credentials
    from faro.connectors.gmail.client import GmailReadOnly, GmailSendToSelf

    creds = runtime_credentials()
    return GmailReadOnly(creds), GmailSendToSelf(creds), (lambda: assert_scopes(creds))


def cmd_auth(args) -> int:
    if args.provider == "telegram":
        _telegram_auth_steps()
        return 0
    from faro.connectors.gmail.auth import run_wizard

    run_wizard()
    return 0


def _telegram_auth_steps() -> None:
    """Stub wizard (specs/06 §2): the live half — creating the bot and pinning
    the chat id — is operator-only, so this prints the exact steps instead of
    making any network call."""
    print(
        "Telegram delivery setup — manual steps (Faro makes no network calls here):\n"
        "\n"
        "  1. In Telegram, message @BotFather → /newbot → follow the prompts.\n"
        "     Copy the bot token it prints.\n"
        "  2. Put the token in your environment (never in faro.toml):\n"
        "       export FARO_TELEGRAM_BOT_TOKEN=<token>   # or add to .env\n"
        "  3. Send your new bot any DM (bots cannot message you first).\n"
        "  4. Discover your chat id from that DM:\n"
        '       curl -s "https://api.telegram.org/bot$FARO_TELEGRAM_BOT_TOKEN/getUpdates" \\\n'
        "         | python3 -m json.tool   # -> result[0].message.chat.id\n"
        "  5. Pin it in faro.toml — uncomment the [delivery.telegram] block and set:\n"
        "       enabled = true\n"
        "       chat_id = <the id from step 4>\n"
        "\n"
        "The chat id is pinned in config and is never a runtime parameter (G2):\n"
        "the adapter can only ever send to this one chat."
    )


def cmd_run(args) -> int:
    from faro.pipeline.run import run_briefing

    cfg = load_config(args.root)
    store = _store(cfg)
    routers = _routers(cfg, store)
    briefing_date = date.fromisoformat(args.date) if args.date else None
    fixtures_dir = Path(args.fixtures) if args.fixtures else None

    gmail = sender = scope_check = None
    if fixtures_dir is None and not args.from_store:
        gmail, sender, scope_check = _gmail_pair()
    elif not args.no_send:
        _, sender, _ = _gmail_pair()

    outcome = run_briefing(
        cfg, store, routers, gmail=gmail, sender=sender, fixtures_dir=fixtures_dir,
        scope_check=scope_check, trigger="replay" if (args.from_store or args.force_resend) else "manual",
        briefing_date=briefing_date, no_send=args.no_send, from_store=args.from_store,
        force_resend=args.force_resend,
    )
    print(f"status={outcome.status} sent={outcome.sent} run_id={outcome.run_id}")
    if outcome.rendered:
        print(f"subject: {outcome.rendered.subject} · html {outcome.rendered.html_bytes} bytes")
    if outcome.error:
        print(f"error: {outcome.error}", file=sys.stderr)
    return 0 if outcome.status in ("succeeded", "partial", "skipped") else 1


def cmd_preview(args) -> int:
    from faro.pipeline.run import run_briefing

    cfg = load_config(args.root)
    store = _store(cfg)
    fixtures_dir = Path(args.fixtures) if args.fixtures else None
    if args.mock:
        from faro.evalrun import build_single_provider_routers, load_mock_provider

        if fixtures_dir is None:
            print("--mock needs --fixtures", file=sys.stderr)
            return 2
        routers = build_single_provider_routers(load_mock_provider(fixtures_dir), model="mock")
    else:
        routers = _routers(cfg, store)
    outcome = run_briefing(
        cfg, store, routers, fixtures_dir=fixtures_dir, trigger="replay",
        briefing_date=date.fromisoformat(args.date) if args.date else None,
        no_send=True, from_store=fixtures_dir is None,
    )
    if outcome.rendered:
        print(outcome.rendered.text_plain)
        if args.html_out:
            Path(args.html_out).write_text(outcome.rendered.html)
            print(f"\n[html written to {args.html_out}]", file=sys.stderr)
    if outcome.error:
        print(f"error: {outcome.error}", file=sys.stderr)
    return 0 if outcome.status != "failed" else 1


def _print_meta_table(metas, bodies) -> None:
    print(f"{'id':<30} {'from':<34} {'cat/labels':<26} {'auth':<14} {'size':>7} body")
    for m in metas:
        labels = ",".join(label.removeprefix("CATEGORY_") for label in m.gmail_labels if label.startswith("CATEGORY_")) or "-"
        auth = f"dmarc={m.auth_results.dmarc}"
        has_body = "raw" if m.external_id in bodies else ("OVERSIZE" if m.size_estimate > 1_000_000 else "meta")
        print(f"{m.external_id[:30]:<30} {m.from_email[:34]:<34} {labels[:26]:<26} {auth:<14} {m.size_estimate:>7} {has_body}")
    print(f"\n{len(metas)} messages · {len(bodies)} bodies fetched")


def cmd_fetch(args) -> int:
    if args.fixtures:
        from faro.connectors.fixture_source import FixtureSource

        src = FixtureSource(Path(args.fixtures) / "eml", Path(args.fixtures) / "expected")
        metas, bodies = src.load()
        _print_meta_table(metas, bodies)
        return 0

    from faro.connectors.gmail.fetch import fetch_bodies, fetch_metadata
    from faro.pipeline.models import FetchWindow

    gmail, _, scope_check = _gmail_pair()
    scope_check()
    hours = int(args.since.rstrip("h")) if args.since.endswith("h") else 24
    window = FetchWindow(after=datetime.now(UTC) - timedelta(hours=hours), reason=f"cli-{hours}h")
    metas = fetch_metadata(gmail, window)
    bodies = fetch_bodies(gmail, metas)
    _print_meta_table(metas, bodies)
    return 0


def cmd_backfill(args) -> int:
    from faro.connectors.gmail.fetch import fetch_metadata
    from faro.pipeline.models import FetchWindow
    from faro.pipeline.run import _item_row

    cfg = load_config(args.root)
    store = _store(cfg)
    gmail, _, scope_check = _gmail_pair()
    scope_check()
    identity = gmail.get_profile()["emailAddress"]
    source = store.ensure_source("gmail", identity)
    window = FetchWindow(after=datetime.now(UTC) - timedelta(days=args.days), reason=f"backfill-{args.days}d")
    metas = fetch_metadata(gmail, window)
    stats = store.upsert_items(source["id"], [_item_row(m, "pending") for m in metas])
    print(f"backfilled {args.days}d of metadata: {stats['inserted']} new items "
          f"({len(metas)} listed) — rare-sender signal is now seeded")
    return 0


def cmd_eval(args) -> int:
    from faro.evalrun import (
        HEADER,
        build_single_provider_routers,
        load_mock_provider,
        run_triage_eval,
    )
    from faro.llm import presets as preset_mod

    fixtures = Path(args.fixtures)
    refs = args.providers.split(",") if args.providers else ["mock/mock"]
    print(HEADER)
    ok = True
    for ref in refs:
        preset_name, _, model = ref.partition("/")
        provider = load_mock_provider(fixtures) if preset_name == "mock" else preset_mod.build_provider(preset_name)
        routers = build_single_provider_routers(provider, model=model or "mock")
        report = run_triage_eval(routers, ref, fixtures_dir=fixtures)
        print(report.table_row())
        if not report.passes_thresholds():
            ok = False
            for miss in report.misses():
                print(f"    ✗ {miss}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    parser = argparse.ArgumentParser(prog="faro", description="Faro — self-hosted daily briefing agent")
    parser.add_argument("--root", default=".", help="repo root containing faro.toml + profile.md")
    sub = parser.add_subparsers(dest="command", required=True)

    p_auth = sub.add_parser("auth", help="one-time OAuth setup wizard")
    p_auth.add_argument("provider", choices=["gmail", "telegram"])
    p_auth.set_defaults(fn=cmd_auth)

    p_run = sub.add_parser("run", help="run the daily briefing pipeline")
    p_run.add_argument("--date")
    p_run.add_argument("--no-send", action="store_true")
    p_run.add_argument("--from-store", action="store_true", help="replay from stored items (no fetch)")
    p_run.add_argument("--force-resend", action="store_true", help="re-deliver past the sent guard (audited)")
    p_run.add_argument("--fixtures", help="run against a fixture directory instead of Gmail")
    p_run.set_defaults(fn=cmd_run)

    p_prev = sub.add_parser("preview", help="render without sending (replay or fixtures)")
    p_prev.add_argument("--date")
    p_prev.add_argument("--fixtures")
    p_prev.add_argument("--mock", action="store_true",
                        help="use canned model answers (offline; needs --fixtures)")
    p_prev.add_argument("--html-out", help="also write the HTML to this path")
    p_prev.set_defaults(fn=cmd_preview)

    p_fetch = sub.add_parser("fetch", help="fetch + print a signals table (verification)")
    p_fetch.add_argument("--since", default="24h")
    p_fetch.add_argument("--fixtures")
    p_fetch.add_argument("--table", action="store_true", default=True)
    p_fetch.set_defaults(fn=cmd_fetch)

    p_back = sub.add_parser("backfill", help="seed sender history with metadata only")
    p_back.add_argument("--days", type=int, default=90)
    p_back.add_argument("--metadata-only", action="store_true", default=True)
    p_back.set_defaults(fn=cmd_backfill)

    p_eval = sub.add_parser("eval", help="triage eval over the fixture corpus")
    p_eval.add_argument("target", nargs="?", default="triage", choices=["triage"])
    p_eval.add_argument("--providers", help="comma-separated preset/model refs (default: mock/mock)")
    p_eval.add_argument("--fixtures", default="tests/fixtures")
    p_eval.set_defaults(fn=cmd_eval)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
