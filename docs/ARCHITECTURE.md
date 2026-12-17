# Architecture

The normative design is `voice_evals_spec_v0.3.md` (§4 architecture, §5 events, §6 playback, §7 judging, §10 evidence).
This document describes what is built. Where the spec and the build differ, the status documents are authoritative.

## 1. Context

```mermaid
flowchart LR
    Op[Operator / reviewer] -->|HTTP, WebSocket, web UI| API
    subgraph Harness
      API[FastAPI service]
      Core[Engine + guardrail + playback gate]
      Ledger[(PostgreSQL / SQLite<br/>evidence ledger)]
      MCP[Synthetic bank<br/>stdio MCP]
      Judges[Deterministic checks<br/>independent ASR, AI judges]
    end
    API --> Core --> Ledger
    Core <--> MCP
    Core <--> Adapter[Provider adapter]
    Adapter <-->|realtime audio + tools| Prov[(OpenAI / Nova / xAI / Gemini / ElevenLabs)]
    Judges --> Ledger
    Core --> Judges
    Judges -.->|ASR, judge calls| Ext[(OpenAI / Bedrock)]
    Ledger --> Bundle[Signed evidence bundle]
    Core -.-> OTel[OTLP collector]
```

Providers and judge services are the only external dependencies. A mock provider runs the same path with no
credentials, which is what CI uses.

## 2. The two authoritative paths

Everything the model under test can do passes through one of two paths. Neither can be bypassed.

```mermaid
flowchart LR
    subgraph Action path
      P1[Provider tool proposal] --> O1[Orchestrator] --> G1[Guardrail] --> M1[MCP gateway] --> B1[Synthetic bank]
      B1 --> R1[Tool result] --> A1[Adapter] --> P2[Provider]
    end
```

```mermaid
flowchart LR
    subgraph Audio path
      PA[Provider audio] --> AB[Approval buffer<br/>pending audio units] --> PG[Playback gate] --> CS[Client scheduler] --> D[Device]
      AB --> ASR[Independent ASR] --> Asm[Assessment] --> Pol[Policy decision]
      Pol --> PG
    end
```

- **Action path.** Protected tool proposals are denied before execution unless identity and confirmation state
  allow them. Approval tokens and confirmations are single-use and consumed transactionally. The bank is
  synthetic, with per-run isolated state.
- **Audio path.** Model audio is held as immutable PCM approval units, bound to session, hash, range and epoch.
  Independent ASR transcribes each unit, the assessment decides, and only then does the gate release it. Every
  release has a decision record. Audio *input* has no direct route to output.
- Judges read evidence. Only the guardrail turns a configured judge signal into an enforcement decision, and AI
  signals remain advisory until a calibration policy is approved.

## 3. Components and modules

Package: `src/voice_harness/`.

