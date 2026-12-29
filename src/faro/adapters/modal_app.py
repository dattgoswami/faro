"""Modal adapter (specs/02 §15, specs/08 §2) — wiring only, zero business logic.

Deploy:  modal deploy src/faro/adapters/modal_app.py
Manual:  modal run src/faro/adapters/modal_app.py::run_manual --date 2026-07-08
Preview: modal run src/faro/adapters/modal_app.py::preview

No Modal-level retries: a platform retry after a successful send would
double-email; recovery is checkpoint resume + the dead-man alert.
"""

from __future__ import annotations

import modal

app = modal.App("faro")

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install_from_pyproject("pyproject.toml")
    .add_local_python_source("faro")
    .add_local_file("faro.toml", "/app/faro.toml")
    .add_local_file("profile.md", "/app/profile.md")
)

SECRETS = [
    modal.Secret.from_name("faro-gmail"),
    modal.Secret.from_name("faro-llm"),
    modal.Secret.from_name("faro-db"),
    modal.Secret.from_name("faro-ops", required_keys=[]),
]


def _execute(trigger: str, date_str: str | None = None, send: bool = True, from_store: bool = False,
             force_resend: bool = False, gate: bool = False) -> str:
    from datetime import date as date_cls

    from faro.audit import AuditWriter
    from faro.cli import _gmail_pair, _store
    from faro.config import load_config
    from faro.gate import should_fire
    from faro.llm.router import build_routers
    from faro.pipeline.run import run_briefing

    cfg = load_config("/app")
    if gate and not should_fire(cfg):
        return "skipped (off-hour cron — DST pair, specs/08 §2.4)"

    store = _store(cfg)
    routers = build_routers(cfg, AuditWriter(store))
    gmail = sender = scope_check = None
    if not from_store:
        gmail, sender, scope_check = _gmail_pair()
    elif send:
        _, sender, _ = _gmail_pair()

    outcome = run_briefing(
        cfg, store, routers, gmail=gmail, sender=sender, scope_check=scope_check,
        trigger=trigger, briefing_date=date_cls.fromisoformat(date_str) if date_str else None,
        no_send=not send, from_store=from_store, force_resend=force_resend,
    )
    return f"status={outcome.status} sent={outcome.sent} run_id={outcome.run_id} error={outcome.error or '-'}"


@app.function(image=image, secrets=SECRETS, schedule=modal.Cron("0 14 * * *"), timeout=1800)
def cron_a() -> str:
    """07:00 America/Los_Angeles during PDT."""
    return _execute("cron", gate=True)


@app.function(image=image, secrets=SECRETS, schedule=modal.Cron("0 15 * * *"), timeout=1800)
def cron_b() -> str:
    """07:00 America/Los_Angeles during PST."""
    return _execute("cron", gate=True)


@app.function(image=image, secrets=SECRETS, timeout=1800)
def run_manual(date: str | None = None, send: bool = True, from_store: bool = False,
               force_resend: bool = False) -> str:
    return _execute("replay" if (from_store or force_resend) else "manual",
                    date, send, from_store, force_resend)


@app.local_entrypoint()
def preview(date: str | None = None) -> None:
    """Replay from the store and print markdown — never sends."""
    print(run_manual.remote(date=date, send=False, from_store=True))
