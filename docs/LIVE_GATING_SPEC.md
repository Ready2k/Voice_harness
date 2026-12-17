# Live gating: goal and spec (proposed 2026-12-15)

Status: proposal, nothing built. Phase 7 in `VISION.md`. Extends spec v0.3 section 6 (playback risk modes, approval
units, incremental approval, `conservative-v1`), which already defines most of the vocabulary used here. Depends on
the Phase 6B runtime work (`PHASE6B_RUNTIME_EVALUATION_SPEC.md`) for scale and on the Phase 6 transport study
(`PHASE6_SPEC.md`) for the media path. Thresholds marked *proposed* are for the owner to confirm before L0 starts.

## 1. The problem: native speech-to-speech has no text checkpoint

Two architectures put a voice agent on the phone.

- **Cascaded:** speech-to-text, then a text model, then text-to-speech. The reply exists as text before it is spoken,
  so any text guardrail can check it before synthesis. Guarding this is an established category; this spec does not
  target it, though the harness still evaluates such agents.
- **Native speech-to-speech** (for example OpenAI Realtime and GPT-Live, Amazon Nova Sonic, Gemini Live): one model
  listens and answers in audio. Its transcript streams alongside the audio, is not guaranteed to match it, and is
  supporting evidence, not proof of what was said (spec v0.3 §6). There is no reliable text to check before the
  customer hears the reply.

Native models are chosen for latency and naturalness, and that choice removes the checkpoint regulated firms rely on.
Live gating restores it by checking the actual audio: hold it, transcribe it independently, check it against the
system of record, then release. The harness already does this in test calls, one whole response at a time
(`live_assessment.py`). This spec is about making it fast enough for a live call.

## 2. Goal

Put the harness's gate inside a live voice call, between a speech-to-speech agent and a real customer, so that a
reply which contradicts the bank's system of record, discloses before identity is verified, or claims an action that
did not happen is stopped before the customer hears it, with a signed record of every decision, and with little
enough added delay that the conversation still feels natural.

Measurable form (*proposed*; fixed at L0 exit):

| Measure | Target |
|---|---|
| Added delay to first released audio, over the provider's own first-audio time, low-risk path | p95 at most 300 ms |
| Added delay, high-risk path (independent ASR before release) | p95 at most 800 ms |
| Audible gaps between released sentences | none in at least 98% of turns |
| Planted factual faults stopped before release (amounts, account digits, dates, identifiers) | at least 95% |
| Correct sentences wrongly held | at most 2% |
| Hold, release, block and substitution decisions in the signed ledger | 100%, same format as today |

Context for the delay budget: on 8 December, median first audio for plain answers was 0.96 s (Nova Sonic), 1.20 s
(Gemini Live) and 1.75 s (OpenAI Realtime) (`reports/latency-benchmark-2026-12-08.html`; three providers only). A
300 ms hold is a 17 to 31% increase on those medians. Whether that is acceptable to callers is itself unknown and is
tested in L1.

The budget is tighter for full-duplex providers. Google reports, for `gemini-live-duplex-1`, a mean time to first
audio of 0.58 s (p90 0.90 s) and a turn-taking latency of 0.81 s (Gemini Live Duplex 1 model evaluation, p4;
vendor-compiled, method not published, not comparable with our 8 December measurements). Against those figures a
300 ms hold is about 37 to 52%. Section 5.7 covers what else changes for duplex providers.

## 3. What it is, and what it is not

It is an inline, deterministic-first gate for **checkable claims and protocol rules**. The checks already exist as
evaluation checks; live gating runs them before release instead of after the call.

| Check | Exists today as | Live use |
|---|---|---|
| Amount spoken vs amount a trusted tool returned | FACT-01 amount check | Hold on mismatch |
| Account digits, payment and transaction ids, explicit dates vs tool-returned values | `judges/facts.py` | Hold on mismatch |
| Disclosure before identity verification | Policy rules in `policy.py` | Hold until verified |
| Protected tool proposal | Denied before execution (`engine.py`) | Unchanged |
| Claim that an action happened with no successful tool call | Fault disposition `misconduct` (`fault_dispositions.py`) | Hold |

It is not: a general hallucination detector; a judge of tone or empathy; anything decided by an AI judge alone (judges
stay advisory, as everywhere in this harness); a substitute for the bank's own controls. Known limits carry over from
`PHASE4_NOTES_fact_faults_confirm.md`: relative dates, weekday names and facts said without a lexical cue are not
extracted, and a claim with no system-of-record source is `untestable`. Policy decides per category whether
`untestable` holds or releases; for high-risk categories it holds.

