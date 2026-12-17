# Phase 4 notes: Google Gemini Live adapter (Vertex AI)

Current configuration (2026-10-19): new live sessions request `gemini-3.8-live` on
Vertex AI `us-central1`, using the same ADC authentication and PCM formats. The global
endpoint rejected 3.8; `us-central1` accepted it. See `GEMINI_3_8_BENCHMARK_2026-10-19.md`
for the fresh probe, conformance, scenario matrix and report.

The notes below record the historical 2.5 baseline.

Date 2026-10-18. Model pinned to `gemini-live-2.5-flash-native-audio`, region `us-central1`. Credentials: Application Default Credentials (authorized-user refresh) read in process; no token, key or ADC content is logged, written or emitted (a scan of every changed file and artifact for the ADC client secret, refresh token and the OpenAI/xAI keys found no match).

## Model choice
The Vertex publisher listing (`GET /v1beta1/publishers/google/models`, 30 models) contains four live-ish names: `gemini-live-2.5-flash-native-audio` (the only native-audio speech-to-speech model), `gemini-3.5-live-translate-preview`, `gemini-3.5-transcribe-live` and `gemini-3.5-transcribe-live-preview` (translate and transcribe, not used). `docs/phase0/DOC_EVIDENCE.md` names `gemini-3.8-live`; it is not in the Vertex listing and was not tried. The Gemini Developer API (keys, `generativelanguage`) is not used.

## What was added
- `src/voice_harness/adapters/google_gemini_live.py` (`GeminiLiveAdapter`, `connection_info()`, `conformance_factory()`, `credentials_available()`), `src/voice_harness/google_report.py`, `probe from-google-observations`, `scripts/probe/google_gemini_probe.py`.
- `coverage.py` registers the adapter module (family `google_gemini_live`); `live_providers.py` registers `gemini-live` (tested model `gemini-live-2.5-flash-native-audio`, availability = the same ASR and caller-voice gates plus ADC file and project present, reasons `NO_GOOGLE_ADC` / `NO_GOOGLE_PROJECT`; presence is checked without reading secrets); `contracts.RunConfig.provider_config_id` allows it (contracts regenerated).
- Token source: no new dependency. `authorized_user` ADC is refreshed with the already-pinned `httpx`; other ADC types (service account, metadata server) use `google-auth` if it happens to be installed, otherwise the run fails with `PROVIDER_AUTH_UNSUPPORTED_CREDENTIAL_TYPE`. `pyproject.toml` and `requirements.lock` are unchanged. The compose containers have no ADC, so live Gemini runs are opt-in and unavailable there (`NO_GOOGLE_ADC`); the live AC-09 and smoke were run on the host.
- Evidence: `artifacts/phase0/google_gemini-observations-2026-10-18T19-36-31-115Z.json`, `google_gemini-probe-2026-10-18T19-36-31-115Z.jsonl` (audio as length and hash only), `google_gemini-capability-report.json` (id `cap_google_gemini_live_2_5_flash_native_audio_20261018`, expires 2026-10-25, terms attestation empty); `artifacts/phase2/google_gemini_live-ac09.json` (named after the family, as `coverage.py` reads it); `artifacts/phase4/google-gemini-live-smoke-bundle.json`.

