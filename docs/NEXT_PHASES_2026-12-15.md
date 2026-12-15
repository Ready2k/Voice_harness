# Next phases: learn from the best, then measure (15 December 2026)

Status: proposal for the owner to confirm. Companion to `BUILD_VS_BUY_2026-12-15.md`. Nothing in it has been started.

## Principle
For each capability the competition does well: understand how they do it, compare with how we do it, then adopt,
adapt, defer or skip. A copy is never assumed better and a gap is never assumed real. Every decision rests on a
measurement against human-labelled ground truth, not on a feature list or on a vendor's own claim.

## What matters to us (proposed ranking; to be confirmed)
1. **Results we can trust.** Correct, unbiased, checked against humans. Four harness faults in one week show this is
   the biggest risk.
2. **A defensible provider decision** for regulated banking conversations.
3. **Realism where it changes results:** accents, noise, phone line, how a real caller behaves.
4. **Evidence an auditor can re-check** (signed, offline-verifiable).
5. **Breadth and operations:** scale, monitoring, CI, polish.

Rank 5 is where vendors lead. Ranks 1, 2 and 4 are where we chose to differ. Changing the ranking changes the plan.

## What is open now
- Housekeeping: OpenAI credit; rerun the 3 cancel calls per provider; AWS session expires today 21:18 UTC.
- The provider decision: the fair all-provider noise and accent run; human labelling of the 60-cell pack.
- Unverified trust items: judges calibrated once each; telephone path not rerun since October; Nova and PolyAI
  results from this week partly unchecked while transcription was refused.
- Unread competitor material: Hamming methodology and leaderboards, Cekura's speech-to-speech index method, Coval
  benchmarks, Cekura call and persona guides.

## Best of the competition: candidates, with a proposed decision
| Practice (who does it) | Value to us | Effort | Proposed |
|---|---|---|---|
| Judge calibrated against human labels, with a loop to improve it (Coval, Cekura) | High (rank 1) | M | Adapt: use the 60-cell pack |
| A failed call becomes a regression test (Cekura, Hamming) | High | S | Adopt: save a run as a scenario with its labels |
| Fail the build on a pass-rate gate (Coval, Hamming) | Medium | S | Adopt: we already have gates; expose as a CLI exit code |
| Publish a head-to-head provider index with method (Cekura, Coval) | Medium (rank 2) | S | Study their method, then publish ours with intervals |
| Generate scenarios from an agent's prompt and tools (Hamming, Coval) | Medium | M | Defer until the catalogue is judged too small |
| More noise environments and languages (Coval 20 and 10, Hamming 65+) | Medium (rank 3) | M | Adapt: add only those that change a result |
| Conversational caller beyond one scenario (all) | Medium | M | Adapt: extend live-AI caller to the identity scenarios |
| Phone-line testing of a deployed agent (Hamming, Coval) | Medium | M | Adapt: rerun the Twilio pilot, then decide |
| Production monitoring and replay (Hamming, Bluejay) | Low unless live traffic | L | Skip for now |
| Compliance certificates (all) | Low unless real call data | L | Skip; reopen if real data is used |

## Phases
**Phase 0: ground the plan (about a week; no new spend beyond top-up).**
Confirm the ranking above. Read the unread competitor material. Top up OpenAI, rerun the cancel calls, check that the
new early stop works under a real run. Exit: ranking agreed; a written note of how each competitor measures what we
measure.
*Cost:* about 40 turns; ~40k output tokens; ~7M context tokens processed; plus ~5 research subagents at ~40k each.
Third party: 6 cancel calls plus 2 check calls, about **$0.25**. Reading competitor pages is free.
*Model:* Sonnet 5.5. Haiku 5.5 only to triage which pages to read; methodology and accuracy claims are read by Sonnet,
because a summariser wrongly reported missing author names in this week's research.

**Phase 1: make our own measurements trustworthy.**
Label the 60-cell pack; score the judges against it; add the regression-from-failure and CLI gate. Exit: judge agreement
with humans known per criterion, and a harness fault found by the labels is a test, not a surprise.
*Cost:* about 150 turns; ~140k output tokens; ~30M context tokens processed.
Third party: judge scoring on 60 cells with two judges, about $2, up to **$4** if rerun once. Human labelling time is
yours and is the main cost. The two small features need no paid calls beyond the container test suite.
*Model:* Sonnet 5.5 builds; Opus 5.5 reviews the calibration design and statistics. Which model the harness's own
judges use is decided here, by agreement with the human labels, not assumed.