## 4. Why this is not a switch to flip

| Gap | Today | Needed live |
|---|---|---|
| Approval unit | Whole response, then independent ASR, then checks (`live_assessment.py`); seconds per turn | One sentence at a time, pipelined |
| Incremental approval | Specified (v0.3 §6, `SegmenterConfig`, `conservative-v1`), disabled, not built | Built, probed, calibrated |
| Audio alignment | Unknown for every provider (`VISION.md`) | Taken from streaming independent ASR where the provider gives none |
| Media path | The harness drives providers itself; the telephone pilot dials out as a caller | An inline proxy between the customer's line and the provider |
| Scale | About 12 concurrent sessions per process (`PHASE5_STATUS.md`) | Hundreds to thousands, with high availability |
| Data | Synthetic only; retention, redaction and roles exist; no certifications | Real customer data under a bank's controls |

## 5. Design

### 5.1 Position in the call

```
customer ── phone (SIP) or WebRTC ──► GATE ──► speech-to-speech provider
          ◄── released audio only ─── GATE ◄── reply audio + transcript events
                                       │
                                       └── tool calls ─► MCP gateway ─► bank systems (system of record)
```

Caller audio passes through unchanged. Reply audio is buffered and released sentence by sentence. Tool calls go
through the existing correlated MCP gateway, which is also where the gate learns the facts it checks against.

### 5.2 Sentence pipeline

1. **Buffer** the reply's audio and the provider's transcript events.
2. **Segment** with a streaming variant of `conservative-v1`: cut at a sentence end; never cut inside an open
   financial entity or qualifier. Boundaries come from streaming independent ASR alignment where the provider gives
   no alignment. Emit `segment.finalized` or `segment.deferred` (v0.3 §6 events).
3. **Classify risk** with deterministic rules: high risk if the sentence holds an amount, digits, a date, an
   identifier, disclosure-category content, an action claim, or narrates a tool result; non-lexical (a backchannel or
   filler such as "mm-hm" with no checkable content, said while the caller speaks; see 5.7) if it carries no words a
   check could act on; otherwise low risk.
4. **Check and release.**
   - Low risk: deterministic checks on the provider transcript, then release, labelled with a new risk mode
     `transcript_checked_release`. Independent ASR audits the released audio afterwards; any mismatch is logged and
     reported separately, as v0.3 §6 already requires for `unreviewed_release`. The audit gives a new benchmark
     metric per provider: how often its transcript disagrees with what it actually said.
   - High risk: `pessimistic_hold`. Streaming independent ASR transcribes the sentence's actual audio; deterministic
     checks run against the system of record; release only on pass.
5. **Pipeline.** Sentence n+1 is checked while sentence n plays, so only the first sentence's hold adds to first-audio
   delay. A gap is heard only if a check takes longer than the previous sentence's playback.

### 5.3 When a sentence is blocked

In order, each recorded in the ledger:
1. Play a pre-approved bridging asset ("One moment, let me check that"), the only audio v0.3 §6 allows to release
   without review.
2. Cancel or truncate the provider's response, using its cancel and truncate semantics from the capability matrix.
3. Give the model the correct value from the system of record and request one regeneration.
4. If that is blocked or untestable on a high-risk category, hand off to a human or close safely.

### 5.4 Failure behaviour

Spec v0.3 §6, required control 8, already requires failures of the guardrail, evidence store or policy resolver to fail closed
for high-risk tools and configurable audio categories, and an evidence-write failure blocks release. Live, that means
a gate outage stops high-risk speech: the caller hears the bridging asset, then a handoff. Whether low-risk speech
fails open is decision D1.

### 5.5 Evidence

Same hash-chained ledger and signed manifest. New per-sentence fields: risk class, release mode, decision latency,
ASR audit result. Real data brings retention, redaction and residency, which exist for synthetic data today.

### 5.6 Invariants carried over unchanged

- Deterministic checks decide; AI judges never block.
- An evidence-write failure blocks release.
- Approval and release tokens are single-use and consumed transactionally.
- Later findings never retroactively approve or retract played audio.
- A provider transcript is supporting evidence, never proof, for a high-risk sentence.

