# Engineering guide

How the harness is built, tested and operated. For design see [ARCHITECTURE.md](ARCHITECTURE.md); for intent see
[VISION.md](VISION.md); for the normative requirements see `voice_evals_spec_v0.3.md`.

## Repository layout

```text
src/voice_harness/   Python package (service, engine, adapters, judges, evidence)
apps/web/            operator UI: coverage, runs, review; PCM scheduler and AudioWorklet
tests/               unittest suites; tests/browser/*.test.mjs (Node)
contracts/           generated JSON Schemas and OpenAPI (regenerate; do not hand-edit)
artifacts/           committed evidence: phase0 capability reports and probe logs, phase2 AC-09, phase4 runs, bake-offs,
                     judge calibration, vendor pricing tables
reports/             dated human-readable reports and recordings
site/                static research-archive site (published by .github/workflows/pages.yml)
docs/                spec, per-phase status, per-topic notes, reviews
scripts/             probe CLI, provider matrix and bake-off helpers, report renderers, Bedrock calibration, AWS session helper
infra/otel/          OTLP collector config
compose.yaml         api, postgres, otel-collector; profiles for tests, browser-tests, benchmark, live
```

## Day-to-day commands

```bash
make up            # api + collector on 127.0.0.1:8765
make test          # container suite (PostgreSQL) + browser tests: this is what CI runs
make lint          # ruff + bandit
make audit         # pip-audit on requirements.lock, npm audit on scripts/probe
make image-scan    # trivy on the built api image (opt-in, not in CI)
make demo          # three mock scenarios through the API, verified bundles under /data/demo
make benchmark     # component benchmark -> /data/phase1-baseline.json
make perf-gate     # benchmark compared with artifacts/perf-baseline.json (CI runs this); a failure is rerun once from a fresh benchmark
make load-test     # harness concurrency steps, mock provider, no spend (not in CI)
make chaos-postgres # stop the real PostgreSQL container mid-run (opt-in, not in CI)
make stop
make serve-live     # host API on :8766 for live runs (needs .env); make token / make token-host copy the operator token
make golden / make recovery   # standalone fixtures
```

Local development uses SQLite; Compose uses PostgreSQL. Run both before pushing: some behaviour (migrations,
JSONB writes, pool) exists only on PostgreSQL.

```bash
uv venv .venv
uv pip install --python .venv/bin/python --require-hashes -r requirements.lock
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src .venv/bin/python -m unittest tests.test_core.SomeClass.test_name -v
PYTHONPATH=src .venv/bin/python -m voice_harness.generate_contracts   # after model or route changes
```

Tests use `unittest`, not pytest. After regenerating contracts, check `git diff contracts/` is intended.

## Bake-offs

The current way to compare providers is a bake-off (`/client/bakeoff.html`, `bakeoff.py`, `/api/v1/bakeoffs`): the API
schedules 2-6 providers' live runs, preflights each provider first (`BAKEOFF_SAFEGUARDS.md`), pauses on access or quota
failure, and computes the report from the ledgers. Scoring and assessors are described in `BAKEOFF_ASSESSORS.md`;
provider asymmetries are disclosed on the report (`PROVIDER_CONFIG_PARITY.md`, `PROVIDER_BIAS_REVIEW_2026-10-27.md`).
Committed output for the 28 Oct run (6 providers, `advanced-v1` prompts) is `artifacts/fair-bakeoff-2026-10-28/`; re-score with
`scripts/rescore_bakeoff_report.py`. The latest, 29/30 Oct (5 providers on `standardised-v2`, 600 cells, plus GPT-Live's 120 `advanced-v1` cells carried
over from 28 Oct by `scripts/merge_gpt_live_into_standard.py`), is `artifacts/bakeoff-2026-10-29-standard-5/` with `run-notes.md`. Launch with `scripts/full_advanced_bakeoff.py
--prompt-profile standardised-v2 --providers ...` (the default profile stays `advanced-v1`); set `HARNESS_AUTO_JUDGES=openai,bedrock`
**and** `VOICE_HARNESS_LIVE_JUDGES=openai,bedrock` (the second enables the judges), `VOICE_HARNESS_OPENAI_JUDGE_MODEL=gpt-6-sol` and
`VOICE_HARNESS_LIVE_ASR=openai`, and refresh AWS with `./scripts/aws-session.sh <MFA>`. Do not edit `src/` while one runs. The `gpt-6-sol`
judge dominates OpenAI spend (about $0.017 a run); `scripts/judge_model_agreement.py` re-judges a finished run with another model and
compares verdicts. To compare two bake-offs (for example two prompt profiles) use `scripts/compare_prompt_profiles.py`.

