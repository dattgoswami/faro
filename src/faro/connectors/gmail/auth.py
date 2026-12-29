"""OAuth: runtime credentials, the startup scope assertion (G1 layer 1), and the
one-time setup wizard — including the publish-to-production step that avoids
Google's 7-day testing-mode refresh-token expiry (specs/02 §14).
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
SCOPES = [READONLY_SCOPE, SEND_SCOPE]
_TOKEN_URI = "https://oauth2.googleapis.com/token"
_TOKENINFO = "https://oauth2.googleapis.com/tokeninfo"


class ScopeError(RuntimeError):
    """Granted scopes differ from the exact expected set — refuse to run."""


def check_scope_set(granted: set[str]) -> None:
    """Pure check: granted must equal EXACTLY the two Faro scopes (specs/04 §3.2).

    Broader → the credential is more dangerous than the spec allows.
    Narrower → the pipeline would half-work and fail late.
    """
    expected = set(SCOPES)
    if granted != expected:
        extra = sorted(granted - expected)
        missing = sorted(expected - granted)
        raise ScopeError(
            f"scope drift: extra={extra or 'none'} missing={missing or 'none'} — "
            "refusing to run. Re-run `faro auth gmail` and grant exactly the two scopes."
        )


def fetch_granted_scopes(access_token: str) -> set[str]:
    """Ask Google's tokeninfo endpoint what the live token can actually do."""
    url = f"{_TOKENINFO}?{urllib.parse.urlencode({'access_token': access_token})}"
    with urllib.request.urlopen(url, timeout=15) as resp:  # Google endpoint (egress allowlist)
        info = json.loads(resp.read().decode())
    return set(info.get("scope", "").split())


def runtime_credentials():
    """Build refreshable credentials from the faro-gmail secret env vars."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    client_id = os.environ.get("GMAIL_CLIENT_ID", "")
    client_secret = os.environ.get("GMAIL_CLIENT_SECRET", "")
    refresh_token = os.environ.get("GMAIL_REFRESH_TOKEN", "")
    if not (client_id and client_secret and refresh_token):
        raise RuntimeError(
            "Missing GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN — "
            "run `faro auth gmail` locally, then create the faro-gmail secret (specs/08 §2.2)."
        )
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=_TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
        scopes=SCOPES,
    )
    creds.refresh(Request())  # also surfaces invalid_grant (revoked token) immediately
    return creds


def assert_scopes(creds) -> set[str]:
    """Startup scope assertion — refuse to run on any drift. Returns granted set."""
    granted = fetch_granted_scopes(creds.token)
    check_scope_set(granted)
    return granted


WIZARD_STEPS = """\
Faro Gmail setup — one time, ~15 minutes. You bring your own Google Cloud project;
that's what keeps Faro free, private, and out of Google's multi-user verification regime.

  1. https://console.cloud.google.com → create project (e.g. "faro-personal").
  2. APIs & Services → Library → enable "Gmail API".
  3. APIs & Services → OAuth consent screen:
       - User type: External → Create.
       - Fill app name ("Faro"), your email for both contact fields. Save through.
       - Audience → add yourself as a Test user.
  4. Credentials → Create credentials → OAuth client ID → type "Desktop app".
     Copy the Client ID and Client Secret; this wizard will ask for them.
  5. After consenting below, RETURN TO THE CONSENT SCREEN and set
     Publish status → "In production".
     >>> THIS STEP IS NOT OPTIONAL: apps left in "Testing" get refresh tokens
     >>> that EXPIRE AFTER 7 DAYS — the classic day-8 death of projects like
     >>> this (specs/02 §14). "In production" + unverified is fine for
     >>> personal use; Google shows a warning you can click through
     >>> (Advanced → Go to Faro (unsafe)) because it's YOUR app on YOUR account.
"""


def run_wizard() -> None:
    """Interactive local flow: consent → refresh token → ready-to-paste secret command."""
    print(WIZARD_STEPS)
    client_id = input("Paste OAuth Client ID: ").strip()
    client_secret = input("Paste OAuth Client Secret: ").strip()

    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_config(
        {
            "installed": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": _TOKEN_URI,
            }
        },
        scopes=SCOPES,
    )
    creds = flow.run_local_server(port=0, prompt="consent")

    granted = fetch_granted_scopes(creds.token)
    check_scope_set(granted)
    print("\n✓ Consent OK — granted exactly: gmail.readonly + gmail.send")
    print("✓ Now set the consent screen to 'In production' (step 5 above), then:\n")
    print("Local runs — put these in .env (never commit):")
    print(f"  GMAIL_CLIENT_ID={client_id}")
    print(f"  GMAIL_CLIENT_SECRET={client_secret}")
    print(f"  GMAIL_REFRESH_TOKEN={creds.refresh_token}")
    print("\nModal deploys — create the secret:")
    print(
        f"  modal secret create faro-gmail GMAIL_CLIENT_ID={client_id} "
        f"GMAIL_CLIENT_SECRET={client_secret} GMAIL_REFRESH_TOKEN={creds.refresh_token}"
    )
