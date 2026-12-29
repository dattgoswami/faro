"""Shared pipeline-test plumbing: fixture config, fresh store, mock routers, fake sender."""

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from faro.config import FaroConfig, LLMConfig, OpsConfig, SectionDef, StageChain, TriageConfig
from faro.evalrun import build_single_provider_routers, load_mock_provider
from faro.pipeline.models import SendReceipt
from faro.store.sql import SqlStore

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"
RUN_DATE = date(2026, 7, 8)
NOW_UTC = datetime(2026, 7, 8, 14, 0, tzinfo=UTC)  # 07:00 America/Los_Angeles


class FakeSender:
    def __init__(self, fail_times: int = 0):
        self.sent: list[tuple[str, str, str]] = []
        self.fail_times = fail_times
        self._counter = 0

    def send(self, subject: str, text_plain: str, html: str) -> SendReceipt:
        self._counter += 1
        if self._counter <= self.fail_times:
            raise RuntimeError("simulated send failure")
        self.sent.append((subject, text_plain, html))
        return SendReceipt(gmail_message_id=f"gm-{len(self.sent)}", sent_at=NOW_UTC)


@pytest.fixture()
def test_cfg() -> FaroConfig:
    return FaroConfig(
        triage=TriageConfig(vip=("vip@examplecorp.example",), mute_senders=("noise@spamco.example",)),
        sections=(
            SectionDef(name="AI Industry Developments", hints="models, labs, funding"),
            SectionDef(name="Software Engineering and Developer Tools", hints="languages, tools"),
        ),
        llm=LLMConfig(stages={s: StageChain(chain=("mock/mock",)) for s in
                              ("triage", "digest_map", "digest_reduce", "attention")}),
        ops=OpsConfig(healthchecks_ping=""),
        profile_text=(FIXTURES_DIR / "profile.md").read_text(),
        config_hash="testhash",
    )


@pytest.fixture()
def store(tmp_path) -> SqlStore:
    st = SqlStore.from_config("sqlite", sqlite_path=str(tmp_path / "faro.db"))
    st.create_all()
    return st


@pytest.fixture()
def mock_routers():
    return build_single_provider_routers(load_mock_provider(FIXTURES_DIR))


def run_fixture_briefing(cfg, store, routers=None, sender=None, *, no_send=False,
                         trigger="manual", force_resend=False, fixtures_dir=FIXTURES_DIR,
                         briefing_date=RUN_DATE):
    from faro.pipeline.run import run_briefing

    routers = routers or build_single_provider_routers(load_mock_provider(FIXTURES_DIR))
    return run_briefing(
        cfg, store, routers, sender=sender, fixtures_dir=fixtures_dir, trigger=trigger,
        briefing_date=briefing_date, no_send=no_send, force_resend=force_resend, now_utc=NOW_UTC,
    )