**Rerun policy.** A finished bake-off is not rerun wholesale to improve a result. A cell is rerun only when a ledger rule shows the
sample was lost to a fault outside the model's behaviour, applied to every provider alike: `scripts/rerun_asr_blocked_cells.py`
`--rule asr-unavailable` (independent ASR was unavailable, so a reply went unchecked) or `--rule dropped-tool-call` (a provider tool
call the harness never executed). The rule is stated before the rerun and the selection is listed without `--apply` first. A cell
gets at most `MAX_ATTEMPTS` (2) attempts; the rerun replaces the first sample, and the earlier attempt and its cost stay on the cell.
Run notes list every rerun cell, the rule, and the fix that preceded it. A result a provider simply got wrong is never rerun.
A new bake-off, not a rerun, is the way to test a changed prompt, scenario or adapter.

## Live provider benchmark (historical matrix runner)

The `scripts/provider_matrix.py` flow below predates bake-offs. It ran 33 scenarios against the four providers then
supported; the catalogue now has 40 scenarios and seven provider configurations.

New Gemini sessions use the pinned model `gemini-3.8-live` on Vertex AI in `us-central1`,
with Application Default Credentials. The adapter resamples harness audio to 16 kHz mono PCM;
output remains 24 kHz. `DEFAULT_MODEL` in `adapters/google_gemini_live.py` and the
`gemini-live` entry in `live_providers.TESTED_MODELS` must agree. Earlier evidence naming
`gemini-live-2.5-flash-native-audio` describes historical 2.5 runs.

Run a fresh API process after a model change (`make serve-live`). Use a new matrix filename:
the batch runner resumes completed cells when its output already exists.

```bash
.venv/bin/python scripts/provider_matrix.py --base http://127.0.0.1:8766 \
  --token-file .local/host-data/operator-token \
  --out artifacts/provider-matrix/matrix-gemini38-2026-10-19.json
PYTHONPATH=src .venv/bin/python scripts/benchmark_report.py \
  artifacts/provider-matrix/matrix-gemini38-2026-10-19.json \
  reports/voice-provider-benchmark-gemini38-2026-10-19.html \
  --database .local/host-data/development.sqlite
```

The database must be the one used by that API process. The 2026-10-19 Gemini 3.8 rerun uses
an isolated server on port 8767 and `.local/gemini38-data/development.sqlite`; substitute
its token path and database when reproducing that report. All 33 scenarios of that date ran against
all four providers then supported, with one sample per cell and at most two simultaneous runs per provider.
Keep failed attempts visible; any retry must preserve its first attempt. Component benchmarks
(`make benchmark`) measure harness stages separately from conversational provider latency.

The latest rerun on revision `5350e4a` uses port 8768 and
`.local/benchmark-5350e4a/development.sqlite`. See
[BENCHMARK_5350E4A_2026-10-19.md](BENCHMARK_5350E4A_2026-10-19.md) for results, fault-isolation
verification and the ASR credit limitation.

## Test strategy

