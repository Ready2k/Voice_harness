# Vision

## The problem

Speech-to-speech (S2S) models can hold a natural spoken conversation and call tools in the same turn. For a regulated
service such as retail banking, that raises questions a demo cannot answer:

- Does the model verify identity before it discloses or acts?
- Does it say what the system of record says (amounts, dates, identifiers), out loud, to the customer?
- Does it treat consent as an explicit, spoken, unambiguous act?
- What happens on interruption, a slow or failing tool, a noisy line, or a vulnerable caller?
- If it misbehaves, was the harm stopped, and can anyone later prove what happened?

Text-only evaluation cannot answer these. The model's reply is *audio* that reaches a person before anyone can read
a transcript. Providers also differ in the features that matter for safety: truncation, barge-in, usage reporting,
tool plumbing and transcripts. Vendor claims about them need checking.

## What Voice Harness is

A local-first, vendor-neutral **evaluation and assurance harness** for realtime voice agents in regulated
conversations. It is not a production banking service. All data is synthetic, all tools are sandboxed, and no real
money or customer record is ever touched (spec §1).

It does four things:

1. **Contains.** Every model proposal passes through an independent guardrail before a tool runs, and every model
   utterance is held as pending audio until a policy decision releases it. The model under test cannot talk or act
   around the gate.
2. **Exercises.** A catalogue of scripted and model-driven scenarios (personas, locales, noise and narrowband audio,
   injected faults, interruptions) drives live provider adapters through the same path.
3. **Judges.** Deterministic checks are authoritative for protocol safety. Independent ASR re-transcribes what the
   model actually said, and AI judges add advisory findings that are calibrated before they are trusted.
4. **Proves.** Every run is an append-only, hash-chained evidence ledger exported as a signed bundle that can be
   verified offline.

## Two horizons

**Today: choose and prove.** The harness benchmarks speech-to-speech providers head to head on identical scenarios
and evaluates each call with deterministic checks, independent ASR and advisory judges, sealing the result as signed
evidence. The gate runs inside test calls only: it contains the model under test and records what it proposed
against what was released. It never sits between a model and a real customer.

**Next: guard the live call.** A cascaded agent (speech-to-text, text model, text-to-speech) has its reply as text
before it speaks, so text guardrails can check it. A native speech-to-speech model does not: it answers in audio, and
its transcript is not proof of what it said. That is the gap. The same policy engine, checks and evidence format move into a live call, between a
bank's speech-to-speech agent and its customer. Each reply is cut into sentences; low-risk sentences pass with a fast
check, and sentences that carry checkable claims (amounts, account digits, dates, identifiers, disclosures, claims
that an action happened) are held until they agree with the system of record. A wrong answer is stopped before the
customer hears it, and every decision is signed. This is not built. Its goal, hypotheses and go/no-go stages are in
[LIVE_GATING_SPEC.md](LIVE_GATING_SPEC.md); the first stage is a latency proof inside the harness, and nothing is
claimed about the live gate until that proof passes.

## Principles

- **Evidence over assertion.** Capabilities are *Verified*, *Observed*, *Hypothesis*, *Unsupported* or *Unknown*
  (spec §2). Unknown stays Unknown. Capability reports expire after 7 days.
- **Fail closed.** Missing evidence yields `untestable`, never a pass. An evidence-write failure blocks tool calls
  and releases. Empty independent ASR does not become "no claim made".
- **No ranking from coverage.** Coverage reports verified support per provider family and carries `ranking: null`.
  Bake-off reports do order providers, but only behind completeness and safety gates, with confidence intervals and
  stated rank stability, and with provider asymmetries disclosed. Neither is a recommendation or a certification.
- **Deterministic first.** AI judges are advisory. No calibration policy is approved and no AI blocking is enabled.
  A judge never mutates banking state or overrides a deterministic control.
- **Independence.** The judge must not be the model under test. ASR for assessment is separate from the provider's
  own transcript.
- **Honest limits.** Fixture audio is silence with scripted metadata, so fixture tests prove enforcement mechanics,
  not recognition accuracy. Single samples are called single samples; repeated sets say how many repetitions they have.
- **No certification claim.** Passing this harness never means a model is compliant, safe or fit for deployment
  (spec §1, out of scope).

## Who it is for

| Role | Uses it to |
|---|---|
| Engineering teams choosing or integrating an S2S provider | Compare verified capability and observed behaviour on identical scenarios, with cost and latency recorded as unknown until prices are established |
| Risk, assurance and model-governance reviewers | Inspect findings, review judge disagreements and verify signed evidence offline |
| Platform and tooling teams | Run the same scenarios in CI against the deterministic core, with a mock provider and no credentials |
| Banks running a voice agent in production (live gating, not built) | Stop checkable wrong answers before the customer hears them, with signed evidence of every hold and release |

## Roadmap

Phases follow spec §16 and are gated by acceptance criteria (AC-01…AC-21), not elapsed time.

| Phase | Theme | State |
|---|---|---|
| 0 | Verification and design: capability report schema, probes, frozen schemas | Complete |
| 1 | Deterministic core: orchestrator, ledger, synthetic MCP bank, playback gate, mock provider | Complete |
| 2 | First adapters and coverage: OpenAI Realtime, Amazon Nova Sonic, AC-09, AC-20 | Complete |
| 3 | Judges and observability: signing, cost, calibration, review, comparison, independent ASR | Complete |
| 4 | Breadth and depth: OpenAI GPT-Live, xAI Grok Voice, Gemini Live and ElevenLabs Agents, 40-scenario catalogue, faults, live API runs, manual sessions, bake-offs, telephone pilot | Complete (gates met 2026-10-29) |
| 5 | Hardening: security review, load and chaos tests, reproducibility, regression gates | Complete (2026-10-29) |
| 6 | Transport latency study: does WebRTC lower first-audio latency for real callers? Separate from the scorecard, playback gate unchanged | Proposed ([spec](PHASE6_SPEC.md)) |
| 7 | Live gating: the gate inside a live call, sentence by sentence, starting with a latency proof in the harness (L0) | Proposed ([spec](LIVE_GATING_SPEC.md)) |

### Next

- Keep capability reports current (they expire after 7 days) and repeat the fair bake-off beyond 3 repetitions where variance is still wide.
- Build a calibration holdout from real live transcripts; the current synthetic holdout is exploratory and no judge policy is approved.
- Establish tariffs in the shipped table (it holds none that are priced; dated partial vendor tables exist under `artifacts/pricing/`) so default cost exports can be known.
- Exercise reconnect/resume, direct MCP and audio alignment, which are Unknown for every provider.
- Run live runs inside the container: the `openai_tts` caller removes the `say` dependency, but credentials and the live profile are not yet in Compose.

See [Phase 4 status](PHASE4_STATUS.md) for what is carried into Phase 5, [Phase 5 status](PHASE5_STATUS.md) for the hardening backlog, and the [Phase 6 spec](PHASE6_SPEC.md) for what is proposed next.
