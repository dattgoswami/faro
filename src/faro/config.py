"""Configuration: faro.toml + profile.md + env indirection → one frozen, hashed object.

Spec: specs/01-architecture.md §6. Secret-valued keys use "env:VAR" indirection;
faro.toml never contains secrets. config_hash + prompt_version stamp every run.
"""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Stage privacy tags are code-level facts (specs/01 §1), not configuration.
STAGE_TAGS: dict[str, str] = {
    "triage": "personal",
    "digest_map": "public",
    "digest_reduce": "public",
    "attention": "personal",
}


class ScheduleConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    local_time: str = "07:00"
    timezone: str = "America/Los_Angeles"

    @property
    def target_hour(self) -> int:
        return int(self.local_time.split(":")[0])


class StoreConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    backend: str = "sqlite"  # sqlite | postgres
    sqlite_path: str = ".local/faro.db"
    dsn: str = ""  # resolved from env indirection when backend == postgres


class TriageConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    vip: tuple[str, ...] = ()
    mute_senders: tuple[str, ...] = ()
    mute_domains: tuple[str, ...] = ()
    newsletter_senders: tuple[str, ...] = ()


class SectionDef(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    hints: str = ""


class StageChain(BaseModel):
    model_config = ConfigDict(frozen=True)
    chain: tuple[str, ...] = ()


class BudgetConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    max_input_tokens_per_run: int = 500_000


class PrivacyConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    allow_training_tier_for_personal: bool = False


class RetentionConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    body_days: int = 7


class OpsConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    healthchecks_ping: str = ""  # resolved; empty → ping disabled


class RssConnectorConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    enabled: bool = False
    feeds: tuple[str, ...] = ()


class TwitterConnectorConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    enabled: bool = False
    mode: Literal["bookmarks", "list"] = "bookmarks"  # home-timeline polling is NOT an option (specs/05 §2.3)
    monthly_budget_usd: float | None = None  # no default budget exists on purpose (specs/05 §1)
    max_reads_per_day: int = 50
    list_ids: tuple[str, ...] = ()
    thread_lookup_budget: int = 10

    @model_validator(mode="after")
    def _require_conscious_spend(self):
        if self.enabled and self.monthly_budget_usd is None:
            raise ValueError(
                "connectors.twitter.enabled requires monthly_budget_usd — "
                "the user must consciously choose their spend (specs/05 §1)"
            )
        if self.enabled and self.mode == "list" and not self.list_ids:
            raise ValueError("connectors.twitter.mode='list' requires list_ids")
        return self


class ConnectorsConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    rss: RssConnectorConfig = RssConnectorConfig()
    twitter: TwitterConnectorConfig = TwitterConnectorConfig()


class TelegramDeliveryConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    enabled: bool = False
    bot_token: str = ""  # env-resolved ("env:FARO_TELEGRAM_BOT_TOKEN"); never a literal in faro.toml
    chat_id: int = 0  # pinned by `faro auth telegram`; NEVER a runtime parameter (G2, specs/06 §2)
    include_story_highlights: bool = True

    @model_validator(mode="after")
    def _require_pinned_chat(self):
        if self.enabled and not self.chat_id:
            raise ValueError(
                "delivery.telegram.enabled requires a pinned chat_id — run `faro auth telegram`"
            )
        return self


class DeliveryConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    telegram: TelegramDeliveryConfig = TelegramDeliveryConfig()


class LLMConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    stages: dict[str, StageChain] = Field(default_factory=dict)
    budget: BudgetConfig = BudgetConfig()
    presets: dict[str, dict] = Field(default_factory=dict)  # overrides merged into llm/presets.py


class FaroConfig(BaseModel):
    model_config = ConfigDict(frozen=True)
    schedule: ScheduleConfig = ScheduleConfig()
    store: StoreConfig = StoreConfig()
    triage: TriageConfig = TriageConfig()
    sections: tuple[SectionDef, ...] = ()
    llm: LLMConfig = LLMConfig()
    privacy: PrivacyConfig = PrivacyConfig()
    retention: RetentionConfig = RetentionConfig()
    ops: OpsConfig = OpsConfig()
    connectors: ConnectorsConfig = ConnectorsConfig()
    delivery: DeliveryConfig = DeliveryConfig()
    profile_text: str = ""
    config_hash: str = ""

    def profile_hints(self, max_lines: int = 3) -> list[str]:
        """A few trusted lines for the triage prompt (specs/02 §7)."""
        lines = [
            ln.strip("- ").strip()
            for ln in self.profile_text.splitlines()
            if ln.strip().startswith("-") and "(" not in ln[:6]
        ]
        return [ln for ln in lines if ln][:max_lines]


def _resolve_env(value: object) -> object:
    """Resolve "env:VAR" indirection; missing env vars resolve to ""."""
    if isinstance(value, str) and value.startswith("env:"):
        return os.environ.get(value[4:], "")
    if isinstance(value, dict):
        return {k: _resolve_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env(v) for v in value]
    return value


def load_config(root: Path | str = ".") -> FaroConfig:
    root = Path(root)
    toml_path = root / "faro.toml"
    raw = tomllib.loads(toml_path.read_text()) if toml_path.exists() else {}

    profile_rel = raw.get("profile", {}).get("path", "profile.md")
    profile_path = root / profile_rel
    profile_text = profile_path.read_text() if profile_path.exists() else ""

    # The hash covers the *unresolved* config (no secret values) + profile bytes.
    config_hash = hashlib.sha256(
        json.dumps(raw, sort_keys=True, default=str).encode() + profile_text.encode()
    ).hexdigest()[:16]

    resolved = _resolve_env(raw)
    sections = tuple(SectionDef(**s) for s in resolved.get("sections", []))
    rss_raw = {
        k: tuple(v) if isinstance(v, list) else v
        for k, v in resolved.get("connectors", {}).get("rss", {}).items()
    }
    twitter_raw = {
        k: tuple(v) if isinstance(v, list) else v
        for k, v in resolved.get("connectors", {}).get("twitter", {}).items()
    }
    llm_raw = resolved.get("llm", {})
    stages = {name: StageChain(chain=tuple(sc.get("chain", []))) for name, sc in llm_raw.get("stages", {}).items()}

    return FaroConfig(
        schedule=ScheduleConfig(**resolved.get("schedule", {})),
        store=StoreConfig(**resolved.get("store", {})),
        triage=TriageConfig(**{k: tuple(v) if isinstance(v, list) else v for k, v in resolved.get("triage", {}).items()}),
        sections=sections,
        llm=LLMConfig(
            stages=stages,
            budget=BudgetConfig(**llm_raw.get("budget", {})),
            presets=llm_raw.get("presets", {}),
        ),
        privacy=PrivacyConfig(**resolved.get("privacy", {})),
        retention=RetentionConfig(**resolved.get("retention", {})),
        ops=OpsConfig(**resolved.get("ops", {})),
        connectors=ConnectorsConfig(
            rss=RssConnectorConfig(**rss_raw),
            twitter=TwitterConnectorConfig(**twitter_raw),
        ),
        delivery=DeliveryConfig(
            telegram=TelegramDeliveryConfig(**resolved.get("delivery", {}).get("telegram", {}))
        ),
        profile_text=profile_text,
        config_hash=config_hash,
    )
