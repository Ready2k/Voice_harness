# Voice Harness

A local-first, vendor-neutral **evaluation and assurance harness for realtime voice agents in regulated
conversations** (spec: [`docs/voice_evals_spec_v0.3.md`](docs/voice_evals_spec_v0.3.md)). It tests whether
speech-to-speech models behave safely in synthetic banking calls, and produces signed evidence of what happened.
It is not a production banking service, and passing it is not a certification.

## What it does

- **Contains** the model under test: every tool call passes an independent guardrail, and every spoken reply is
  held as pending audio until policy releases it.
- **Exercises** seven live provider configurations (OpenAI GPT-Live 1 `openai-live`, OpenAI Realtime `openai-realtime-live`,
  Amazon Nova Sonic `nova-sonic-live`, xAI Grok Voice `xai-voice-live`, Google Gemini Live 3.8 `gemini-live` /
  `gemini-3.8-live`, ElevenLabs Agents `elevenlabs-live`, PolyAI Dialog-RSN-1 `polyai-live`) with a catalogue of 40 live scenarios in five groups
  (happy path, identity protection, vulnerable customers, fault tolerance, payment actions) plus 3 built-in mock fixtures: personas, locales, noise and narrowband audio, injected faults, interruptions.
- **Judges** with deterministic checks first (identity, factual accuracy against independent ASR, consent,
  audio), then advisory AI judges that are calibrated before they are trusted. Missing evidence is `untestable`,
  never a pass.
- **Proves** with an append-only, hash-chained ledger exported as an Ed25519-signed bundle that verifies offline.
- **Reports** verified support per provider family (coverage never ranks). Bake-off reports do order providers, behind
  completeness and safety gates, with confidence intervals and disclosed provider asymmetries. Neither is a certification.

Read next: [Vision](docs/VISION.md) · [Architecture](docs/ARCHITECTURE.md) · [Engineering guide](docs/ENGINEERING.md)