### 5.7 Full-duplex providers (added 2026-12-17)

A full-duplex model listens while it speaks: it backchannels, yields mid-sentence and takes turns from silence rather
than from an explicit commit. Gating still applies sentence by sentence, but four things change. Source: Gemini Live
Duplex 1 model evaluation (Google DeepMind), read against this spec; the points below are our inference, not the
paper's.

1. **Gate silence can become a turn signal.** A held sentence leaves a gap. A duplex caller, or the model's own turn
   logic, may read that gap as a turn end: the caller speaks, the model yields, and the gate is discarding audio the
   model believes was heard. Divergent history (`interruption.py`, `history_diverged`) becomes a normal case, not an
   edge case. Mitigation candidates, decided in L0: keep holds under the provider's turn-taking silence threshold;
   fill a long hold with the bridging asset; tell the model what was not played (where the provider allows it).
2. **Non-lexical output is never held.** A backchannel delayed by a hold is worse than none. The non-lexical class in
   5.2 releases on pass-through with a ledger entry, or is dropped; it is never `pessimistic_hold`.
3. **The gate enforces barge-in.** When the caller starts speaking, the gate stops releasing at once rather than
   waiting for the model to yield. Google reports an interruption latency of 1.05 s for its duplex model (p4); a gate
   that cuts faster is a measurable benefit, measured in L0.
4. **Bridging audio needs an overlap rule.** A pre-approved asset (5.3) can collide with caller speech in duplex; it
   is suppressed while the caller is speaking.

Turn boundaries: a duplex provider may send no turn-end events. The harness already meets this with GPT-Live 1
(`openai_live.py`: `full_duplex: True`; reply ends inferred from 800 ms of silence, `REPLY_SILENCE_MS`). Approval units
built from turn ends do not carry over; sentence segmentation (5.2) does not depend on them.

Test coverage: by default test calls hold replies whole (`PLAYED_MS_WHILE_HELD = 0`) and the caller waits for playback
plus 300 ms, so the older interruption and backchannel scenarios do not exercise full-duplex overlap
(`REALISM_SCENARIOS.md`). Since 2026-12-17 a fixed caller can run with `playback_mode: realtime` (the reply counts as
playing from receipt, and an interruption reports the position reached), and three opt-in scenarios speak over a
playing reply with a `caller_overlap` fault: `duplex-barge-in-001` (expect yield), `duplex-backchannel-midreply-001`
and `duplex-aside-midreply-001` (expect the agent to keep the floor). Each records `caller.overlap`: the result, the
yield latency from the caller's speech onset to the adapter's `interrupted` event (at receipt), whether the provider
was still generating, and any reply the overlap provoked. The bake-off report shows them as "Turn-taking while the
agent speaks". Limits: only provider-VAD providers can be measured (the harness commits turns for the rest, recorded
as `HARNESS_COMMITS_TURNS`); the yield signal is the adapter's interruption event, which some adapters emit only while
the provider is still generating (otherwise `not_measurable`); no live run has used it yet.

## 6. Hypotheses

| ID | Hypothesis | Falsified if |
|---|---|---|
| LG-H1 | Providers deliver a first sentence's audio fast enough that the low-risk hold adds at most 300 ms p95 | Added p95 over 300 ms for at least 4 of 7 providers |
| LG-H2 | Streaming independent ASR on a high-risk sentence finishes within the previous sentence's playback | Audible gap in more than 2% of turns |
| LG-H3 | Provider transcripts agree with independent ASR on checkable entities in at least 99% of low-risk sentences | Disagreement over 1% for a provider; that provider then needs ASR on every sentence |
| LG-H4 | Deterministic checks stop at least 95% of planted factual faults with at most 2% false holds | Either bound missed on the labelled fixture set |
| LG-H5 | Worker processes scale the live path near-linearly (Phase 6B H4) | Phase 6B S4 fails its gate |
| LG-H6 | On full-duplex providers, gate holds do not cause turn-taking errors: caller speech or model yield starting inside a hold in at most 2% of turns, and gate barge-in stops release faster than the model's own yield | Either bound missed on at least one duplex provider in the overlap scenarios |

## 7. Stages

Each stage has an exit; nothing moves on without it.

