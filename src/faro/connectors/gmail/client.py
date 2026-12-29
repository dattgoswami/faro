"""The ONLY module that touches the Google API SDK (specs/04 §3.3).

`GmailReadOnly` exposes exactly three read methods; `GmailSendToSelf` exposes
exactly one send method whose recipient is resolved internally (G2). The
wrapper-surface unit test locks both public surfaces to this spec.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from email.message import EmailMessage

from faro.pipeline.models import SendReceipt

_METADATA_HEADERS = [
    "From",
    "To",
    "Reply-To",
    "Subject",
    "Date",
    "Message-ID",
    "List-Unsubscribe",
    "List-Id",
    "Precedence",
    "Authentication-Results",
]


def _service(creds):
    from googleapiclient.discovery import build

    return build("gmail", "v1", credentials=creds, cache_discovery=False)


class GmailReadOnly:
    """Read-only Gmail surface: list, get, profile. Nothing else exists here."""

    def __init__(self, creds):
        self._svc = _service(creds)

    def list_messages(self, query: str, page_token: str | None = None) -> dict:
        return (
            self._svc.users()
            .messages()
            .list(userId="me", q=query, pageToken=page_token, includeSpamTrash=False, maxResults=500)
            .execute()
        )

    def get_message(self, message_id: str, format: str = "metadata") -> dict:
        if format not in ("metadata", "raw"):
            raise ValueError("format must be 'metadata' or 'raw' (specs/04 §3.3)")
        request = self._svc.users().messages().get(
            userId="me",
            id=message_id,
            format=format,
            metadataHeaders=_METADATA_HEADERS if format == "metadata" else None,
        )
        return request.execute()

    def get_profile(self) -> dict:
        return self._svc.users().getProfile(userId="me").execute()


class GmailSendToSelf:
    """Send-only surface. The recipient is NOT a parameter (G2): it is resolved
    once from the credential's own profile and hardcoded for the instance."""

    def __init__(self, creds):
        self._svc = _service(creds)
        self._self_email: str = self._svc.users().getProfile(userId="me").execute()["emailAddress"]

    def send(self, subject: str, text_plain: str, html: str) -> SendReceipt:
        msg = EmailMessage()
        msg["To"] = self._self_email
        msg["Subject"] = subject
        msg.set_content(text_plain)
        msg.add_alternative(html, subtype="html")
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        sent = self._svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        return SendReceipt(gmail_message_id=sent["id"], sent_at=datetime.now(UTC))
