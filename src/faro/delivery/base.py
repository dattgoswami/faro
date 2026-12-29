"""Delivery adapter protocol (specs/07 §5). Email-to-self ships first; Telegram
delivery (specs/06 §2) is the designed second."""

from __future__ import annotations

from typing import Protocol

from faro.pipeline.models import Rendered, SendReceipt


class DeliveryAdapter(Protocol):
    def send(self, subject: str, text_plain: str, html: str) -> SendReceipt: ...


def deliver(adapter: DeliveryAdapter, rendered: Rendered) -> SendReceipt:
    return adapter.send(rendered.subject, rendered.text_plain, rendered.html)