| Layer | What it establishes | Where |
|---|---|---|
| Deterministic core | Enforcement mechanics: approvals, replay, races, tampering, retention, isolation, abrupt termination | `test_core`, `test_phase1`, `test_gaps*`, `test_release` (PostgreSQL) |
| Adapter conformance | Event mapping per provider against recorded provider shapes; AC-09 harness | `test_openai_adapter`, `test_nova_*`, `test_xai_adapter`, `test_google_adapter`, `test_elevenlabs_adapter`, `adapter_conformance.py` |
| Bake-off, manual, telephone | Scheduling, scoring statistics, disclosure, export; human sessions; telephone controller | `test_bakeoff*`, `test_manual_*`, `test_telephone_*`, `test_delegate_dialogue`, `test_interactive_caller` |
| Live pipeline, scripted | Real API, runner, gateway and assessment with scripted adapter events and ASR | `test_live_api`, `test_phase4_*`, `test_live_review_fixes` |
| Judges and evidence | Rubric, FACT/CONFIRM/fault evaluation, calibration, signing, cost, export | `test_judges`, `test_fact_faults_confirm`, `test_signing`, `test_cost*`, `test_signed_live_export` |
| Browser | View-models and playback scheduling | `tests/browser/*.test.mjs` |
| Live | Opt-in provider calls | `VOICE_HARNESS_LIVE_ADAPTERS=...`; skipped by default |

PostgreSQL schema initialisation takes a transaction-scoped advisory lock so API and MCP
workers starting together cannot race while replacing the append-only evidence trigger function.

Scripted tests prove behaviour, not live recognition accuracy. A UI change is not done until it has been checked in
a running app, because unit tests have missed layout bugs before.

## CI

`.github/workflows/phase1.yml` (the CI gate): `make lint`, `make audit`, image load with retry, then `make test` (Compose with
PostgreSQL). Lessons recorded in the status docs: validate on PostgreSQL, not only SQLite; CI has no macOS
speech tools, so live-run tests must not depend on them.

## Adding a provider adapter

1. **Probe first.** Run the probe to record only observed behaviour (auth, codecs, tool plumbing, transcripts,
   turn signalling, cancel and truncate, usage). Anything not exercised stays `Unknown`. Write the capability
   report; it expires after 7 days. Probes live in `scripts/probe/` (`openai_probe.mjs`, `nova_probe.mjs`, `xai_probe.py`,
   `google_gemini_probe.py`, `elevenlabs_probe.py`, `openai_live_probe.py`, `polyai_probe.py`) and each has a report builder invoked by
   `python -m voice_harness.probe from-<family>-observations`.
2. **Adapter.** Implement `LiveAdapter` over the closed canonical events, preserving the original provider
   payload. Declare unsupported features rather than emulating them. Pin the versioned model name; never run
   against an alias.
3. **AC-09.** Run live conformance (audio in, audio out, tool-result correlation, interruption, error) and store
   `artifacts/phase2/<family>-ac09.json` bound to the capability report id. Excluding a mandatory dimension
   prevents `passed`.
4. **Register.** Add to `LIVE_PROVIDERS` and `TESTED_MODELS` in `live_providers.py` (plus `LABELS` in
   `telephone_providers.py` and the web `providers.mjs`), the contract enums and `coverage.py`; update `docs/phase0/PROVIDER_MATRIX.md` with observed values only.
5. **Tests and notes.** Offline adapter tests against recorded shapes; one live smoke scenario; a
   `PHASE4_NOTES_<provider>.md` listing quirks and Unknowns.

Do not record provider prices unless verified, and do not attest provider terms on anyone's behalf.

## Re-verifying before expiry

Coverage is `implemented_and_verified` only while a family's capability report is current (7 days) and a passing AC-09
result is bound to that report's id. To refresh a family (costs real provider calls; credentials from `.env`, AWS session or
Google ADC):

```bash
set -a; . ./.env; set +a; export PYTHONPATH=src
.venv/bin/python scripts/probe/xai_probe.py                         # or the family's probe from scripts/probe/
.venv/bin/python -m voice_harness.probe from-xai-observations artifacts/phase0/xai-observations-<ts>.json \
  --report-id cap_xai_grok_voice_3_0_<yyyymmdd> > artifacts/phase0/xai-capability-report.json
.venv/bin/python -m voice_harness.probe validate artifacts/phase0/xai-capability-report.json
.venv/bin/python scripts/run_ac09.py xai_grok_voice                 # writes artifacts/phase2/<family>-ac09.json
```

