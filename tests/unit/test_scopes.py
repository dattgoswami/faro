"""Startup scope assertion: refuse to run on ANY drift — broader or narrower."""

import pytest

from faro.connectors.gmail.auth import READONLY_SCOPE, SEND_SCOPE, ScopeError, check_scope_set


def test_exact_scopes_pass():
    check_scope_set({READONLY_SCOPE, SEND_SCOPE})


def test_broader_refuses():
    with pytest.raises(ScopeError, match="extra"):
        check_scope_set({READONLY_SCOPE, SEND_SCOPE, "https://www.googleapis.com/auth/gmail.modify"})


def test_narrower_refuses():
    with pytest.raises(ScopeError, match="missing"):
        check_scope_set({READONLY_SCOPE})


def test_disjoint_refuses():
    with pytest.raises(ScopeError):
        check_scope_set({"https://mail.google.com/"})
