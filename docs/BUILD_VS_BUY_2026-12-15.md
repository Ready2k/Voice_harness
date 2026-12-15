# Build or buy: gap analysis (15 December 2026, revision 3)

Status: draft for decision. Nothing here has been run against a vendor product. Earlier revisions understated what the
harness can do and overstated what it uniquely does; this one corrects both.

## 1. How this was kept fair
- The criteria were fixed first, from the harness's own spec (`docs/voice_evals_spec_v0.3.md`) and from what a team
  testing a voice agent needs, then every row was filled for both sides.
- Every cell carries an evidence grade. The same grades apply to the harness and to vendors.
  - **V** verified by running it, **R** read in the code or its docs, **P** stated on the vendor's own product or
    pricing page, **N** not stated or not found. For a vendor, N means the pages I read did not say, not that it is
    absent. For the harness, N means I searched the code and found nothing.
- Vendor facts come from each vendor's own pages (Coval, Hamming, Cekura, Bluejay), not from roundups. Pages were
  summarised by a model, so wording is paraphrase. Hamming's docs site, methodology and leaderboards, Cekura's call and
  persona guides, Bluejay's docs and Coval's benchmarks site were not read.

Known biases and limits of this analysis:
- The harness was largely built with Claude, and this analysis is by Claude. That favours defending it. The harness
  column is held to "read in code" unless it was run.