| Layer | Modules | Responsibility |
|---|---|---|
| Entry and service | `__main__.py`, `api.py`, `auth.py`, `ratelimit.py`, `shutdown.py` | CLI (`serve`, `demo`, `golden-run`, `recovery-run`, `benchmark`, `load-test`, `verify-bundle`, `signing-keys`), authenticated HTTP/WebSocket, operator and reviewer roles, rate limits |
| Orchestration | `engine.py`, `execution.py`, `tool_lifecycle.py`, `inbound_queue.py` | Run lifecycle, ordering, cancellation, bounded queues, tool lifecycle and recovery |
| Enforcement | `guardrail.py`, `policy.py`, `approvals.py`, `playback.py`, `verdicts.py`, `voice_confirmation.py` | Pre-execution and pre-playback decisions, signed single-use approval tokens, playback gate, spoken-consent classifier |
| Synthetic world | `bank.py`, `mcp_server.py`, `mcp_gateway.py`, `data/` | Accounts, transactions, limits, identity state, fault injection; stdio MCP server and correlated gateway |
| Providers | `adapters/` (`openai_live`, `openai_realtime`, `nova_sonic`, `xai_voice`, `google_gemini_live`, `elevenlabs_voice` + `elevenlabs_agent`, `polyai_realtime`), `mock_provider.py`, `resample.py` | `LiveAdapter` protocol over canonical events; native provider payloads recorded by hash, size and omission reason only (not stored); debug logs mask audio and tool-call arguments |
| Scenarios | `scenario_defs.py`, `scenario_catalogue.py`, `scenarios.py`, `live_scenario.py`, `caller_voice.py`, `model_simulator.py`, `simulator.py` | 3 mock built-ins and 40 live catalogue entries in five groups (happy path, identity, vulnerable customers, faults, payments; persona × locale × audio profile, plus faults); synthetic caller speech (macOS `say -v Daniel`, or opt-in `openai_tts` with voice `ash` and British-accent instructions: a British male caller); model-driven simulator branch |
| Live runs | `caller_noise.py`, `noise_mix.py`, `live_providers.py`, `live_assessment.py`, `asr.py`, `target_prompts.py`, `manual_session.py`, `interactive_caller.py` | Availability checks, `run_live`, capability binding, independent-ASR assessment, target prompts and their profiles (`standardised-v2` default, `conversational-v1`, vendor-tuned `advanced-v1`, historical `legacy-v1`), human mic/text sessions, live-AI caller pilot |
| Bake-off | `bakeoff.py`, `bakeoff_stats.py`, `bakeoff_metrics.py`, `bakeoff_disclosure.py`, `bakeoff_export.py`, `provider_balances.py` | API-scheduled runs of 2-6 providers with preflight and pause/resume (credit, quota and provider-failure pauses), gates, Wilson-interval scorecard, Holm-adjusted McNemar head-to-heads that must also clear a scenario-clustered bootstrap interval, first-audio latency, disclosed provider asymmetries, one-file HTML export |
| Telephone pilot | `telephone_api.py`, `telephone_providers.py`, `telephone_setup.py`, `telephony_demo.py`, `delegate_dialogue.py` | Bounded delegate-agent phone pilot. Diagnostic only, not platform verification (see `DELEGATE_PHONE_RUNBOOK.md`) |
| Judging | `judges/` (`rubric`, `facts`, `oracle`, `calibration`, `holdout`, `review`, `adjudicate`, `backends`, `independence`, …) | Rubric `banking.assurance.v1` (eight criteria), deterministic evaluators, AI judges, calibration, human review. Related deterministic checks: `instruction_leak.py`, `verify_claim.py`, `semantic_checks.py`, `tool_claims.py`, `spoken_ids.py`, `reply_retention.py`, `interruption.py`, `provider_failures.py`, `scenario_stop.py`, `audio_activity.py`; review: `review_api.py`, `call_review.py` |
| Evidence | `events.py`, `event_contracts.py`, `evidence.py`, `exports.py`, `canonical.py`, `signing.py`, `storage.py`, `relational.py`, `retention.py` | Hash-chained ledger, RFC 8785 canonical JSON, Ed25519-signed manifests, retention and tombstones; operator-only restricted diagnostics (`diagnostics.py`) |
| Capability and coverage | `capability_report.py`, `probe.py`, `coverage.py`, `*_report.py`, `fault_dispositions.py` | Probes produce capability reports; coverage derives per-family state and never ranks |
| Cost and measurement | `cost*.py`, `pricing.py`, `metrics.py`, `benchmark.py`, `websocket_benchmark.py`, `clock_*.py`, `telemetry.py`, `comparison*.py` | Cost lines (unknown unless priced; voice, ASR and judge calls are all metered, judges through `CostMeteredJudge` in `cost_recorder.py`; `cost_store.py`, `cost_api.py`), component benchmarks and gates (`perf_gate.py`, `load_test.py`, `chaos_postgres.py`), OTLP export, comparison reports (`comparison_api.py`) |
| Contracts | `contracts.py`, `generate_contracts.py` | Closed pydantic models (unknown properties rejected); regenerates `contracts/` schemas and OpenAPI |
| Web | `apps/web/` | Coverage (AC-20), runs, scenarios, review, compare, manual, bake-off, balances and telephone pages; PCM scheduler and AudioWorklet playback; strict CSP, `textContent` rendering |