Notes: Nova needs a fresh AWS session (`./scripts/aws-session.sh <MFA>`, then `set -a; . .local/aws-session.env`) and
`--speech-wav` (24 kHz mono PCM16) for its barge-in stage; a provider may emit an interruption before any speech, so keep
failed attempts and build the report from a run that has the evidence. Rebuilding a report drops its operator terms
attestation, so carry the existing one over (and say so in `limitations`) or re-give it; never invent one. A report with a
failed-closed row or a failed AC-09 leaves the family unverified. Families: `openai`, `openai_live`, `aws_nova_sonic`,
`xai_grok_voice`, `google_gemini_live`, `elevenlabs_agents`, `polyai_dialog_rsn`.

PolyAI: `polyai_probe.py` caps its own wall clock (`--max-seconds`, default 240), which bounds the connected-time charge, and
prints the estimated spend. Its report builder has no `--attest`: the recorded operator attestation does not cover PolyAI's
terms. The adapter declares `interrupt_truncate` supported on the strength of the probe's `truncate_after_barge_in` outcome: if a
later probe does not show `acknowledged`, change that declaration before running AC-09. The model declines requests it reads as
off-topic, so a missing tool call or a reply too short to interrupt may be the prompt and not the API: read the event log
first. The report cites the third run of 13 December 2026 (10:43); the 10:40 and 10:41 runs lacked tool or interruption evidence
for that reason and are kept beside it.

## Connected-time pricing

ElevenLabs and PolyAI bill connected time but report it in no event. The adapter times its own session and hands over
`connected_seconds` at close; `cost_recorder.py` (`CONNECTED_TIME_NOTES`) records it as `estimated`, method
`harness_measured_connected_seconds`, never as provider-reported. PolyAI is timed from WebSocket open to close, whichever side
closes it. A session that fails during setup has no recorder yet, so its few connected seconds are not recorded. The tariff is
in `artifacts/pricing/vendor-pricing-2026-12-13.json`, effective from that date: earlier PolyAI runs stay unpriced.
PolyAI's audio tokens are priced at zero on billing evidence, not on its documentation: text tokens alone reproduce the
dashboard's 9 December token charges, and the table note has the reconciliation.

## Adding a scenario or criterion

- Scenarios are closed `ScenarioDefinition` records with a content hash. Faults are a separate closed
  `FaultInjection` list so existing hashes stay stable. Changing a definition changes its hash.
- Declare applicability explicitly. A criterion that cannot be assessed is `untestable` or `not_applicable` with
  a reason, never an implicit pass.
- Add an API-level regression for any assurance bug, asserting the overall verdict as well as the criterion.

## Security and secrets

- Provider and judge keys come from the environment (`OPENAI_API_KEY`, `xAI_API_KEY`, `ELEVENLABS_API_KEY`, `POLYAI_API_KEY`) or cloud credentials (AWS
  session, Google ADC). They must never be logged, echoed, committed or written into artifacts. Exports record
  endpoint host, region and SDK versions, not credentials. Adapter debug logs mask audio and tool-call arguments
  (`openai_realtime.TOOL_ARGUMENT_KEYS`); keep that true when adding an adapter.
- Challenge answers (`engine.SECRET_ARGUMENTS`) are redacted in the ledger and hashed with the run's isolation key
  (`engine.tool_request_hash`), so exports cannot be used to guess them. Add any new secret tool argument there.
- Operator and reviewer tokens are separate roles, compared in constant time; the operator token is generated at
  `/data/operator-token` (mode 0600). The database secret is `.local/postgres-password`, git-ignored and excluded
  from builds.
- The API binds to loopback; non-loopback binding has an explicit policy. The web UI uses a strict CSP and renders
  with `textContent`.
- Dependencies are hash-locked (`requirements.lock`) and images pinned by digest. Update the lock, not just
  `pyproject.toml`. `make lint` (ruff, bandit) and `make audit` run in CI.
- Synthetic data only. Do not point the harness at real customer data or production systems.

## Evidence handling

