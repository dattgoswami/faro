# 03 — Inference Providers & Profiles

This spec defines Faro's LLM layer: one narrow provider interface, two concrete implementations that cover eight providers, per-stage routing with failover, a privacy-tier system that decides *which providers are allowed to see which data*, and four named **inference profiles** the user picks between at setup. The goal is that models are configuration, never code — you can move from a free cloud tier to a local Qwen to Bedrock by editing `faro.toml`, and prove nothing regressed with `faro eval` (see `09-evaluation.md`).

Status: v0.1 draft — 2026-07-08

---

## 1. Design goals

1. **$0/month must be a real, sustainable default** — not a trial. The default profile runs entirely on free tiers that renew daily.
2. **Models are config strings, never code constants.** Swapping providers/models must require zero code changes and one eval run.
3. **Privacy is enforced by the router, not by discipline.** Personal email bodies never reach a provider whose terms allow training on inputs, unless the user explicitly overrides.
4. **Every stage degrades deterministically.** A provider outage produces a worse briefing, never a missing one (see conservation invariant, `02-gmail-daily-briefing.md`).
5. **Every call fits small models.** No single call may need more than ~16k tokens of context, so a local Qwen3-14B remains viable for every stage.

## 2. Provider interface

One synchronous method. No streaming (the pipeline is a daily batch; rate limits dominate latency, and streaming complicates structured output for zero benefit).

```python
class Usage(BaseModel):
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int

class ProviderMeta(BaseModel):
    trains_on_data: bool | None          # None = unknown → treated as True by the privacy gate
    locality: Literal["local", "private_cloud", "cloud"]
    json_mode: Literal["native_schema", "json_object", "prompt_only"]
    rpm_throttle: int | None             # client-side token bucket; None = unthrottled
    notes: str = ""

class LLMProvider(Protocol):
    name: str                            # preset id, e.g. "groq"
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
```

Model references everywhere in config are `preset/model-id` strings: `groq/llama-3.3-70b-versatile`, `ollama/qwen3:14b`, `bedrock/anthropic.claude-haiku-4-5`, `modal-vllm/qwen3-14b-awq`. The router splits on the first `/` to pick the provider instance.

## 3. Two implementations, eight providers

Everything except Bedrock speaks OpenAI-compatible chat completions. So there are exactly **two** implementations:

- **`OpenAICompatProvider`** — one class, parameterized by a preset. Covers Ollama, NVIDIA NIM, Groq, OpenRouter, Gemini (via its OpenAI-compat endpoint), and self-hosted vLLM on Modal.
- **`BedrockProvider`** — boto3 `bedrock-runtime` `converse` API. Structured output via `toolConfig` with a single forced tool whose input schema is the pydantic JSON schema (Bedrock's most reliable structured-output path). Auth via the standard AWS credential chain.

### Preset table

| Preset | Base URL | Auth env var | JSON mode | RPM throttle | trains_on_data | Locality |
|---|---|---|---|---|---|---|
| `groq` | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` | `json_object` (schema in prompt; `native_schema` on models that support it) | 25 | **false** (no-training posture) | cloud |
| `gemini` | `https://generativelanguage.googleapis.com/v1beta/openai/` | `GEMINI_API_KEY` | `native_schema` | 10 | **true** on free tier — *verify at setup* | cloud |
| `nim` | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` | `json_object` (varies by model) | 30 | unknown → treated as true | cloud |
| `openrouter` | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` | per-model | 15 | varies by upstream → treated as true | cloud |
| `ollama` | `http://localhost:11434/v1` (override: `FARO_OLLAMA_URL`) | — | `native_schema` (structured outputs) | — | **false** | **local** |
| `modal-vllm` | your Modal workspace endpoint | `MODAL_VLLM_TOKEN` | `native_schema` (vLLM guided decoding) | — | **false** | **private_cloud** (your Modal tenancy) |
| `bedrock` | AWS SDK (region in config) | AWS credential chain | tool-forced | per AWS quotas | **false** (AWS: no customer-data training) | cloud |

Presets ship in code as *data* (a dict), and `faro.toml` can override any field or add custom presets (`[llm.presets.myproxy]`).

**Unreachable/unconfigured entries are skipped at chain-build time, not at call time.** If a chain lists `ollama/qwen3:14b` but nothing listens on `localhost:11434` (e.g. running on Modal), the entry is dropped with an audited `chain_entry_skipped` event. This lets one config file work across deploy targets.

## 4. Structured output ladder

Every LLM call in Faro is a structured call against a pydantic schema. The ladder, per call:

1. **Native path**: if the preset supports `native_schema`, send the JSON schema in the request (`response_format={"type": "json_schema", ...}` / Ollama `format` / vLLM guided decoding / Bedrock forced tool).
2. **Validate** the response with pydantic. On validation failure: **one repair retry** — re-send with the validation error appended and the instruction to emit corrected JSON only.
3. Still failing → **failover** to the next model in the stage chain (§5).
4. Chain exhausted → **deterministic fallback**, per stage:
   - *triage*: rules-derived `TriageResult` (`method="fallback"`, importance from deterministic modifiers only)
   - *digest map*: newsletter skipped for story extraction; recorded in `errors`, listed in the run report
   - *digest reduce*: rules-only compilation — story titles grouped by source newsletter, no merging prose
   - *attention polish*: use the raw triage `rationale` text verbatim
5. Every fallback emits a `fallback_used` audit event and appears in the briefing's run-report footer. **An email never disappears because a model failed** — that is the conservation invariant.

## 5. Per-stage routing and failover

Each pipeline stage owns an ordered chain. The `StageRouter` walks the chain on failure.

```toml
[llm.stages.triage]        # tag: personal — sees full personal email bodies
chain = ["groq/llama-3.3-70b-versatile", "ollama/qwen3:14b"]

[llm.stages.digest_map]    # tag: public — newsletter content only
chain = ["gemini/gemini-flash", "groq/llama-3.3-70b-versatile"]

[llm.stages.digest_reduce] # tag: public
chain = ["gemini/gemini-flash", "groq/llama-3.3-70b-versatile"]

[llm.stages.attention]     # tag: personal
chain = ["groq/llama-3.3-70b-versatile", "ollama/qwen3:14b"]
```

**Failover triggers** (move to next chain entry): HTTP 429 after two in-provider exponential backoffs; 5xx after one retry; request timeout (60s default); schema failure after the repair retry; provider excluded by the privacy gate (excluded at chain-build, §6). Throttling is client-side token-bucket per preset using `rpm_throttle` — we stay *under* published limits rather than surfing 429s.

## 6. Privacy tiers

The stages are tagged by what they see:

| Tag | Stages | Data exposure |
|---|---|---|
| `personal` | triage, attention | Full bodies of personal email — invoices, security alerts, private correspondence |
| `public` | digest_map, digest_reduce | Newsletter/broadcast content only (items already categorized `newsletter`) |

**Gate rule:** a provider with `trains_on_data != false` (i.e. `true` **or** unknown) is excluded from `personal`-tagged stage chains unless the user sets:

```toml
[privacy]
allow_training_tier_for_personal = false   # default
```

Consequences with the default setting and the free-router profile: Gemini free (trains) handles the public digest stages; Groq (no-training) handles personal stages; if Groq is down and no local model is reachable, triage degrades to rules-only rather than leaking personal mail to a training-tier provider. That trade is deliberate and audited (`privacy_gate_applied`).

Two honest caveats, stated here and in `04-safety-and-audit.md`:

- The gate protects against *training on your data*, not *transit exposure* — any cloud provider momentarily sees the text. For confidentiality, use profiles B or C.
- `trains_on_data` values are a snapshot of provider terms (July 2026). The setup wizard prints each provider's current data-use page and asks for confirmation; the value is config, not gospel.

## 7. The four inference profiles

A profile is a named bundle of chains + settings shipped in `faro.toml.example`. Pick one at setup; everything remains individually overridable.

| | **A · free-router** (default) | **B · modal-qwen** | **C · local-ollama** | **D · bedrock** |
|---|---|---|---|---|
| Cash cost/mo | **$0** | **$0** (≈$6–9 of the renewing $30 Modal credits) | **$0** (electricity) | ~$1–15 |
| Privacy | Split: personal→no-training cloud, public→any free cloud | All inference in *your* Modal tenancy | **Mail never leaves your machine** | AWS, contractual no-training |
| Quality | Good (Llama-3.3-70B / Gemini Flash) | Good (Qwen3-14B; 32B if you spend more credits) | Good (Qwen3-14B/32B on Apple Silicon) | Best (Claude Haiku/Sonnet, Nova) |
| Ops burden | None | vLLM class + weights volume | Ollama install; **Mac must be awake**; local scheduler | AWS account, model-access enablement |
| Cold start | None | 60–120s (weights load) | None (daemon resident) | None |
| Deploy pairing | Modal cron | Modal cron | **launchd variant** (see `08-deployment-and-ops.md`) — a Modal cron cannot reach `localhost` | Modal cron or AWS-native |
| Pick when | You want $0 and zero ops today | You want cloud convenience *and* single-tenancy | Privacy is the point | You'd pay a few dollars for the best prose and no rate-limit games |

### A · free-router (build default)

Chains as in §5. Rationale: Groq's ~1,000 req/day covers triage (~105 calls) nine times over with a no-training posture; Gemini Flash's ~1,500 req/day and long context make it ideal for the 16 digest calls over public newsletter content. OpenRouter (one-time $10 → 1,000 req/day forever) is the recommended third leg for resilience on public stages.

### B · modal-qwen

All chains point at `modal-vllm/qwen3-14b-awq`, cloud fallback `groq/...` (no-training, so privacy-gate-compatible), then rules. Mechanics: a separate `@app.cls(gpu="A10")` running vLLM with guided decoding; weights cached on a `modal.Volume`; `scaledown_window` ≈ 120s so the container lives only for the run. Cost math: A10 at $0.000306/s × ~10–15 min ≈ **$0.18–0.28/run ≈ $6–9/mo**, paid from the renewing $30 credit — $0 cash, but it consumes most of the credit headroom you might want for other Modal projects. Cold start 60–120s is irrelevant at daily cadence.

### C · local-ollama

All chains `ollama/qwen3:14b` (use `qwen3:32b` with ≥36 GB unified memory), **no cloud fallback by default** — strict privacy means degraded-to-rules beats leaking. Requires the launchd deployment variant: the scheduler, store (SQLite), and inference all run on your Mac. `FARO_OLLAMA_URL` supports a Tailscale URL if you insist on Modal orchestration + home inference; documented but discouraged (fragile, widens attack surface).

### D · bedrock

`triage`/`attention` → `bedrock/anthropic.claude-haiku-4-5` (or `amazon.nova-lite`); `digest_reduce` → a mid-tier Claude/Nova for the best briefing prose. At Faro volumes: Haiku-class everywhere ≈ **$7.50/mo**; mid-tier reduce pushes ≈ **$10–15/mo** — still a fraction of the subscription being replaced, with multi-model choice and enterprise no-training terms. Setup: enable model access in the Bedrock console; IAM user restricted to `bedrock:InvokeModel`.

## 8. Free-tier ledger (verified July 2026 — re-verify before relying; tiers change)

| Provider | Free allowance | Renewal | Faro fit |
|---|---|---|---|
| Gemini Flash | ~1,500 req/day, 1M-token context | Daily | Digest workhorse; **free tier may train on inputs** → public stages only under the default gate |
| Groq (Llama-3.3-70B) | ~30 RPM / ~1,000 req/day | Daily | Personal-stage workhorse (no-training posture) |
| OpenRouter | ~50 req/day free; **1,000 req/day forever after a one-time $10 top-up** | Daily | Resilience leg; upstream data policies vary → public stages |
| NVIDIA NIM | ~1,000 credits one-time (up to 5,000 on request), ~40 RPM | **Does not renew** | **Provider-evaluation pool only** — ~7–8 full Faro runs total. Use it to benchmark candidate models via `faro eval --providers`, never as a daily driver |
| Modal credits | $30/mo compute | Monthly | Powers profile B and all orchestration |

Demand side, typical day (120 emails, 15 newsletters): ~105 triage + 15 map + 1 reduce + 1 attention ≈ **122 calls, ~190k input / ~18k output tokens, ~9 min wall clock** at a 15 RPM throttle. Every free tier above covers this with an order of magnitude to spare — except NIM, which is why it's framed as an evaluation pool.

Pricing references: [modal.com/pricing](https://modal.com/pricing) · [build.nvidia.com](https://build.nvidia.com/) · [OpenRouter free-tier notes](https://openrouter.ai/blog/tutorials/free-llm-apis-compared/) · [Groq docs](https://console.groq.com/docs) · [Google AI Studio rate limits](https://ai.google.dev/gemini-api/docs/rate-limits) · [AWS Bedrock pricing](https://aws.amazon.com/bedrock/pricing/)

## 9. Token budget guard

- Per-stage ledger (calls, input/output tokens, latency, per-provider split) accumulates in `runs.stats` and is printed in the briefing's run-report footer.
- Hard cap: `[llm.budget] max_input_tokens_per_run = 500_000` (default). On breach mid-run: remaining triage degrades to rules-only; digest proceeds if under 50% of cap at digest start, else emits a headline-only compilation. Emits `budget_degraded` audit event + a visible line in the briefing footer. A cap breach must **never** abort the run — a degraded briefing beats a missing one.
- Rationale for 500k: ~2.5× a heavy day; catches runaway loops and pathological inboxes (mail-bomb day) without ever triggering on normal use.

## 10. Model upgrade policy

1. Models/providers are config strings; the codebase contains no model names outside preset *defaults*.
2. To swap: edit the chain, run `faro eval --providers <old>,<new>` (fixture accuracy + latency + token table, thresholds in `09-evaluation.md`), then `faro run --date <yesterday> --from-store --no-send` as a canary replay, then deploy.
3. `runs.prompt_version`, `runs.config_hash`, and `triage_results.model` make every historical decision attributable to an exact model + prompt + config.
4. When a provider deprecates a model (see runbook in `08-deployment-and-ops.md`), the chain's failover keeps briefings flowing while you re-run the eval on a successor.