**Phase 2: decide the provider.**
Fair all-provider noise and accent run, same audio and turn detection, stratified not picked, with human listening on a
sample. Exit: a recommendation with intervals, or an honest "tied" with the reasons. Needs a cost estimate and your OK
before any paid call.
*Cost:* about 120 turns; ~110k output tokens; ~24M context tokens processed.
Third party, 7 providers x 60 stratified calls = 420 calls, one repetition: about **$17** (range $12 to $25), made
up of voice $13, transcription and judges $2, reruns $2. Three repetitions for pass-rate over 3 would be about **$50**.
ElevenLabs bills in credits, not dollars: about 12,000 credits for its 60 calls.
*Model:* Sonnet 5.5 runs it. Before any paid call, Opus 5.5 at higher effort audits the design for bias, as the October
provider-bias review did, and again reviews the analysis. The judge model is fixed from Phase 1 and not changed mid-run.

**Phase 3: benchmark against the best.**
Pick one or two vendors from Phase 0's reading. Same scenarios and labels through them and through us; compare what
each catches, false alarms, agreement with humans, effort, cost. Needs your approval for any account or spend.
Exit: for each row of the table, "we match", "they lead" or "we lead", with numbers.
*Cost:* about 100 turns; ~90k output tokens; ~20M context tokens processed; plus ~4 research subagents at ~40k each.
Third party: our side about $1. Vendor side at list price for 30 scenarios of about 2 minutes: Cekura pay-as-you-go
about $15 (at $0.25 a minute); Bluejay pay-as-you-go likely inside its $25 starting credit (usage rate not seen);
Coval Starter $100 for the month (100 simulation minutes, 10-minute cap each); Hamming not published, sales-led.
Two vendors: about **$16 to $115**. Plus a phone number or endpoint for the agent under test (a few dollars, estimate).
*Model:* Sonnet 5.5 ports the scenarios and drives the vendor tools; Opus 5.5 at higher effort writes the fairness
review and the comparison.

**Phase 4: close the gaps that matter, or buy.**
Build only the rows Phase 3 shows we lose and that rank high. Decide continue, hybrid or buy for ongoing agent testing.
*Cost:* open-ended; about 50 turns, ~45k output tokens and ~10M context tokens per feature slice, up to 4 slices.
Third party: about $5 to $10 of full-suite reruns per slice. If buying instead: about **$500 a month** at list price
(Coval Growth, Cekura Startup, Bluejay Growth), roughly $6,000 a year, before overage; Hamming unpublished.
*Model:* Sonnet 5.5 by default; Opus 5.5 for design of the hard parts (conversational caller, phone concurrency,
security-sensitive code). Fable 5.2 only if Opus 5.5 at higher effort fails its checks on long-horizon work.

## Cost summary
| Phase | My work: turns, output tokens, context tokens processed | Third-party spend (expected) |
|---|---|---|
| 0 Ground the plan | 40, 40k, 7M, plus 5 subagents | $0.25 |
| 1 Trust our measurements | 150, 140k, 30M | $2 to $4 |
| 2 Decide the provider | 120, 110k, 24M | $17 (range $12 to $25); about $50 at 3 repetitions |
| 3 Benchmark the best | 100, 90k, 20M, plus 4 subagents | $16 to $115 depending on vendors |
| 4 Close gaps or buy | up to 200, 180k, 39M | $5 to $10 per slice, or about $500 a month to buy |
| **Total, phases 0 to 3** | **410 turns, 380k output, 81M processed** | **about $36 to $136; add 25% contingency** |

OpenAI credit: phases 0 to 2 bill OpenAI for transcription, judges, and two of the seven providers, about $10. Top up
**$20** to cover them with margin.

How these were estimated:
- *Tokens (mine):* calibrated on the long session behind this week's work: 405 assistant turns, 371k output tokens,
  2.2M cache-write and 79M cache-read tokens, i.e. about 920 output, 5.4k cache-write and 194k cache-read per turn.
  Turns per phase are my judgement. Fresh sessions run with less context, so read the processed-token figures as
  upper-middle; treat all of them as plus or minus 40%. Subagent figures are from the five research agents this
  session (about 35k to 48k each). I have not converted tokens to dollars.