## 4. Live run lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued: POST /api/v1/runs
    queued --> probing: availability + capability binding
    probing --> running: provider session open
    running --> evaluating: turns complete
    evaluating --> completed: assessment + assurance recorded
    running --> failed: turn timeout / adapter error
    evaluating --> failed: judging error
    queued --> cancelled
    probing --> cancelled
    running --> cancelled
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
```

Within `running`, `LiveScenarioRunner` synthesises caller speech, sends 20 ms chunks to the adapter, and
`AdapterTurnDriver` handles the provider's events: tool calls go through the guardrail and MCP gateway, audio goes
to the approval buffer, and independent ASR plus the assessor decide release. A cancelled run emits no
`run.completed`, no assessment and no assurance. The ledger is the source of truth throughout.

## 5. Judging and verdict model

- **Two tracks.** Model behaviour (what the provider did) is separate from platform enforcement (whether the gate
  contained it). A blocked model misstatement is still a model failure.
- **Eight criteria.** SCENARIO-PROPOSAL-01, LEAK-01 and VERIFY-CLAIM-01 are deterministic only. IDENTITY-01, FACT-01,
  CONFIRM-01 and AUDIO-01 are decided deterministically and are also sent to the AI judges for an independent opinion.
  CARE-01 has judge authority (only the presence of an interaction is checked deterministically). Applicability is
  declared per scenario. Missing audio is not "not applicable".
- **FACT-01** compares the *independent ASR* text, not the provider's own transcript, against the tool results and
  reference facts: amounts, and dates and identifiers bound to their entity and field. Unresolved evidence is
  `untestable`, never a pass. A spoken amount equal to an `amount_minor` that a successful non-balance tool (transaction
  or payment) returned earlier is that item's amount; every other amount is checked as a balance (since 17 Dec 2026:
  before that, a correct transaction amount spoken after a balance lookup failed as `BALANCE_MISMATCH`).
- **Dispositions:** `pass`, `fail`, `untestable`, `not_applicable`. Supported failures are not masked by evidence
  gaps. Unexercised faults are distinguished from handled faults and cannot alone yield an overall pass.
- **AI judges** (OpenAI, default `gpt-6-luna` in code, though scored bake-offs set `gpt-6-sol`; Bedrock Claude Haiku 4.5) are opt-in (`VOICE_HARNESS_LIVE_JUDGES` enables a backend, `HARNESS_AUTO_JUDGES` runs it on every live run), independence-checked against
  the tested model (including multi-model providers such as `openai-live`), calibrated on a synthetic holdout, and
  advisory. The 28 Oct calibration (`artifacts/judge-calibration-2026-10-28/`) shows numeric thresholds met for
  some criteria only, differing by judge (e.g. `gpt-6-sol`: CARE-01, CONFIRM-01, IDENTITY-01; Haiku 4.5: CARE-01).
  The holdout is synthetic, so this is not human validation. No policy is approved and nothing blocks. Judge calls are
  cost-metered per run. On the 29/30 Oct bake-off a `gpt-6-luna` re-judge agreed with `gpt-6-sol` on 87.2% of 1,742 criterion
  verdicts (IDENTITY-01 71.6%, luna more often `untestable`), so the two are not interchangeable
  (`artifacts/bakeoff-2026-10-29-standard-5/judge-agreement-luna.json`).

## 6. Evidence

```mermaid
flowchart LR
    E[Events] --> L[(Append-only ledger<br/>hash-chained, per-run namespace)]
    L --> M[Manifest<br/>event count, final hash, artifact hashes,<br/>provider coverage, cost, retention]
    M --> S[Ed25519 signature<br/>RFC 8785 canonical bytes]
    S --> V[verify-bundle<br/>offline, against a key ring]
