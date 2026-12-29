"""Frozen-clock DST gate tests: exactly one cron passes the
local-hour check on PDT days, PST days, and transition days."""

from datetime import UTC, datetime

from faro.config import FaroConfig, ScheduleConfig
from faro.gate import should_fire

CFG = FaroConfig(schedule=ScheduleConfig(local_time="07:00", timezone="America/Los_Angeles"))

CRON_A_HOUR = 14  # modal.Cron("0 14 * * *")
CRON_B_HOUR = 15  # modal.Cron("0 15 * * *")


def _fires(month: int, day: int, hour: int, year: int = 2026) -> bool:
    return should_fire(CFG, datetime(year, month, day, hour, 0, tzinfo=UTC))


def test_pdt_summer_day_cron_a_fires_b_skips():
    assert _fires(7, 8, CRON_A_HOUR) is True   # 14:00Z = 07:00 PDT
    assert _fires(7, 8, CRON_B_HOUR) is False  # 15:00Z = 08:00 PDT


def test_pst_winter_day_cron_b_fires_a_skips():
    assert _fires(1, 15, CRON_A_HOUR) is False  # 14:00Z = 06:00 PST
    assert _fires(1, 15, CRON_B_HOUR) is True   # 15:00Z = 07:00 PST


def test_spring_forward_day():
    # 2026-03-08: PST→PDT at 02:00 local; by 14:00Z the offset is already -7
    fires = [_fires(3, 8, h) for h in (CRON_A_HOUR, CRON_B_HOUR)]
    assert fires.count(True) == 1


def test_fall_back_day():
    # 2026-11-01: PDT→PST at 02:00 local; by 14:00Z the offset is already -8
    fires = [_fires(11, 1, h) for h in (CRON_A_HOUR, CRON_B_HOUR)]
    assert fires.count(True) == 1


def test_custom_hour_and_timezone():
    cfg = FaroConfig(schedule=ScheduleConfig(local_time="06:00", timezone="Europe/Berlin"))
    # 04:00Z in July = 06:00 CEST
    assert should_fire(cfg, datetime(2026, 7, 8, 4, 0, tzinfo=UTC)) is True
    assert should_fire(cfg, datetime(2026, 7, 8, 5, 0, tzinfo=UTC)) is False
