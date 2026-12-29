"""Lock the Gmail wrapper surfaces to the spec allowlist (specs/04 §3.3, §4).

A new public method on either class fails the build until specs/04 is amended.
"""

from faro.connectors.gmail.client import GmailReadOnly, GmailSendToSelf


def _public_methods(cls) -> set[str]:
    return {
        name
        for name, attr in vars(cls).items()
        if callable(attr) and not name.startswith("_")
    }


def test_readonly_surface_is_exactly_three_reads():
    assert _public_methods(GmailReadOnly) == {"list_messages", "get_message", "get_profile"}


def test_send_surface_is_exactly_send_with_no_recipient_param():
    assert _public_methods(GmailSendToSelf) == {"send"}
    import inspect

    params = list(inspect.signature(GmailSendToSelf.send).parameters)
    assert params == ["self", "subject", "text_plain", "html"]  # G2: no recipient anywhere


def test_get_message_rejects_mutating_formats():
    import pytest

    class _Fake(GmailReadOnly):
        def __init__(self):  # bypass service construction
            pass

    with pytest.raises(ValueError):
        _Fake().get_message("id", format="full")
