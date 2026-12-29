"""launchd/cron adapter for privacy-local mode (specs/08 §5.1) — wiring only.

plist example lives in specs/08. This entrypoint runs the briefing once; launchd
owns the schedule (and runs missed jobs on wake — a late briefing, never a
missing one).
"""

from __future__ import annotations

import sys

from faro.cli import main


def run_once() -> int:
    return main(["run"])


if __name__ == "__main__":
    sys.exit(run_once())