- *Per-call provider cost:* from the six-provider run of 3 Nov (720 calls, $14.91 voice only): mean per call GPT-Live
  $0.020, GPT-Realtime $0.027, xAI $0.040, Gemini $0.006, ElevenLabs $0.025, Nova $0.005; PolyAI $0.022 from 60 priced
  calls this week (many PolyAI usage lines are still unpriced). Mean over the seven is about $0.021.
- *Add-ons:* transcription about $0.001 a call (577 priced calls, observed); judges about $0.003 a call ($1.96 for 720
  calls); calls with noise and repeats cost about 1.5 times a clean call (Nova $0.0083 against $0.0053).
- *Prices move:* the November tariff table is from 30 Oct; a newer table is dated 13 Dec. Vendor plan prices are list
  prices read this month and conflict between pages in places. Provider prices and the plans may have changed.

## Model by phase
Model facts are from the Claude models overview (read 15 Dec 2026): list price per million tokens, input / output, is
Fable 5.2 $8 / $40, Opus 5.5 $4 / $20, Sonnet 5.5 $2 / $10, Haiku 5.5 from $0.10 / $0.50. Cache reads are 5% of input
price on Opus 5.5 and Sonnet 5.5, 2.5% on Fable 5.2 and 10% on Haiku 5.5; 5-minute cache writes are 1.25 times input.
The docs describe Opus 5.5 as the default for most work, Sonnet 5.5 as the best speed-to-intelligence balance, Haiku 5.5
for classification and extraction, and Fable 5.2 for demanding long-horizon work or when Opus 5.5 at higher effort
falls short.

Rules:
1. **Cheapest model that passes the check.** Start on Sonnet 5.5; move up only where a measured check fails.
2. **Builder is not its own reviewer.** The design review before any paid run, and the analysis review after, use a
   different tier (Opus 5.5, higher effort). This reduces shared blind spots but does not remove them, because the
   models share a lineage. Human labels stay the ground truth.
3. **The judges inside the harness are chosen by measurement.** Phase 1 scores candidate judge models against human
   labels: Haiku 5.5 (about 20 times cheaper per call than Sonnet 5.5 by list price), Sonnet 5.5, and a model from another
   vendor, because the existing rule is that a judge must not share a family with the provider it judges.
4. **Fix the model per phase.** Record the model and effort in the run notes; do not switch mid-run.

| Phase | Recommended mix | My work at list price (API-equivalent) | If Sonnet only | If Opus only | If Fable only |
|---|---|---|---|---|---|
| 0 | Sonnet 5.5 (Haiku 5.5 for page triage) | about $2 | $2 | $4 | $7 |
| 1 | Sonnet 5.5, Opus 5.5 review | about $7.50 | $6 | $13 | $19 |
| 2 | Sonnet 5.5, Opus 5.5 design and analysis review | about $7.50 | $5 | $10 | $16 |
| 3 | Sonnet 5.5, Opus 5.5 fairness review | about $7 | $5 | $9 | $14 |
| 4 (per slice) | Sonnet 5.5, Opus 5.5 for hard design | about $3 | $2 | $4 | $7 |
| **Phases 0 to 3** | | **about $24** | **$18** | **$35** | **$53** |

How the dollars were estimated: the token figures above, priced at list rates with 5-minute cache writes. The
calibration session (371k output, 2.2M cache-write and 79M cache-read tokens) would cost about $17 on Sonnet 5.5 at
list price. Subagent tokens are priced at the input rate only, which understates them slightly. These are API-equivalent
figures; what you are actually billed depends on how Claude Code is paid for (subscription or API), which I do not know.
They sit on top of the third-party spend above.

## Risks to manage
- Self-grading: the harness, this analysis and the code were largely produced with the same assistant. Human labels
  and an outside check are the safeguard.
- Scope creep: every row above looks small. Each phase has an exit; nothing moves on without it.
- Provider and vendor pages change; record the date of every comparison.

## Next step
Phase 0, once you confirm the ranking.