- Vendor pages are marketing. Accuracy and scale figures are claims.
- No vendor product was used. Nothing was measured on either side for this comparison.
- The one third-party study ([arXiv 2511.04133](https://arxiv.org/html/2511.04133v1)) has Evalion staff among its authors
  and Evalion ranks first; Evalion is not in this analysis.
- Prices are list prices read in December 2026. Pages disagree with each other in places.

## 2. The harness's own stated gaps
From its own status documents (R), independent of any vendor:
- Cost: the shipped price table has no tariff; real prices come from a separate vendor price file.
- Judges: calibrated once each (OpenAI and Bedrock) on a synthetic hold-out; only deterministic checks are authoritative.
- Human validation: pack and scorer exist; labelling not done per project notes (not re-checked).
- Telephone: pilot, proven 21 Oct on one automated test line (keypad worked; the goal was not achieved in two live
  calls); not rerun since; the call recordings were withdrawn from the repo on 8 Dec.
- Live-AI caller: balance scenario only. Latency and bake-off comparisons mix turn control (design decision open).
- An independent review on 10 Dec raised eight findings, all recorded as fixed.
- Found and fixed this week, all in the harness rather than the providers: wrong early repeats, a case-sensitive
  security answer, and no stop when transcription is refused.

## 3. Capability comparison
| Capability | Harness | Coval | Hamming | Cekura | Bluejay |
|---|---|---|---|---|---|
| Place the call to the agent under test | Pilot: outbound Twilio phone call with agent-sent keypad tones, 7 providers (R, not rerun). Providers also reached directly by API (V) | Inbound and outbound phone, chat, voice-to-voice (OpenAI Realtime, Gemini Live, Grok, Deepgram), Pipecat, LiveKit; SIP, WebRTC N (P) | Phone number, PSTN, SIP, WebRTC, many integrations (P) | Inbound and outbound calls; Vapi, Retell, ElevenLabs, LiveKit, Pipecat (P) | N |
| Simulated caller | Scripted clips (V) plus live-AI caller, 3 personas, one scenario (R) | Personas with voice, accent, behaviour; 27 voices, 10 languages (P); scripted or conversational N | Personas, "65+ languages and accents", Interrupter persona (P); scripted vs conversational N | N | "Digital humans", unlimited personas (P); detail N |
| Accents / languages | 12 accented bank voices, English only (V) | 10 languages (P) | 65+ (P) | N | N |
| Background noise | 4 scenes x 2 levels = 8 profiles, SNR-controlled, hash-pinned beds (V) | 20 environments (P) | Traffic, crowds, music; levels shown (P) | N | N |
| Interruptions | One fault scenario; receipt of cancel / stop / history truncation (R) | Claimed, how N (P) | Persona and scenario (P) | N | Claimed (P) |
| Keypad (DTMF) | Telephone pilot (R) | N | Yes, IVR trees (P) | N | N |
| Scenario creation and scale | 47 built-in, hand-written; custom definitions can be stored by API, but live runs read the built-in catalogue (R) | AI-generated, manual, CSV; "thousands" (P) | Generated from prompt and config; production calls turned into tests; "hundreds" (P) | 18+ pre-built; unlimited Python metrics (P) | Automated generation (P) |
| Evaluation | Deterministic checks (authoritative), OpenAI/Bedrock judges, independent ASR (R/V) | Deterministic, statistical, ML, LLM judge, human review (P) | 50+ metrics, LLM judge, "95%+ agreement" claimed, no method; deterministic N (P) | 10+ metrics, LLM and Python, human annotation (P) | 70+ metrics; method N (P) |
| Judge validated against humans | Tooling exists, labelling not done (R) | Guide on calibration; accuracy N (P) | 95%+ claimed (P) | "50% to 95%" claimed (P) | N |
| Production monitoring and replay | N | Uploaded calls, dashboards, alerts; replay N (P) | Yes, alerts, replay, call to test (P) | Alerts, traces (P) | Yes, replays (P) |
| CI / regression | CI for this repo only; batch scripts via API (R) | GitHub Actions, CLI (P) | REST API, fail build on pass rate (P) | Failure becomes regression test; CI N (P) | CI/CD runs (P) |
| Concurrency | 2 per provider in bake-offs; load test of the harness path (R) | 5 / 25 sims by plan (P) | 50, up to 100+; 50K+ load (P) | 10 to 50 by plan (P) | 25 to 200 by plan (P) |
| Compliance and data handling | No certifications. Retention with tombstones, holds, reviewer redaction, roles, signed manifests, offline verification (R) | SOC 2 II, HIPAA, GDPR on plans (P) | SOC 2 II, HIPAA BAA, GDPR, US/EU residency (P) | Badges, BAA on Startup (P) | SOC 2 II; BAA from Growth (P) |
| Tracing | OpenTelemetry export (R) | Trace metrics (P) | Native OpenTelemetry (P) | OpenTelemetry (P) | Otel traces (P) |
| Compare speech-to-speech providers | Yes: six-provider bake-offs with intervals and head-to-head tests; bias audit (R) | Runs the same scenarios across vendors; benchmarks for STT/TTS (P) | "Provider benchmarking" feature; results unread (P) | Public speech-to-speech leaderboard, method unread (P) | N |
| Price | Provider API spend only, about $0.01 to $0.02 a call in this week's runs (V), plus engineering time | $100 / $500 / from $4,500 a month; $0.25 per sim minute over (P) | Not published (P) | $0.25 per test minute; $500 / month plan (P) | $500 / $1,000 a month; figures inconsistent on the page (P) |

## 4. What this changes
- **"Nobody compares speech-to-speech providers" was wrong.** Cekura publishes a leaderboard, Coval runs the same
  scenarios across vendors, and Hamming lists provider benchmarking. I have not read their methods or results, so I
  cannot say whether their statistics or fairness controls match ours. That is a test to run, not a claim to make.
- **"No compliance" was too blunt.** We have retention, redaction, roles and signed, offline-verifiable evidence. We have no
  certification, which matters only if real call data is used.
- **Deterministic checks are not unique.** Coval lists deterministic metrics too.
- **Real gaps, graded by evidence:** monitoring and replay of live calls (N here, P at three vendors); CI for another
  team's agent; languages (English only vs 10 and 65+); noise range (8 vs 20); scenario scale and generation;
  concurrency; compliance certificates; operator polish. Phone-line testing is a partial gap, not a missing one.
- **Where we are at least level, on what I could check:** control of scenarios and data, cost per call, signed evidence,
  head-to-head provider scoring with confidence intervals. Whether vendors' scoring is as rigorous is unknown.

## 5. Decision framing
Two jobs, as before. The evidence supports a narrower claim than revision 1.
- **A. Choose a provider.** The harness already does this and some vendors list it. Continue only to finish the open
  work (fair noise run, human labels, a decision). Whether a vendor would have given the same ranking at lower cost
  is unknown and testable.
- **B. Keep testing your own deployed agent.** The vendors cover this in breadth; we have foundations and gaps.
  Building the gaps is months of work with a standing cost for provider API changes. Buying costs roughly $500 a month
  at list price. A vendor beating us on breadth does not prove it beats us on accuracy; the study above found
  evaluators agreeing with humans 63% to 87% of the time.

## 6. Test that would settle it (not run)
Same 12 to 30 scenarios, same human labels as ground truth, run through: the harness (direct and telephone path),
and two vendors on trial or pay-as-you-go. Measure per platform: failures caught that others miss, false alarms,
agreement with human labels, setup effort, cost. Include one speech-to-speech comparison to see whether a vendor's
ranking matches ours. Decide continue, stop or hybrid only afterwards.

## 7. Stop and continue conditions
- Stop building features if the vendor test shows a vendor catches what we catch, with comparable ranking.
- Continue where the test shows a failure only we detect, or where real call data rules vendors out.
- Reopen if audit-grade evidence or certifications become requirements.
