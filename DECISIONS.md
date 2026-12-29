# Build decisions — choices the specs left open, or deliberate deviations

1. **Renderer never converts markdown→HTML.** Spec 02 §10 allows "markdown rendered with raw-HTML disabled"; we go stricter: the plaintext part is composed markdown, the HTML part is a separate Jinja2 autoescaped template from the same `Briefing` object. No markdown parser in the dependency tree at all.
2. **JSON columns everywhere** (not PG `ARRAY`/`JSONB`) for clean Postgres+SQLite dual-dialect via SQLAlchemy Core.
3. **Attention cap semantics**: "cap of 7" (spec 02 §9) is implemented as ≤7 items from the 70–89 band; 90–100 criticals are uncapped ("always" wins over the cap on a heavy day).
4. **Resume simplification**: instead of a per-stage checkpoint table, a re-run reuses each item's latest stored triage (`method=reused`) and re-derives digest/attention/render; `trigger=replay` recomputes everything (that's the point of replay). Send idempotency is enforced by `briefings(briefing_date, kind)` + the `sent_at` check-and-set, which is what the M4 gate actually requires.
5. **URL stripping at the render boundary**: every LLM-authored text field is stripped of `http(s)://` URLs (`[link removed]`) — the only links in a briefing are renderer-built Gmail deep links. Slightly stronger than spec 04 §5's "attacker URLs never rendered into the attention section".
6. **argparse over typer** — zero extra dependency for six subcommands.
7. **`chain_entry_skipped` reasons** extended with `unreachable` (local provider probe failed) and `unknown_preset` beyond the spec'd `privacy_tier|missing_key|disabled`.
8. **`tools/gen_fixtures.py` replaces `tools/make_fixture.py`**: one manifest generates .eml + expected.yaml + mock_outputs.yaml so fixture ids can never drift apart.
9. **Fixture-mode item ids are the fixture ids** (store id columns widened to 40 chars): mock outputs key naturally, audit trails read naturally, failure injection targets fixtures by name.
10. **Suppressed bucket** = bands 0–39 (low + muted/noise) with the low/muted split shown in the footer (fork-A's spec 02 refinement, kept).
11. **The failure-notice email** goes through the same `GmailSendToSelf` (G2 applies to failure paths too). If send itself is whats broken, the missed healthchecks ping is the alarm.
12. **Modal image** uses `pip_install_from_pyproject` + `add_local_python_source` (stable across current Modal releases) rather than the newer uv-project image API; swap when the deployment target's Modal version is pinned.
13. **Stage privacy tags are code constants** (`faro/config.py:STAGE_TAGS`), not config — a config typo must never accidentally reclassify a personal stage as public.
14. **Thinking-model handling** (found live against Ollama `qwen3.6:27b`): reasoning burns the whole `max_tokens` budget in a separate channel leaving `content` empty (`finish_reason=length`). Mitigations shipped: per-preset `timeout_s` (local 300s), `no_think_hint` preset flag (Qwen `/no_think` soft switch + Ollama `think:false` extra_body), `<think>`-block stripping in `extract_json`, triage `max_tokens` 1400. Verified: full live triage success incl. the DMARC spoof cap. Remaining truth: 27b-thinking is ~1–2.5 min/call and format-flaky — profile C should run a smaller instruct model, validated via `faro eval triage --providers ollama/<model>` before adoption (specs/09 §12).
15. **No local model of 8B or less is good enough yet** (measured 2026-07-12). A model qualifies if it passes `faro eval triage` and returns valid JSON for at least 7 of 8 digest items in under 30 seconds each. All of these handled the digest but failed the triage importance thresholds:

    | model | triage category accuracy | triage band accuracy | digest JSON valid | slowest item |
    |---|---|---|---|---|
    | qwen3:8b | 79% | 52% | 7/8 | 29.1s |
    | llama3.1:8b | 88% | 62% | 7/8 | 5.2s |
    | qwen2.5-coder:7b | 79% | 60% | 7/8 | 4.0s |

    Must-never-miss recall was 100% for all three. So a fully local setup covers triage and attention, and the newsletter digest needs a free hosted key or a larger local model.
