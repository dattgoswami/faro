"""Provider presets — data, not code (specs/03 §3). faro.toml [llm.presets.*]
can override any field or add new presets. trains_on_data values are a snapshot
of provider terms (July 2026); the setup flow tells users to re-verify.
"""

from __future__ import annotations

import os
from typing import Any

from faro.llm.provider import BedrockProvider, OpenAICompatProvider, ProviderMeta

PRESETS: dict[str, dict[str, Any]] = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY",
        "json_mode": "json_object",
        "rpm_throttle": 25,
        "trains_on_data": False,  # no-training posture
        "locality": "cloud",
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "api_key_env": "GEMINI_API_KEY",
        "json_mode": "native_schema",
        "rpm_throttle": 10,
        "trains_on_data": True,  # free tier may train on inputs — verify at setup
        "locality": "cloud",
    },
    "nim": {
        "base_url": "https://integrate.api.nvidia.com/v1",
        "api_key_env": "NVIDIA_API_KEY",
        "json_mode": "json_object",
        "rpm_throttle": 30,
        "trains_on_data": None,  # unknown → treated as True by the privacy gate
        "locality": "cloud",
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "api_key_env": "OPENROUTER_API_KEY",
        "json_mode": "json_object",
        "rpm_throttle": 15,
        "trains_on_data": None,  # varies by upstream → treated as True
        "locality": "cloud",
    },
    "ollama": {
        "base_url": os.environ.get("FARO_OLLAMA_URL", "http://localhost:11434/v1"),
        "api_key_env": None,
        "json_mode": "native_schema",
        "rpm_throttle": None,
        "trains_on_data": False,
        "locality": "local",
        "timeout_s": 300.0,  # local thinking models are slow; a daily batch can wait
        "no_think_hint": True,  # disable Qwen-style reasoning channel for structured calls
        "probe_reachability": True,  # skip at chain-build when nothing listens (specs/03 §3)
    },
    "modal-vllm": {
        "base_url": os.environ.get("MODAL_VLLM_URL", ""),
        "api_key_env": "MODAL_VLLM_TOKEN",
        "json_mode": "native_schema",
        "rpm_throttle": None,
        "trains_on_data": False,
        "locality": "private_cloud",
        "timeout_s": 180.0,  # vLLM cold starts
        "probe_reachability": True,
    },
    "bedrock": {
        "json_mode": "native_schema",  # tool-forced
        "rpm_throttle": None,
        "trains_on_data": False,  # AWS: no customer-data training
        "locality": "cloud",
    },
    "mock": {  # tests / offline CI (specs/09 §7); registered here so chains can reference it
        "json_mode": "native_schema",
        "rpm_throttle": None,
        "trains_on_data": False,
        "locality": "local",
    },
}


def build_provider(preset_name: str, overrides: dict[str, Any] | None = None):
    cfg = {**PRESETS.get(preset_name, {}), **(overrides or {})}
    if not cfg:
        raise KeyError(f"unknown provider preset: {preset_name}")
    meta = ProviderMeta(
        trains_on_data=cfg.get("trains_on_data"),
        locality=cfg.get("locality", "cloud"),
        json_mode=cfg.get("json_mode", "json_object"),
        rpm_throttle=cfg.get("rpm_throttle"),
        timeout_s=cfg.get("timeout_s", 60.0),
    )
    if preset_name == "bedrock":
        return BedrockProvider(meta=meta, region=cfg.get("region"))
    if preset_name == "mock":
        from faro.llm.mock import MockProvider

        return MockProvider(meta=meta)
    return OpenAICompatProvider(
        name=preset_name,
        meta=meta,
        base_url=cfg.get("base_url", ""),
        api_key_env=cfg.get("api_key_env"),
        no_think_hint=bool(cfg.get("no_think_hint")),
    )


def needs_probe(preset_name: str, overrides: dict[str, Any] | None = None) -> bool:
    cfg = {**PRESETS.get(preset_name, {}), **(overrides or {})}
    return bool(cfg.get("probe_reachability"))
