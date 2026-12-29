"""Fixture source: .eml files + expected/*.yaml sidecars → the same (meta, body)
shape the Gmail connector produces. Powers tests, `faro run --fixtures`, and eval.

Gmail labels come from the API, not MIME, so fixtures carry them in the sidecar
(specs/09 §2).
"""

from __future__ import annotations

import email
import email.policy
from datetime import UTC, datetime
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

import yaml

from faro.connectors.gmail.normalize import parse_authentication_results
from faro.pipeline.models import FetchWindow, ItemMeta, RawBody


class FixtureSource:
    source_type = "fixtures"

    def __init__(self, eml_dir: Path | str, expected_dir: Path | str | None = None):
        self.eml_dir = Path(eml_dir)
        self.expected_dir = Path(expected_dir) if expected_dir else self.eml_dir.parent / "expected"

    def expected(self, fixture_id: str) -> dict:
        path = self.expected_dir / f"{fixture_id}.yaml"
        return yaml.safe_load(path.read_text()) if path.exists() else {}

    def load(self) -> tuple[list[ItemMeta], dict[str, RawBody]]:
        metas: list[ItemMeta] = []
        bodies: dict[str, RawBody] = {}
        for eml in sorted(self.eml_dir.glob("*.eml")):
            fixture_id = eml.stem
            raw = eml.read_bytes()
            sidecar = self.expected(fixture_id)
            msg = email.message_from_bytes(raw, policy=email.policy.default)

            from_name, from_email = parseaddr(msg.get("From", ""))
            from_email = from_email or "unknown@unknown"
            try:
                received = parsedate_to_datetime(msg.get("Date"))
                received = received if received.tzinfo else received.replace(tzinfo=UTC)
            except (TypeError, ValueError):
                received = datetime(2026, 7, 8, 6, 0, tzinfo=UTC)
            _, reply_to = parseaddr(msg.get("Reply-To", "")) if msg.get("Reply-To") else (None, None)

            text_preview = ""
            body_part = msg.get_body(preferencelist=("plain", "html"))
            if body_part is not None:
                try:
                    text_preview = str(body_part.get_content())[:100]
                except Exception:
                    text_preview = ""

            oversize = bool(sidecar.get("oversize"))
            metas.append(
                ItemMeta(
                    external_id=fixture_id,
                    thread_id=sidecar.get("thread_id"),
                    rfc822_message_id=msg.get("Message-ID"),
                    received_at=received,
                    from_email=from_email,
                    from_name=from_name or None,
                    from_domain=from_email.rsplit("@", 1)[-1].lower(),
                    reply_to=reply_to,
                    subject=str(msg.get("Subject", "")),
                    snippet=" ".join(text_preview.split())[:90],
                    gmail_labels=sidecar.get("gmail_labels", ["INBOX"]),
                    size_estimate=2_000_000 if oversize else len(raw),
                    list_id=msg.get("List-Id"),
                    has_list_unsubscribe=msg.get("List-Unsubscribe") is not None,
                    auth_results=parse_authentication_results(msg.get("Authentication-Results")),
                    is_noreply=False,
                    precedence_bulk=str(msg.get("Precedence", "")).lower() in ("bulk", "list"),
                )
            )
            if not oversize:
                bodies[fixture_id] = RawBody(external_id=fixture_id, raw=raw)
        return metas, bodies

    def fetch(self, window: FetchWindow) -> tuple[list[ItemMeta], dict[str, RawBody]]:
        return self.load()