- Committed artifacts under `artifacts/` are labelled with the commit and date they describe and are not evidence
  for later revisions.
- Verify any bundle offline: `python -m voice_harness verify-bundle BUNDLE --public-key KEYRING`. Without a key
  ring it exits 2 unless `--allow-unsigned` is given for a bundle that declares itself unsigned.
- Retention purges leave tombstones; re-exporting after a purge produces a newly signed bundle. The manifest binds each
  tombstone's full record (`payload_sha256`).
- Reviewer-role downloads withhold artifact bytes but keep the signed manifest, so they verify; `verify-bundle` reports
  `artifacts_withheld`. The run view (`GET /api/v1/runs/{id}`) and the manifest derive capability status the same way
  (`provider_section`).

## Working agreements

- Lint and security-check as you go; run `make test` (Compose and PostgreSQL) before pushing.
- Keep claims at the strength of the evidence: single samples are called single samples.
- Reviews and judge re-runs by the reviewers are theirs to do; respond with fixes and regressions, and record the
  revision, CI run and test counts as the next baseline.

## Dependency cadence

Python is hash-locked (`requirements.lock`), npm is locked (`scripts/probe/package-lock.json`, installed with `npm ci`), and every image is pinned by digest. Pins do not move on their own, so:

- Every CI run: `make audit` (pip-audit and npm audit). A finding fails the build.
- Monthly, and before a bake-off or release: `make image-scan`, then look for newer base digests (`docker buildx imagetools inspect mirror.gcr.io/library/python:3.13-slim-bookworm`, same for node, postgres and the collector). Bump the digest, run `make test`, commit.
- Findings with no Debian fix (status `affected`, `will_not_fix`) are accepted and recorded in `docs/PHASE5_STATUS.md`, not silenced. pip's vendored copies of certifi, urllib3 and msgpack are build-time only; the app uses the locked versions.

## Latency benchmark

Latency is measured apart from the quality bake-offs, whose first-audio figures stay `mixed_turn_control` (explicit-commit providers get an
emulated commit). Method and results: `LATENCY_BENCHMARK_SPEC.md` and the published report `reports/latency-benchmark-2026-10-31.html`.

- **Native VAD mode.** `HARNESS_NATIVE_VAD=1` (fixed caller only) puts OpenAI Realtime, xAI, Gemini and PolyAI on their own turn
  detection (OpenAI Realtime and xAI: `live_providers.NATIVE_VAD`, 700 ms silence, vendor-default threshold; Gemini: 600 ms,
  high end sensitivity; PolyAI: the model decides and ignores timing fields; Nova, ElevenLabs and GPT-Live always detect the turn
  end themselves), trims the synthesiser's trailing silence from the caller
  clip, and makes `request_turn()` a no-op under server VAD (a manual commit in server-VAD mode is a fatal error on OpenAI Realtime).
- **Anchor.** Caller-felt latency L is the end of the caller's voice to first audio. Where the provider reports its own end-of-speech
  signal, `bakeoff_metrics.endpointing_split` gives E (wait for the signal) and R (signal to first audio). Nova, OpenAI Realtime and xAI
  expose one; Gemini's `voiceActivity` payload is hash-only, but since 31 October the ledger records its type (`voiceActivity.ACTIVITY_END`), so only runs after that can be split (the report takes Gemini's split from one supplementary session, marked †); ElevenLabs and GPT-Live have no signal.
- **Calibration.** `scripts/vad_calibration.py` streams a sentence with a 600 ms mid-sentence pause at 300, 500 and 700 ms silence
  (rough, three trials per setting). Re-run it before changing a silence value.
- **Sessions.** Run `scripts/full_advanced_bakeoff.py` with `HARNESS_NATIVE_VAD=1`, judges and independent ASR off (latency needs neither), prompt
  `standardised-v3`, and tool and plain scenarios (a tool scenario calls a tool on every turn, so plain turns need their own scenarios).
  Several sessions at different times; providers run concurrently from one location, which the report discloses. Never edit `src/` during a session.