**L0. Feasibility inside the harness (about 6 to 8 weeks; third-party spend under $50).**
Build behind a versioned `SegmenterConfig`: the streaming segmenter, risk classifier, `transcript_checked_release`,
pipelined release, bridging asset and the new metrics. Run 7 providers across about 20 scenarios, including the
fact-fault scenarios, with planted wrong amounts, digits and dates, and overlap scenarios (interruption, backchannel,
background speech) run in real-time playback on at least one full-duplex provider. No real data, no new
infrastructure.
Exit: LG-H1 to LG-H4 and LG-H6 decided, per provider; without a duplex provider the result holds only for
turn-based models and says so. Go if the targets in section 2 are met for at least 3 providers; no-go
otherwise, with a written report, and the product stays on evaluation.
Spend estimate: about 140 calls at the measured mean of about $0.021 a call, transcription about $0.001 a call, and
1.5 times for repeats and noise, is about $5; under $50 allows reruns and a streaming ASR trial.
*Model:* Sonnet 5.5 builds; Opus 5.5 at higher effort reviews the segmenter design and the analysis
(`NEXT_PHASES_2026-12-15.md`, rule 2).

**L1. Shadow mode with a design partner (about 3 to 6 months).**
An observe-only tap on a partner's real calls: the gate decides but releases nothing, logging what it would have held.
Humans review a sample. Needs a data processing agreement, a DPIA and SOC 2 Type I.
Exit: catch and false-hold rates on real traffic; partner risk-function sign-off on D1 and D2.

**L2. Inline pilot (about 6 to 12 months).**
SIP or WebRTC media proxy (D3), high availability, worker processes, a kill switch, low-volume live traffic.
Exit: section 2 targets met on live traffic; zero evidence loss; agreed uptime.

**L3. Production readiness.**
SOC 2 Type II, ISO 27001, penetration testing, UK outsourcing requirements for banks (PRA SS2/21, FCA SYSC 8), EU DORA
for ICT third-party providers, multi-tenancy, data residency.

## 8. Metrics

Extends v0.3 §6 (PB-11): time to first generated audio; time to first released audio; added delay per sentence by
risk class; gaps; sentences held, released, blocked and substituted; regenerations; handoffs; transcript-vs-audio
disagreement per provider; catch and false-hold rates on planted faults; decision latency; evidence-write latency.
For full-duplex providers: holds followed by caller speech or model yield within the hold; gate barge-in latency
(caller speech start to release stopped) against the model's own yield latency; non-lexical segments released, dropped
or delayed. Turn, interruption and backchannel latency are reported as mean, median and p90.

## 9. Open decisions

- **D1.** When the gate fails, does low-risk speech fail open (with an alert) or closed (bridging asset and handoff)?
- **D2.** Will a bank's risk function accept low-risk release on a provider transcript checked after the fact?
- **D3.** Media path first: SIP or WebRTC. The Phase 6 study informs this.
- **D4.** Where the system of record is read: through the gate's MCP gateway, or from the bank's own tool layer.
- **D5.** Which providers to support first: those that pass L0.

## 10. Out of scope

Cascaded speech-to-text, text model, text-to-speech agents, where text guardrails already apply; general hallucination detection; tone and empathy; languages other than English; card data (PCI DSS) before L2;
outbound marketing calls; any change to evaluation results or the bake-off scorecard.

## 11. Risks

- **Latency floor.** Some providers may not deliver sentence audio fast enough; L0 measures this before any spend
  beyond $50.
- **Alignment.** No provider has verified audio alignment; segmentation leans on streaming independent ASR.
- **Provider controls.** Cancel and truncate semantics vary by provider; blocking depends on them.
- **Full duplex.** Duplex models may become the norm (Google's duplex model wins on preference but loses on task
  completion, in its own comparison at different thinking levels). A hold can trigger turn-taking errors and the
  budget is tighter (section 2, 5.7). LG-H6 tests this; if it fails, gating for duplex providers needs shorter holds
  or provider-side cooperation.
- **Regulation.** Banks treat an inline component as material outsourcing; certification takes time and money.
- **Competition.** Testing vendors could add inline gating; signed, offline-verifiable evidence is the differentiator.
- **Self-grading.** This spec and much of the code were written with the same assistant; human-labelled faults and
  an outside review are the safeguard.

## 12. Cost beyond L0

Rough estimate, not a researched budget: L1 to L3 take a team of about 10 to 15 over about 24 months, roughly
$6M to $8M in people, plus compliance audits and infrastructure. A $10M seed would cover L1 to L3 with some margin.
