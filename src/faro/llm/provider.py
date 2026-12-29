"""LLM providers: one OpenAI-compatible implementation covers seven providers;
Bedrock is the one exception (specs/03 §3). Every call is structured against a
pydantic schema.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Protocol

from pydantic import BaseModel, ValidationError

Message = dict[str, str]  # {"role": ..., "content": ...}


class Usage(BaseModel):
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0


class ProviderMeta(BaseModel):
    trains_on_data: bool | None  # None = unknown → treated as True by the privacy gate
    locality: str  # local | private_cloud | cloud
    json_mode: str  # native_schema | json_object | prompt_only
    rpm_throttle: int | None = None
    timeout_s: float = 60.0  # local thinking models need a longer leash (specs/03 §7 profile C)
    notes: str = ""


class RateLimited(RuntimeError):
    pass


class ServerError(RuntimeError):
    pass


class ProviderTimeout(RuntimeError):
    pass


class SchemaFailure(RuntimeError):
    def __init__(self, raw: str, error: str):
        super().__init__(error)
        self.raw = raw
        self.error = error


class LLMProvider(Protocol):
    name: str
    meta: ProviderMeta

    def complete_structured(
        self,
        messages: list[Message],
        schema: type[BaseModel],
        *,
        model: str,
        max_tokens: int = 1024,
        temperature: float = 0.1,
    ) -> tuple[BaseModel, Usage]: ...


def extract_json(text: str) -> str:
    """Salvage a JSON object from prose/code-fence/thinking-model wrapping."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)  # qwen3.6-style reasoning preamble
    if "<think>" in text:  # unclosed think block (truncated reasoning) — keep only what follows it
        text = text.rsplit("<think>", 1)[0]
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    if not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    return text


def validate_or_raise(schema: type[BaseModel], raw: str) -> BaseModel:
    try:
        return schema.model_validate_json(extract_json(raw))
    except (ValidationError, ValueError) as e:
        raise SchemaFailure(raw=raw, error=str(e)[:800]) from e