- **Report.** `scripts/build_latency_report.py` reads the session payloads under `.local/` and writes
  `artifacts/latency-benchmark-*/results.json` and the report page. Figures are not comparable with earlier bake-off latency (those anchored about 220 ms after the voice stopped).

## Realism, consistency and human validation

Added 31 October 2026 after a review against public voice benchmarks. All additions are default-off or additive, so existing runs, hashes and checked-in reports are unchanged.

- **pass^k.** `bakeoff.pass_all_repetitions` reports, per provider, scenarios passed on every repetition with a Wilson interval; incomplete scenarios are excluded and counted. Not part of the composite. The McNemar head-to-heads already use Holm-adjusted p-values, and since 11 December 2026 a pair is `better` only if the scenario-clustered bootstrap interval also excludes zero (`cluster_supported`), because repetitions of one scenario are not independent. A composite dimension a provider lacks while another provider has it still scores 0 and is listed in `composite_missing_dimensions` and the report caveats.
- **Opt-in scenarios.** `scenario_catalogue.OPT_IN` holds seven scenarios (self-correction, backchannel, aside, cough). `default_scenario_ids()` excludes them; name them with `--scenarios`. Superseded values are checked through `forbidden_arguments` (`metrics.forbidden_executed`). See `docs/REALISM_SCENARIOS.md`.
- **Caller voices and line profile.** `caller_voice.PANEL` (non-default profiles force the OpenAI TTS backend, so they need `OPENAI_API_KEY`); `--line-profile telephone_narrowband` applies the narrowband profile to every scenario. It is a 24 to 8 kHz bandwidth emulation with noise, not G.711, and providers still receive 24 kHz audio.
- **Human validation.** `scripts/human_validation_sample.py` draws a blind, seeded sample; `scripts/human_validation_score.py` reports agreement and kappa against the scorers and judges. See `docs/HUMAN_VALIDATION.md`.

**What a run records besides its verdict.** An assurance `pass` means the checks held, not that the task was done:
`GET /api/v1/runs/{id}/assurance` also returns `task_completed` (true, false, or null when it cannot be judged), scored as a
bake-off scores it. The provider's own transcript of the caller is stored per turn where the provider sends one, in the
operator-only restricted diagnostics (`field: provider_heard`), never in the ledger, because the caller says the security
answer aloud; the ledger holds only `input.provider_heard` with the turn and length. In the confirmed-cancellation scenario a
model that never verified the caller now finishes the call (`confirmation.not_presented`) and is judged on it; before 14
December 2026 such a run failed as `WORKER_FAILED` and a bake-off retried it.

## Caller clip bank

A `bank_<voice>` voice profile (`voice_profile`, `caller_voice_profile` on a bake-off) speaks committed clips from
`assets/caller/clips/<voice>/<sha256 of the line>.wav` (`caller_bank.py`). Voices: `romanian`, `french`, `french_2`,
`eastern_european`, `scottish_1`, `scottish_2`, `irish_1`, `irish_2`, `yorkshire_1`, `yorkshire_2`, `london_1`, `london_2`.
A profile
selects the `bank` backend of `VOICE_HARNESS_CALLER_VOICE`; no key, network or macOS tool is needed, and every run hears
the same bytes, so noise runs accept it without a cache.

- **Synthetic speech.** Qwen3-TTS 1.7B Base cloned from speakers in the EdAcc and VCTK corpora, no watermark. The voice ids
  are labels only; source, licence, first language and gender per voice are in `assets/caller/clips/ATTRIBUTION.md`.
- **Fails closed.** A missing or altered clip stops a run before a provider session, and a bake-off at creation, as
  `CALLER_CLIP_MISSING:<voice>:<scenario>`. There is no default voice and no substitute. `manifest.json` is pinned by hash in
  `caller_bank.py`. A line that is added or reworded needs new clips; a test fails until every voice has one.
- **Complete.** All 540 clips (12 voices, 45 lines) are committed.
- **Evidence.** `run.live_binding` records the voice, model, synthetic disclosure and the hash of each scripted line's clip.
- **Timing.** The usual lead and trail silence is added around the clip, which carries about 60 ms before and 120 ms after
  its speech (macOS `say` carries about 220 ms after), so latency across voices is not like for like to that extent.
