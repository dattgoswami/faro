"""Twitter/X OAuth scope assertion (specs/05 §3) — the pure check only.

The token exchange and `faro auth twitter` wizard are operator wiring that
lives outside tonight's scope; what ships here is the G1 layer-1 rule: the
granted scope set must EQUAL the expected set exactly. Broader → the
credential can do more than the spec allows; narrower → the connector would
half-work and fail late. No HTTP client lives in this module — the granted
set arrives as a stored/injected value.
"""

from __future__ import annotations

BOOKMARK_READ = "bookmark.read"
TWEET_READ = "tweet.read"
USERS_READ = "users.read"
LIST_READ = "list.read"
OFFLINE_ACCESS = "offline.access"

SCOPES = [BOOKMARK_READ, TWEET_READ, USERS_READ, LIST_READ, OFFLINE_ACCESS]


class ScopeError(RuntimeError):
    """Granted scopes differ from the exact expected set — refuse to run."""


def check_scope_set(granted: set[str]) -> None:
    """Granted must equal EXACTLY the five read-only scopes (specs/05 §3).

    No write, engagement, DM, or ads scope can ever pass: the credential
    itself cannot like, post, follow, or delete (read_only_enforcement =
    "credential").
    """
    expected = set(SCOPES)
    if granted != expected:
        extra = sorted(granted - expected)
        missing = sorted(expected - granted)
        raise ScopeError(
            f"scope drift: extra={extra or 'none'} missing={missing or 'none'} — "
            "refusing to run. Re-auth and grant exactly the five read-only scopes."
        )