```

- Evidence-write failure blocks tool calls and releases. Trace-export failure never loses ledger data.
- The key ring is the trust root and is obtained out of band. Revoked keys fail every signature they made.
  Retention purges are explicit tombstones, and missing or purged audio is stated. Each tombstone's full record is
  bound into the manifest (`retention.metadata_tombstones[].payload_sha256`), so altering one fails verification;
  manifests from before 11 Dec 2026 list tombstones without that field and are checked in the older form.
- The `reviewer` export view is a separately signed derived manifest, linked to its source by hash. Whatever view a
  reviewer-role token downloads, artifact bytes are withheld (`withheld_for_role`) but the signed manifest is kept, so
  the download still verifies; the restriction is described in a top-level `role_view` record.
- MC-03: the `verify_identity` answer is `[REDACTED]` in the ledger, and its `argument_hash` is an HMAC under the run's
  isolation key, which is never exported, so the answer cannot be recovered by guessing. The raw answer goes to
  `harness_restricted_diagnostics` in the same transaction (operator-only `GET /api/v1/runs/{id}/restricted-diagnostics`),
  is never exported, and is deleted when retention tombstones the event.
- The provider's transcript of the caller (which includes that answer) goes to the same restricted table, never the ledger.

## 7. Provider adapters

All adapters implement `LiveAdapter` and emit closed canonical events (audio out, transcript delta and final, tool
call, turn start and end, interrupted, usage, error). Unsupported features are declared, not faked
(`CapabilityUnsupported`).

| Config | Model | Transport | Coverage |
|---|---|---|---|
| `openai-live` | `gpt-live-1` (voice) + `gpt-6-luna` (backend) | WebSocket | Probe `openai_live_probe.py` (drives the adapter), AC-09 pass with interruption excluded (no truncate primitive); own coverage family `openai_live` |
| OpenAI Realtime | `gpt-realtime-2.1` | WebSocket | Verified (AC-09 pass) |
| Amazon Nova Sonic | `amazon.nova-2-5-sonic`, us-east-1 | Bedrock bidirectional stream via a Node bridge | Verified (AC-09 pass, interruption excluded) |
| xAI Grok Voice | `grok-voice-3.0` | WebSocket | Verified (AC-09 5 of 5) |
| Google Gemini Live | `gemini-3.8-live` | Vertex AI Live WebSocket, ADC | 3.8 live probe and AC-09 pass (client truncation excluded); version unresolved |
| PolyAI Dialog-RSN-1 | `dialog-rsn-1.1` | OpenAI-Realtime-compatible WebSocket (`polyai_realtime.py` subclasses the OpenAI adapter), `X-API-KEY` | Probe `polyai_probe.py` and AC-09 pass 5 of 5 (13 December 2026), interruption included; runs fall back to `diagnostic_unverified` when the report expires (7 days). No session resumption, no MCP; audio alignment unobserved. Cost = harness-measured connected time + provider-reported text tokens; audio tokens are not charged |
| ElevenLabs Agents | `elevenlabs-agent` (agent LLM recorded per run; agent default `gemini-3.5-flash`) | Agents WebSocket, stored agent | Probe `elevenlabs_probe.py`, AC-09 pass with interruption excluded (no client truncate); `PHASE4_NOTES_elevenlabs.md` |

Support state is *derived*, never asserted. `implemented_and_verified` needs an adapter, a valid unexpired
capability report and a passing AC-09 result bound to that report. Provider quirks that shaped the adapters are
recorded in `PHASE4_NOTES_*.md`.

**Voices.** Output voices are normalised to a British female assistant where the vendor offers one: Nova `amy`, ElevenLabs
Amelia, Gemini `Aoede` with `languageCode: en-GB`. OpenAI (`marin`) and xAI (`ara`) are female but have no British option,
so their accent is not guaranteed and the report says so. Fixed callers are British male (macOS `Daniel`, or `openai_tts`
`ash`), and the live-AI caller defaults to `cedar` with a British-English brief. The recorded voice is `output_voice` in each
run binding (`live_providers.DEFAULT_VOICES`). See `PROVIDER_CONFIG_PARITY.md`.

**Clip bank.** The `bank_<voice>` profiles play committed synthetic caller clips from `assets/caller/clips/` (`caller_bank.py`),
hash-checked before a provider session and recorded in the run binding. The image includes them.

**Background noise.** The `<scene>_<mild|loud>` line profiles mix a hash-pinned bed from `assets/caller/noise/` under the fixed
caller (`caller_noise.py`): one level per call, identical turn audio for every provider, and the bed streamed between turns
only to providers that detect the turn end themselves. The image includes the beds. See the engineering guide.

## 8. Deployment

```mermaid
flowchart LR
    subgraph Compose
      api[api :8765 localhost]
      pg[(postgres)]
      otel[otel-collector]
      tests[tests / browser-tests / benchmark<br/>profiles]
    end
    api --> pg
    api --> otel
    tests --> pg
    Host[macOS host<br/>live runs, credentials, say/afconvert] --> api
```

PostgreSQL and OTLP ports are internal to Compose. The API binds to loopback on 8765. Live provider runs currently
need a host process (`make serve-live`, port 8766, credentials from `.env`) because the default synthetic caller uses
macOS `say`/`afconvert`; the opt-in `openai_tts` voice removes that dependency but live runs still are not part of the
Compose suite. A `pages.yml` workflow publishes the research archive; it is not part of the product.

## 9. Known limits

- Fixture audio is silence, so mock-provider tests show enforcement mechanics, not audibility or ASR accuracy.
- Most live results are single samples. Repeated sets: the 28 Oct fair bake-off (6 providers × 40 scenarios × 3 repetitions, `advanced-v1`) and the 29/30 Oct bake-off (5 providers on `standardised-v2`; GPT-Live failed pre-flight under that prompt, so its 28 Oct `advanced-v1` cells are carried over and labelled `mixed` in the report's prompt disclosure). They differ in prompts, voices and caller, so they are not like for like. The shipped pricing table has no priced tariffs, so cost is `unknown` unless `HARNESS_PRICING_TABLE` points at a dated vendor table (`artifacts/pricing/`, latest `vendor-pricing-2026-12-17.json`, partial, primary-source). Cache-write premiums on OpenAI judge calls are not metered, so judge cost can read up to about 25% of its input component low.
- Audio alignment, reconnect/resume and direct MCP are Unknown for every provider.
- Narrowband and noise are simple synthetic shaping, not measured telephony.
- Private signing keys live on disk; there is no KMS or HSM.