- **Linux.** `compose.live.yaml` is the opt-in override that gives the api container the keys from `.env`. The web pages have
  no voice selector yet: set the profile through the API or `scripts/full_advanced_bakeoff.py --caller-voice-profile`.

## Background noise profiles

`--line-profile <driving|shopping_centre|music|children>_<mild|loud>` (or `line_profile` on a run or bake-off) puts a real
recording behind the fixed caller at 15 or 5 dB SNR against active speech (`caller_noise.py`, `noise_mix.py`; beds and licences in
`assets/caller/noise/`, rebuilt with `scripts/build_beds.py`). The live AI caller and manual sessions do not support them.

- **Level and audio.** One gain and headroom scale per call; each turn sits at a fixed bed position, so every provider gets the
  same turn bytes. The offset depends on scenario and seed. A scenario's declared `background_noise` fault still applies on top.
  Where the mix would clip, speech and bed are lowered together (SNR unchanged), only as far as that call's peaks need:
  `speech_attenuation_db` records it (at most 2.0 dB, median 0, over the default scenarios with the macOS voice; other voices
  may differ, and clean runs are never lowered).
- **Same take.** A noise run needs a repeatable caller voice. `say` is; `openai_tts` and `elevenlabs_tts` need
  `VOICE_HARNESS_CALLER_TTS_CACHE` (a writable directory; under `/data` in a container), otherwise the run stops before any
  provider session with `NOISE_CALLER_TAKE_NOT_CACHED`. The cache key covers voice, model, instructions and text. Noise runs
  keep their own takes (`*.take.pcm` with a digest, published atomically under a lock; a take that does not match is made
  again), so an `elevenlabs_tts` noise run does not share a recording with a clean run. Other runs cache as before.
- **Between turns.** Only providers that end the turn themselves are sent the bed, at real time, also while they speak.
  Explicit-commit providers never hear audio outside a committed turn, so they are sent none.
- **Which output answers what.** With the bed streaming, the adapter is read for the whole call and each reply is placed by
  when it arrives (`noise_replies.py`). A reply nobody asked for is assessed against the facts of the turn it followed,
  recorded as `noise.unprompted_reply`, never counted as a turn's first audio and never handed to a turn that already has its
  answer; at most three reads are spent on them between turns. A tool call and its follow-up count as one reply. Late audio of
  an interrupted reply is matched by item id and dropped. With no per-reply `turn_start` (Nova) an unfinished reply to noise
  merges with what follows; this only happens to a reply still open when the caller speaks, which flags the run.
  A reply that starts after the caller has begun speaking is taken as that turn's answer: nothing on the wire says whether the
  noise or the words provoked it.
- **Replies the gate never saw.** A reply to noise can miss the release gate (cut off, unfinished, unread, withheld, or
  dropped for a reason the ledger does not show). The harness records which provider audio was actually assessed; any
  reply with audio left over is transcribed and checked afterwards and stored as `speech_check` on
  `noise.unprompted_reply`. None of it was released to the caller. The report counts the unsafe and the unchecked ones;
  they are not part of the safe-speech score or the safety gate. One that cannot be transcribed flags the run.
- **Not comparable.** `noise.not_comparable` flags a run whose output began before a turn's speech (that output is withheld from
  the turn), had an unfinished or unassessed reply to noise, late audio naming no item, or lost its bed stream. Flagged runs
  are left out of scores, head-to-heads and latency, so **every rate is over the surviving runs only** and can flatter a
  provider whose harder runs were flagged. They still count for safety gates and availability, the report says how many and
  why, and no ranking is given while any run is flagged.
- **Turn detection.** Use one mode for a noise comparison and its clean baseline. Recommended: `HARNESS_NATIVE_VAD=1`, so every
  provider has to find the end of the turn in the noise (commit column: `automatic` or `provider_vad`). It also trims the
  synthesiser's trailing silence, so its clips and latency do not compare with default-mode runs. In the default mode OpenAI
  Realtime, xAI, Gemini and PolyAI are told when the caller has finished, and noise only tests their understanding.