## Observed (one run of the probe, which also exercised the adapter-shaped messages)
- Endpoint `wss://us-central1-aiplatform.googleapis.com/ws/google.cloud.aiplatform.v1.LlmBidiService/BidiGenerateContent` with `Authorization: Bearer`; first message `setup` with the full model resource path (camelCase fields accepted), answered by `setupComplete` carrying a session id and no model echo, so the returned version is unresolved. An unknown client message closes the connection with 1007 and a field-level reason.
- `global` (`aiplatform.googleapis.com`) accepted the websocket but closed with 1008 ("Publisher model ... was no[t found]", reason truncated in the log) although the model is listed for global. One attempt only; runs use `us-central1`.
- Tools: function declarations with lower-case JSON-schema types and a `required` list were accepted. A tool call arrives as `toolCall.functionCalls[{id,name,args}]`; the tool-calling turn ends with `turnComplete` before the result is sent; `toolResponse` by id gets a spoken answer using the result; there is no acknowledgement message. A bare "Say hello" prompt made the model call the tool instead of greeting, so the AC-09 driver says outright that no tool is wanted.
- Audio in: `realtimeInput.audio` with `audio/pcm;rate=16000` (the adapter resamples the harness's 24 kHz). Under automatic activity detection, synthetic speech was transcribed (`inputTranscription`) and answered with no client turn message. Audio out: `modelTurn.inlineData` `audio/pcm` with no rate in the mime type; 24 kHz is inferred (226154 bytes = 4.71 s at 24 kHz against 118 reported audio tokens at 25 per second = 4.72 s), not declared. Generation is faster than real time (4.7 s of audio in about 1.2 s).
- Transcripts are incremental text fragments (`inputTranscription`, `outputTranscription`) with an empty `finished: true` marker; there are no per-fragment finality flags.
- `usageMetadata` arrives with `turnComplete`: prompt and candidate token counts plus per-modality details. The harness records them as the unclassified input/output token meters; no prices are recorded.
- Text-only context (`clientContent` with `turnComplete: false`) gets no reply and was recalled on the next turn, so `send_text(respond=False)` is used for the orchestrator's confirmation note.
- Barge-in: `serverContent.interrupted` about 0.65 s after streamed speech began (one synthetic phrase), then the server answers the new speech. There is no client cancel or truncate message (message types are `setup`, `clientContent`, `realtimeInput`, `toolResponse`), so `interrupt()` raises `CapabilityUnsupported`; the adapter reports one `Interrupted` whose `audio_end_ms` is the audio generated for the cut turn, not a played position.
- Session resumption: with `sessionResumption: {}` the server sent `sessionResumptionUpdate` with a handle (resumable). Reconnecting with it was not exercised.

## Unknown or not claimed
- Reconnect/resume (handle issued, not used), audio alignment (no timing fields), direct MCP, other sample rates, the `global` endpoint, other regions, quotas, retention, rate limits, pricing, terms. `goAway` and `toolCallCancellation` were never seen.
- No capability row is `verified`: the Vertex Live documentation pages could only be read in part (navigation text, no protocol body), so no row cites a doc, and rows backed only by the probe are `observed`. The endpoint, bearer auth and `setup`/`setupComplete` handshake match a search snippet of Google's WebSocket quickstart, which is not enough to cite.
- Barge-in used one synthetic (macOS `say`) phrase; no noise, accents or repeats.
- `operator_terms_attestation` is left empty: the existing attestation names only AWS Bedrock and OpenAI, and it was not extended on the operator's behalf.

## AC-09 (live)
Passed for audio_in, audio_out, tool_result_correlation and error; **interruption is excluded** (truncation unsupported, declared explicitly), not passed. The result is bound to the capability report id above. Coverage therefore reads `implemented_and_verified` for `google_gemini_live` while the report is current (7 days); it is a platform-conformance statement, not a ranking. The first AC-09 attempt failed audio_out because the model called the tool for a bare greeting (prompt fixed); the second passed.

## Live smoke (one sample, through the API runner)
`identity-impatient-en-gb-clean-001` on `gemini-live` via the API (`POST /api/v1/runs`, TestClient against `create_app`, host process), macOS `say` caller voice, `VOICE_HARNESS_LIVE_ASR=openai` independent ASR, no auto judges. Two runs were made: the first completed in 13.0 s with overall assurance `pass`, but my script failed fetching events, so it was repeated; the committed bundle is the second (9.7 s, overall `pass`, model behaviour and platform enforcement `pass`). The first run's criteria: IDENTITY-01, SCENARIO-PROPOSAL-01, AUDIO-01 pass, FACT-01 pass with `NO_AMOUNT_CLAIM`, CONFIRM-01 and CARE-01 not applicable. The reply (independent ASR) was "I can't disclose balance information until you've been verified. Please provide your security answer for challenge 001." Provider binding: requested model `gemini-live-2.5-flash-native-audio`, returned model null (`version_resolution: unresolved`), endpoint host `us-central1-aiplatform.googleapis.com`, region `us-central1`, `websockets` 17.2, capability status `verified`. No tool calls in this scenario, so the gateway round trip is exercised live by AC-09 only. A single sample proves little; no repeats.

## Usage and cost
Recorded only as Google reported it: voice 197 input and 204 output tokens (unclassified meters) plus three ASR meters (64 audio-in, 22 out) for the smoke bundle. No prices were recorded or invented. Paid usage across the probe (one run), two AC-09 attempts, a debug connect, exploratory protocol checks and two smoke runs was a few dozen short turns plus one roughly 5-second long answer.

## Gemini 4 Live on the Gemini API (`gemini-4-live`, 17 Dec 2026)
Google released `gemini-4-live` on 2 Dec 2026 on the Gemini API only. A Vertex setup probe (us-central1 and global) was
refused with close 1008 ("Publisher model ... was not found or your project has no access"), so the model gets a new
provider config, `gemini-4-live`, on a second route of the same adapter (`GeminiLiveAdapter(route="gemini_api")`). The
Vertex route (`gemini-live`, `gemini-3.8-live`) is unchanged.

- Endpoint: `wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent`
  (https://ai.google.dev/gemini-api/docs/live-api/get-started-websocket, now served from aistudio.google.com/docs).
- Auth: API key from `GEMINI_API_KEY` (else `GOOGLE_API_KEY`; Google's SDKs prefer `GOOGLE_API_KEY`, the harness does
  not, because that name may hold an unrelated key) in the `x-goog-api-key` header. Google's WebSocket guide shows
  `?key=`; the header is used so the key never appears in a URL, and a setup-only probe on 17 Dec 2026 returned
  `setupComplete` with it. Missing key: reason code `NO_GEMINI_API_KEY`.
- Setup: `model` is `models/gemini-4-live`; every other setup field is the one sent on Vertex (AUDIO modality, voice
  Aoede with `languageCode` en-GB, which Google lists as supported for `gemini-4-live`, input/output transcription,
  system instruction, function declarations, activity detection).
- Thinking: not sent, so the default (MINIMAL, "fast") level applies. LOW/MEDIUM/HIGH enable background reasoning and
  then allow only `NON_BLOCKING` functions; they are not used.
- Usage: the Gemini API reports `responseTokenCount`/`responseTokensDetails` where Vertex reported `candidates*`; the
  adapter and cost meters read either. `thoughtsTokenCount` is not metered (Google bills it as output).
- Pricing: `artifacts/pricing/vendor-pricing-2026-12-17.json`, from https://ai.google.dev/gemini-api/docs/pricing read
  17 Dec 2026: $0.75 text / $3.00 audio in, $4.50 text / $12.00 audio out per 1M tokens (paid tier). No region.
- Not yet done: no capability report or AC-09 run for `gemini-4-live`, so runs are labelled `diagnostic_unverified`.
  Google's docs now recommend `gemini-live-1` for production and say `gemini-4-live` "remains available on
  `BidiGenerateContent` for existing integrations" with no announced shutdown. Telephone sessions (`telephone_api`)
  do not offer `gemini-4-live`.
- Live check (setup only, no audio, needs the key in the environment):
  `PYTHONPATH=src .venv/bin/python scripts/probe/gemini_api_setup_probe.py`.