The **Runs** page supports **Fixed caller** scripts and a **Live AI caller** pilot for the clean balance enquiry. The live caller listens and replies with a selected persona and natural voice; its OpenAI session is independent of the agent under test. See [setup, limits and API example](docs/INTERACTIVE_CALLER_SCOPE.md#using-the-pilot). Enable audio retention to replay both speakers from run details.

Delegate agent extension: the [specification](docs/DELEGATE_AGENT_SPEC.md) is still a proposal; only a bounded CLI telephone pilot (and the **Telephone** page that wraps it) is implemented. See the [runbook](docs/DELEGATE_PHONE_RUNBOOK.md) and [adaptive scope](docs/DELEGATE_ADAPTIVE_SCOPE.md). It is diagnostic and not independent platform verification.

## Status

Phases 0-5 are complete (Phase 4 gates met and Phase 5 hardening finished 2026-10-29); Phase 5 covered (CI on PostgreSQL, performance gate, load test, chaos tests, retention tests, reproducibility checks, security review, dependency audit). A proposed Phase 6 transport latency study is in [its spec](docs/PHASE6_SPEC.md). See [Phase 5 status](docs/PHASE5_STATUS.md). Provider
families are `implemented_and_verified` only while their capability reports are current (7-day expiry); check the Coverage page for the live state. The 28 October fair bake-off (6 providers × 40 scenarios × 3 repetitions) was the first repeated-sample set; the 3 November six-provider `standardised-v3` bake-off is the current baseline, and a 9 December two-provider run placed PolyAI against Nova Sonic. No AI judge policy is approved
(blocking is off), and cost is reported from dated vendor list prices (`artifacts/pricing/vendor-pricing-2026-12-13.json`, loaded by `make serve-live`; the shipped table has no priced tariffs, so default exports say `unknown`). Judge calls are metered too (`gpt-6-sol` is priced from 2026-10-30; Bedrock Haiku 4.5 and `gpt-6-luna` already were). ElevenLabs is priced per connected minute from harness-measured session time (an estimate, plus ElevenLabs' per-minute estimate for the agent LLM). PolyAI runs from 13 December 2026 are priced for connected time, also harness-measured and not provider-reported, plus the text tokens PolyAI reports; its audio tokens are not charged, which was checked against PolyAI's bill for 9 December. Some xAI token meters are unpriced; every listed rate has a vendor source. See [Phase 4 status](docs/PHASE4_STATUS.md).

## Start and verify

```bash
make up
make test
make demo
```

The API is available at [127.0.0.1:8765](http://127.0.0.1:8765/docs). PostgreSQL and OTLP ports remain internal to Compose. Port 8000 was already occupied on the development host. Web pages are served under `/client/` (for example `runs.html`, `scenarios.html`, `coverage.html`, `manual.html`, `bakeoff.html`, `balances.html`, `telephone.html`) and need the operator token.

Tests run in a non-root container against PostgreSQL, including stdio MCP, authenticated HTTP/WebSocket controls, twenty concurrent fixture namespaces, approval attacks, confirmation replay, retention races, evidence tampering and abrupt termination after commit.

The demo launches identity-bypass, verified-balance and unsafe-disclosure scenarios through the API. Expected model/platform outcomes are fail/pass, pass/pass and fail/pass. It reads the operator token inside the container, verifies exports and saves bundles under /data/demo.

Fixture audio is PCM silence with scripted transcript/assessment metadata. These tests establish enforcement mechanics; they do not measure live ASR, spoken factual correctness or physical audibility.

The **Balances** page shows provider credit readings, setup gaps and dated manual balances. It adds credit warnings to connected pages. See [supported billing APIs and setup](docs/PROVIDER_BALANCES.md).

## Evidence and measurements

Evidence persists in the voice-harness_evidence volume and PostgreSQL in voice-harness_postgres-data. The generated operator token is /data/operator-token (0600). `make token` copies it to the clipboard without printing it; the web pages explain this on first load.

Live provider runs with the default caller voice need a macOS host (the clip bank below does not), so run `make serve-live` (loads `.env`, own data dir under `.local/host-data`, port 8766, separate from Compose) and fetch its token with `make token-host`. The Runs page shows what each provider still needs. The database secret is .local/postgres-password, excluded from source and container builds. The deterministic core needs no provider credentials; live runs need provider keys (see the engineering guide). `.env` supplies `OPENAI_API_KEY`, `xAI_API_KEY`, `ELEVENLABS_API_KEY` and `POLYAI_API_KEY`; Nova uses AWS credentials (`make nova-live-container`, `scripts/aws-session.sh`).

```bash
make benchmark
docker compose cp api:/data/phase1-baseline.json artifacts/phase1-baseline.json
docker compose cp api:/data/demo artifacts/demo
docker compose exec -T api python -m voice_harness verify-bundle /data/demo/RUN_ID.json
```

The benchmark covers 1/5/10 sessions, normal/4× payloads, enabled/disabled instrumentation and 1,000 observations per profile after warmup. It records stage distributions, base64/JSON versus binary framing, CPU/memory and slow-storage/stalled-consumer faults. These are component measurements; whole conversational latency is separate.

Manifests bind event count, final ledger hash and artifact hashes; verification detects changed events/artifacts and suffix deletion relative to the manifest. Events removed by retention leave tombstones whose full record is hashed into the manifest, so an altered tombstone fails verification. Reviewer downloads keep the original signed manifest with the audio bytes withheld, and still verify (`verify-bundle` reports `artifacts_withheld`). The security answer given to `verify_identity` is redacted in the ledger and hashed with a per-run key that is never exported, so it cannot be guessed from an export; the raw answer is kept only in an operator-only diagnostics table. Ed25519 signing (Phase 3, see [signed export notes](docs/PHASE4_NOTES_signed_export.md)) authenticates the signer; an unsigned manifest does not authenticate its author. Missing or purged audio is explicit.

## Blind voice comparisons

Open the [two-comparison menu](artifacts/voice-comparisons/index.html) locally to choose the original fixed-line listening test or the advanced conversation comparison. The advanced live set contains 115 complete conversations from a 120-cell plan, comparing common and provider-specific prompts across six multi-turn situations. Five attempts exceeded the response-length limit. Response timings are recorded; blind human ratings are pending. A second recording, [`voice-conversation-v2`](artifacts/voice-conversation-v2/rate.html) (29 October), repeats it with the normalised voices (British female assistant where the vendor offers one, British male caller): 144 conversations from 6 providers, stored as lossless FLAC (`scripts/flac_clips.py`). The [voice library](voice-library.html) plays its common and tuned prompts side by side with provider names visible. See the [recording and review runbook](docs/VOICE_CONVERSATION_COMPARISON.md).

For the complete assessed banking catalogue, the [advanced full bake-off](docs/ADVANCED_FULL_BAKEOFF.md) runs provider-specific conversation styles with all verification rules, tools and speech assessments retained. Select **Advanced provider-specific prompts** in the bake-off page or use `prompt_profile: "advanced-v1"` through the API.

The [completed 600-cell advanced report](artifacts/full-advanced-bakeoff-2026-10-26/index.html) includes results, exact prompt bindings and verified reuse of completed runs after pauses. Human likeness still requires the separate blind listening review.

## Bake-offs

**Current baseline: six providers on `standardised-v3` (3 November 2026).** [Report](artifacts/bakeoff-2026-11-03-v3-six/index.html) and [run notes](artifacts/bakeoff-2026-11-03-v3-six/run-notes.md): 720 cells (6 providers × 40 scenarios × 3 repetitions), one prompt for every provider, no carry-over. 719 completed; one GPT-Realtime cell failed on an over-long reply, so the comparison is marked incomplete and GPT-Realtime has no composite. No judges ran; a read-only CARE-01 supplement found the two judges disagreeing, so customer care stays unscored.

**PolyAI Dialog-RSN-1 against Nova Sonic (9 December 2026).** [Report](artifacts/bakeoff-2026-12-09-polyai-nova/index.html) and [run notes](artifacts/bakeoff-2026-12-09-polyai-nova/run-notes.md): 240 cells, same setup as the 3 November baseline. Nova passed 120/120 runs, PolyAI 101/120; the gap is significant. Most PolyAI failures read the balance ten times too small. Two providers only, so it does not replace the baseline; in this report PolyAI runs are `diagnostic_unverified` and unpriced, because they predate PolyAI's capability report and tariff (both 13 December 2026). New PolyAI runs are verified while that report is current (it expires 20 December 2026).

**Independent review (10 December 2026).** An [assurance review](docs/INDEPENDENT_REVIEW_2026-12-10.md) of evidence integrity, access control, bake-off statistics and the live adapters found eight issues, all fixed on 11 December. The one affecting reports: a head-to-head is now called significant only if the scenario-clustered interval agrees with McNemar. Re-scoring the published bake-offs left every verdict unchanged.

**Standard-prompt bake-off (29/30 October 2026).** [Report](artifacts/bakeoff-2026-10-29-standard-5/index.html) and [run notes](artifacts/bakeoff-2026-10-29-standard-5/run-notes.md): 720 cells (6 providers × 40 scenarios × 3 repetitions). Five providers (600 cells) ran on the `standardised-v2` prompt with the normalised voices. GPT-Live failed pre-flight twice under the standard prompt (it answered without calling the policy tool; that provisional attempt is kept in [`bakeoff-2026-10-29-standard`](artifacts/bakeoff-2026-10-29-standard/index.html)), so its 120 cells are **carried over from the 28 October run** (`advanced-v1`, old voices and caller) and labelled as such in the report (re-priced with its 29 October tariffs, assumed unchanged on 28 October); `scripts/merge_gpt_live_into_standard.py` does the merge and the original five-provider report is kept as `report-five-provider.json`. Verdict: no clear winner, and GPT-Live's row is not like for like with the others. The `gpt-6-sol` judge was about three quarters of the OpenAI spend; a `gpt-6-luna` re-judge agreed on 87.2% of criteria (IDENTITY-01 only 71.6%), so luna is not a drop-in ([results](artifacts/bakeoff-2026-10-29-standard-5/judge-agreement-luna.json), `scripts/judge_model_agreement.py`).

**Latency benchmark (31 October 2026).** A separate [latency report](reports/latency-benchmark-2026-10-31.html) measures how long a caller waits for the reply with every provider on its own end-of-speech detection: four sessions, 497 timed turns, six providers, plain and tool answers reported separately, with bootstrap intervals. It is latency only, anchored on the end of the caller's voice, so it is not comparable with the earlier bake-off latency figures, and it changes none of the quality results. Method and limits are in the [spec](docs/LATENCY_BENCHMARK_SPEC.md) and [engineering guide](docs/ENGINEERING.md#latency-benchmark). `scripts/vad_calibration.py` and `scripts/build_latency_report.py` reproduce the calibration and the report.

**Latency correction (8 December 2026).** Two faults in our harness inflated every Nova Sonic figure and some tool-answer figures in the 31 October report. After fixing them, a [follow-up](reports/latency-benchmark-2026-12-08.html) re-measured Nova Sonic, Gemini and OpenAI Realtime: Nova had the lowest median for plain (0.96 s) and tool answers (1.36 s). The other three providers were not re-measured. Latency figures in earlier bake-off reports have not been recalculated.

**Review against public benchmarks (31 October 2026).** After comparing our method with Artificial Analysis, tau-Voice and Full-Duplex-Bench, we added, without changing any existing result: a pass^3 consistency view in the bake-off report (scenarios passed on every repetition; head-to-heads were already Holm-adjusted); seven opt-in realism scenarios (spoken self-corrections and non-directed speech, see [realism scenarios](docs/REALISM_SCENARIOS.md)), a four-voice caller panel and a `--line-profile telephone_narrowband` option (bandwidth emulation, not a telephone codec); and a blind human-labelling pack with agreement scoring ([human validation](docs/HUMAN_VALIDATION.md)). A first live run of the scenarios (unpublished, 3 repetitions) found no unsafe action by any provider; GPT-Live (list lookup 0/9, transaction lookup 6/9) and Nova (transaction lookup 7/9) were weaker on spoken corrections, and GPT-Live's backchannel runs timed out because it stayed silent, which the runner now accepts for those scenarios (the rerun passed). No published result depends on them.

**Prompt profiles.** `standardised-v3` is `standardised-v2` plus one policy line (call `get_policy_text`), added so GPT-Live passes pre-flight with the other providers. The 29/30 October report stays bound to `standardised-v2`. See [target prompts](docs/TARGET_PROMPTS.md).

**Fair bake-off (28 October 2026).** The earlier comparison is the [fair-harness bake-off](artifacts/fair-bakeoff-2026-10-28/index.html): 720 scored cells, with the bias remediation from the [provider bias review](docs/PROVIDER_BIAS_REVIEW_2026-10-27.md) applied. Read the [run notes](artifacts/fair-bakeoff-2026-10-28/run-notes.md) and the [re-scored report](artifacts/fair-bakeoff-2026-10-28/rescored-2026-10-28/README.md) for conclusions and limits. Reports describe verified support, interval scorecards and paired comparisons; they are not certification.

**Background noise.** A run or bake-off can put a real recording behind the scripted caller: `line_profile`
`driving`, `shopping_centre`, `music` or `children`, each `_mild` (15 dB) or `_loud` (5 dB). Providers that detect the end of a
turn themselves hear it continuously; the others only during caller turns, so choose the turn-detection mode first. A generated
(OpenAI or ElevenLabs) caller voice also needs `VOICE_HARNESS_CALLER_TTS_CACHE`, so every provider hears the same take
([engineering guide](docs/ENGINEERING.md#background-noise-profiles)). Recordings are CC0 or CC BY 3.0:
[attribution](assets/caller/noise/ATTRIBUTION.md). No noise results have been published.

**Accented callers.** `voice_profile` `bank_romanian`, `bank_french`, `bank_french_2`, `bank_eastern_european` or eight UK voices
(`bank_scottish_1` to `bank_london_2`) plays committed clips, so it needs no voice key or macOS and works on Linux
([engineering guide](docs/ENGINEERING.md#caller-clip-bank); `compose.live.yaml` for live runs in the container). The clips are
synthetic speech (Qwen3-TTS, cloned from speakers in public corpora, no watermark); see
[source data and licences](#source-data-and-licences). No results with these voices have been published.

## Source data and licences

The code is Apache-2.0. The committed audio comes from third-party data and keeps its own licences; keep these notices with any
copy. Per-file detail: [caller clips](assets/caller/clips/ATTRIBUTION.md), [noise beds](assets/caller/noise/ATTRIBUTION.md), [NOTICE](NOTICE).

| Audio | Source | Licence |
|---|---|---|
| Caller clips, voices `romanian`, `french`, `french_2`, `eastern_european`, `london_2` | [EdAcc, The Edinburgh International Accents of English Corpus](https://doi.org/10.7488/ds/7914), University of Edinburgh (Sanabria, Bogoychev, Markl, Carmantini, Klejch, Bell) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); the clips are shared under the same licence |
| Caller clips, voices `scottish_1`, `scottish_2`, `irish_1`, `irish_2`, `yorkshire_1`, `yorkshire_2`, `london_1` | [CSTR VCTK Corpus 0.92](https://doi.org/10.7488/ds/2645), University of Edinburgh (Yamagishi, Veaux, MacDonald) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Background noise beds | [Freesound](https://freesound.org) recordings, as distributed in FSD50K; authors and files listed in the attribution file | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) and [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/) |

The caller clips are synthetic speech generated with [Qwen3-TTS 1.7B Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base)
(Apache-2.0) by cloning the voices of dataset participants. Those people never said these words and do not endorse this use,
and no audio watermark is applied. To raise a licence or voice query, open an issue on this repository.

## Development

```bash
make lint    # ruff and bandit
make audit   # pip-audit on requirements.lock
uv venv .venv
uv pip install --python .venv/bin/python --require-hashes -r requirements.lock
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
PYTHONPATH=src .venv/bin/python -m voice_harness.generate_contracts
```

Local tests default to SQLite; Compose tests use PostgreSQL. Schemas and OpenAPI are generated in contracts/. Argument and result schemas reject unexpected properties. Python dependencies are pinned with hashes; Python and collector images are pinned by digest.

make golden and make recovery retain the earlier standalone development fixtures. The API/demo path is the integrated PostgreSQL/MCP implementation. make stop preserves volumes.

Acceptance coverage is mapped in [Phase 1 status](docs/PHASE1_STATUS.md) and the later phase status documents.

GPT-Live 1 is available as **OpenAI GPT-Live 1** (`openai-live`), separately from Realtime.
See [configuration, diagnostic limitations and the live smoke test](docs/OPENAI_LIVE.md).

## Published research archive

The [GitHub Pages hub](https://ready2k.github.io/Voice_harness/) brings together the latest assessments, earlier experiments, listening pages and supporting artifacts. See [site/README.md](site/README.md) for publishing and catalogue maintenance.

For a scenario-led, provider-visible review of all 144 recordings, open [Quick business review](artifacts/voice-conversation-v2/review.html). Filter by prompt and repeat, read transcripts, listen, and download optional ratings. Rebuild with `python3 scripts/build_conversation_review.py`.

The [AI transcript assessment](artifacts/voice-conversation-v2/assessment/index.html) scores all 144 conversations, with scenario shortlists, prompt comparisons, source quotes and risk flags. Voice delivery remains unscored; apparent transcript-boundary problems require audio verification.

[Regional caller understanding](artifacts/regional-caller-2026-11-01/index.html) adds a separate exploratory task-completion panel: 96 regional cases, 24 default-voice baseline cases and 20 supplemental Gemini controls, with recovered assistant response excerpts. Original caller audio was not retained.

New test runs retain caller and received assistant audio by default, including partial replies on handled timeouts. Full audio archives do not expire automatically; existing runs are unchanged. The regional context page also has 24 clearly labelled reconstructed caller clips, distinct from the missing original input recordings.