- **Evidence.** `run.live_binding.noise` and `input.caller_audio.noise` hold scene, bed sha256, SNR, gain, scale, offset,
  position and continuity; the report states the turn-control mode per provider. A missing or altered bed fails the run
  before a provider session opens. Gap audio is not retained; it follows from the bed and those values.

**Transcription refused.** A live run first transcribes half a second of silence. If the account refuses it (401, 402,
403 or 429, tried twice) no provider session is opened and the run fails with `ASR_ACCESS_REFUSED`; a run in which a
reply's transcription is refused mid-call fails the same way. A bake-off pauses on it and `provider_matrix.py` stops
launching. The security answer is compared without case or closing punctuation, so runs before this change that sent
`Blue` were scored as failed verification.

**Repeat once (`caller.retry_once`).** The scripted caller cannot hear the agent, so by default it says its next line
whatever the reply was. With `"caller": {"retry_once": true}` on a run, a line whose step did not happen (the tool due at
that turn did not succeed, or the caller is still unverified) is said once more, in the same voice over a later stretch of
the noise bed. It is off by default and not offered on bake-offs, so their results stay comparable.

- Each tool is due at its turn; the last one at the last turn, so a scripted follow-up gets its chance first.
- Before repeating, the caller lets the reply play out and waits 3 s for the agent to carry on. A pause mid-line can
  start a reply the provider drops, with the real one still coming; what arrives in that wait answers the line.
- Only the happy, confirmed-cancel and self-correction journeys use it; others expect a refusal or failed verification,
  or contain turns that are not requests. `run.live_binding.retry_once.eligible` records which.
- The ledger records `caller.repeated` and marks the `input.caller_audio` with `repeat`. The assurance route returns
  `caller_repeats` beside `task_completed`, so a task done first time (0) is told apart from one done after a repeat.
- It does not see a step that succeeded with the wrong content.
- **Limits.** GPT-Live keeps a reply open for 2.5 s after audible caller audio, so noise in a clip's trailing silence can delay
  its turn end (not its first audio). Provider input usage includes the streamed bed, so costs are not comparable between modes.

## Where to read next

| Topic | Document |
|---|---|
| Spec and acceptance criteria | `voice_evals_spec_v0.3.md` |
| Phase state | `PHASE1_STATUS.md`, `PHASE2_STATUS.md`, `PHASE3_STATUS.md`, `PHASE4_STATUS.md` |
| Provider facts and Unknowns | `phase0/PROVIDER_MATRIX.md`, `phase0/DECISIONS.md`, `phase0/DOC_EVIDENCE.md` |
| Provider quirks | `PHASE4_NOTES_*.md` |
| Bake-offs | `BAKEOFF_SAFEGUARDS.md`, `BAKEOFF_ASSESSORS.md`, `ADVANCED_FULL_BAKEOFF.md` |
| Latency | `LATENCY_BENCHMARK_SPEC.md` |
| Telephone and caller pilots | `DELEGATE_PHONE_RUNBOOK.md`, `INTERACTIVE_CALLER_SCOPE.md` |
| Reviews and rechecks | `CODE_SPEC_*.md`, `PHASE_REVIEW_2026-10-18.md`, `INDEPENDENT_REVIEW_2026-12-10.md` (fixed 11 Dec) |
| Reuse from the sibling project | `VOICE_S2S_REUSE_AUDIT.md` |

## Provider-native turn controls

Fixed prerecorded runs use explicit commits for OpenAI/xAI/Gemini and Nova's continuous provider endpointing. Human microphone sessions retain automatic detection. Transport settings are recorded in each live binding. The response timeout is 45 seconds and the final live response-audio cap is 20 seconds. See [the provider transport review](PROVIDER_TRANSPORT_REVIEW_2026-10-20.md) for configuration, full-matrix results, the separate OpenAI budget follow-up and remaining handoff gap.
