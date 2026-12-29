"""The dual-cron local-time gate (specs/02 §15, specs/08 §2.4).

Two UTC crons (14:00 + 15:00) both call this; exactly one passes the local-hour
check year-round, and the start_run date guard no-ops any residual double fire.
Pure function → frozen-clock testable without Modal.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from faro.config import FaroConfig


def should_fire(cfg: FaroConfig, now_utc: datetime | None = None) -> bool:
    tz = ZoneInfo(cfg.schedule.timezone)
    local = (now_utc or datetime.now(UTC)).astimezone(tz)
    return local.hour == cfg.schedule.target_hour
