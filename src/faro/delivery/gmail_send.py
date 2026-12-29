"""Email-to-self delivery adapter. The Gmail SDK call itself lives in
connectors/gmail/client.py (the only SDK module, specs/04 §3.3); this module is
the DeliveryAdapter seam future channels plug into alongside."""

from __future__ import annotations

from faro.connectors.gmail.client import GmailSendToSelf
from faro.pipeline.models import SendReceipt


class EmailSelfDelivery:
    def __init__(self, sender: GmailSendToSelf):
        self._sender = sender

    def send(self, subject: str, text_plain: str, html: str) -> SendReceipt:
        return self._sender.send(subject, text_plain, html)