class OpenAICompatProvider:
    """One class, parameterized by preset: Groq, Gemini (compat endpoint), NIM,
    OpenRouter, Ollama, self-hosted vLLM."""

    def __init__(self, name: str, meta: ProviderMeta, base_url: str, api_key_env: str | None,
                 no_think_hint: bool = False):
        self.name = name
        self.meta = meta
        self.base_url = base_url
        self.api_key_env = api_key_env
        self.no_think_hint = no_think_hint  # Qwen-style soft switch: reasoning burns the whole
        self._client = None                 # token budget in a separate channel otherwise

    def has_key(self) -> bool:
        return self.api_key_env is None or bool(os.environ.get(self.api_key_env))

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI

            api_key = os.environ.get(self.api_key_env, "") if self.api_key_env else "unused"
            self._client = OpenAI(
                base_url=self.base_url, api_key=api_key or "unused",
                timeout=self.meta.timeout_s, max_retries=0,
            )
        return self._client

    def reachable(self, timeout: float = 2.0) -> bool:
        """Cheap probe for local providers (chain-build skip, specs/03 §3)."""
        try:
            from openai import OpenAI

            api_key = os.environ.get(self.api_key_env, "") if self.api_key_env else "unused"
            OpenAI(base_url=self.base_url, api_key=api_key or "unused", timeout=timeout, max_retries=0).models.list()
            return True
        except Exception:
            return False

    def complete_structured(
        self,
        messages: list[Message],
        schema: type[BaseModel],
        *,
        model: str,
        max_tokens: int = 1024,
        temperature: float = 0.1,
    ) -> tuple[BaseModel, Usage]:
        import openai

        response_format: dict | None = None
        if self.meta.json_mode == "native_schema":
            response_format = {
                "type": "json_schema",
                "json_schema": {"name": schema.__name__, "schema": schema.model_json_schema()},
            }
        elif self.meta.json_mode == "json_object":
            response_format = {"type": "json_object"}

        if self.no_think_hint and messages and messages[-1]["role"] == "user":
            messages = messages[:-1] + [
                {"role": "user", "content": messages[-1]["content"] + "\n/no_think"}
            ]

        started = time.monotonic()
        try:
            kwargs: dict = dict(model=model, messages=messages, max_tokens=max_tokens, temperature=temperature)
            if response_format:
                kwargs["response_format"] = response_format
            if self.no_think_hint:
                kwargs["extra_body"] = {"think": False}  # honored by Ollama; ignored elsewhere
            resp = self._get_client().chat.completions.create(**kwargs)
        except openai.RateLimitError as e:
            raise RateLimited(str(e)[:200]) from e
        except openai.APITimeoutError as e:
            raise ProviderTimeout(str(e)[:200]) from e
        except openai.APIStatusError as e:
            # 5xx and 4xx alike (e.g. 404 model-not-pulled on Ollama) → fail over
            # down the chain; the deterministic fallback ships a briefing regardless.
            raise ServerError(f"{e.status_code}: {str(e)[:160]}") from e
        except openai.APIConnectionError as e:
            raise ServerError(str(e)[:200]) from e

        latency_ms = int((time.monotonic() - started) * 1000)
        content = resp.choices[0].message.content or ""
        parsed = validate_or_raise(schema, content)
        usage = Usage(
            provider=self.name,
            model=model,
            input_tokens=getattr(resp.usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(resp.usage, "completion_tokens", 0) or 0,
            latency_ms=latency_ms,
        )
        return parsed, usage


class BedrockProvider:
    """boto3 converse with a single forced tool — Bedrock's most reliable
    structured-output path (specs/03 §3)."""

    name = "bedrock"

    def __init__(self, meta: ProviderMeta, region: str | None = None):
        self.meta = meta
        self.region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._client = None

    def has_key(self) -> bool:
        return True  # standard AWS credential chain; failures surface at call time

    def _get_client(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("bedrock-runtime", region_name=self.region)
        return self._client

    def complete_structured(
        self,
        messages: list[Message],
        schema: type[BaseModel],
        *,
        model: str,
        max_tokens: int = 1024,
        temperature: float = 0.1,
    ) -> tuple[BaseModel, Usage]:
        system = [{"text": m["content"]} for m in messages if m["role"] == "system"]
        convo = [
            {"role": m["role"], "content": [{"text": m["content"]}]}
            for m in messages
            if m["role"] != "system"
        ]
        started = time.monotonic()
        try:
            resp = self._get_client().converse(
                modelId=model,
                system=system,
                messages=convo,
                inferenceConfig={"maxTokens": max_tokens, "temperature": temperature},
                toolConfig={
                    "tools": [
                        {
                            "toolSpec": {
                                "name": "emit",
                                "description": "Emit the structured result.",
                                "inputSchema": {"json": schema.model_json_schema()},
                            }
                        }
                    ],
                    "toolChoice": {"tool": {"name": "emit"}},
                },
            )
        except Exception as e:  # boto3 ClientError zoo → router categories
            code = getattr(getattr(e, "response", {}), "get", lambda *_: {})("Error", {}).get("Code", "")
            if code in ("ThrottlingException", "TooManyRequestsException"):
                raise RateLimited(code) from e
            raise ServerError(str(e)[:200]) from e

        latency_ms = int((time.monotonic() - started) * 1000)
        tool_input: dict | None = None
        for block in resp.get("output", {}).get("message", {}).get("content", []):
            if "toolUse" in block:
                tool_input = block["toolUse"].get("input")
                break
        if tool_input is None:
            raise SchemaFailure(raw=json.dumps(resp.get("output", {}))[:500], error="no toolUse block")
        try:
            parsed = schema.model_validate(tool_input)
        except ValidationError as e:
            raise SchemaFailure(raw=json.dumps(tool_input)[:500], error=str(e)[:800]) from e
        u = resp.get("usage", {})
        return parsed, Usage(
            provider=self.name,
            model=model,
            input_tokens=u.get("inputTokens", 0),
            output_tokens=u.get("outputTokens", 0),
            latency_ms=latency_ms,
        )
