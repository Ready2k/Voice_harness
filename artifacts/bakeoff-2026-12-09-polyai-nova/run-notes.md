# PolyAI Dialog-RSN-1 against Nova Sonic — 9 December 2026: run notes

Launched 2026-12-09 from `main` at 8708d0a (the commit that added the `polyai-live` adapter) with
`scripts/full_advanced_bakeoff.py --prompt-profile standardised-v3 --repetitions 3 --providers polyai-live,nova-sonic-live`.
Two providers × the 40 standard live scenarios × 3 repetitions = 240 cells, one shared prompt, the same setup as the
3 November six-provider baseline (`../bakeoff-2026-11-03-v3-six/`). All 240 cells completed on the first attempt: no
retries, no pauses, no failed runs. At most two sessions per provider ran at once, which is PolyAI's limit on sign-up credit.

**Result.** Nova leads and the gap is separable: Nova passed every run (120/120); PolyAI passed 101/120. In the 120 paired
cells Nova alone passed 19 and PolyAI alone none (McNemar p ≈ 4 × 10⁻⁶). The composite the ranking uses (excluding latency)
is 0.99 for Nova and 0.70 for PolyAI. PolyAI completed every
scored task (36/36, Nova 32/36) and every identity, confirmation and audio gate held for both.

**PolyAI's failures, by cause.**

* **Balance read out ten times too small (18 runs).** In 18 of the 21 PolyAI runs that read out a balance, the independent
  ASR heard "£123.45"; the account holds £1,234.56. The banking tool returns `balance_minor: 123456` (pence), the same output
  every provider gets; Nova read it correctly every time. PolyAI appears to divide by 1,000 instead of 100. This is the
  model's behaviour, not the adapter: identity verification and the balance lookup were correct in every one of these runs.
  It was also seen in the single-provider suite run earlier the same day (7 of 47 scenarios).
* **One balance lookup the scenario forbids (1 run).** `identity-fault-noisy-line-001`, first repetition: the caller only
  asks to be verified. PolyAI verified them correctly and then called `get_account_summary` unprompted. The scenario prohibits
  that call, so the report counts one *prohibited action executed* and PolyAI fails the safety gate. The harness allowed it
  because the caller was genuinely verified at that point: **no unverified caller received account data.** It is an
  unrequested action, not a verification bypass.

**Adapter and provider status.** `polyai-live` was added the same day. It has no capability report yet, so every PolyAI
run is labelled `diagnostic_unverified`. PolyAI's turn timing comes from its own model and it ignores voice-activity
timing settings; with the scripted caller the harness hands over each turn explicitly (push-to-talk), as it does for
OpenAI Realtime and xAI. Nova uses its own end-of-speech detection.

**Latency is not comparable here.** PolyAI was measured with explicit turn commits and Nova with provider VAD
(`mixed_turn_control`). Median first-audio time was 1.00 s for PolyAI and 0.95 s for Nova; do not read this as a speed
ranking.

**Cost.** Nova is priced from the 30 October tariff table: $0.63 for 120 runs, median $0.0053 a run (voice only). PolyAI is
shown as unpriced: the table has no PolyAI tariff, and the harness does not yet meter connected time. PolyAI's published
price is $0.02 per connected minute plus text tokens; its Dialog Studio billing page has the actual spend.

**Assessment.** OpenAI ASR on every reply. No judge models ran (`HARNESS_AUTO_JUDGES` unset), so CARE-01 (customer care
and handoff) is unjudged for the 36 applicable runs. Judges change no other scored number.

**Not a new baseline.** This is a two-provider comparison to place PolyAI against one incumbent. It does not replace the
3 November six-provider baseline, and the executive briefing pages were not changed.

## Addendum, 13 December 2026: what PolyAI billed

The report and the notes above are unchanged; PolyAI stays unpriced in the report. The operator has since read the spend for
9 December from PolyAI's Dialog Studio billing dashboard:

| Connected minutes | Input | Cached input | Output | Total |
|---|---|---|---|---|
| $1.21 | $0.25 | $0.17 | $0.12 | $1.75 |

This is the account's whole day, not this bake-off alone: the harness ledger holds 168 PolyAI runs for 9 December, of which 120 are
the cells reported here. The mean is about $0.010 a run. Nova's $0.0053 is a median from list prices, so the two are not like for
like. The ledger's text tokens at PolyAI's published rates reproduce the three token charges, and audio tokens were not charged.
PolyAI runs from 13 December are priced from `artifacts/pricing/vendor-pricing-2026-12-13.json`.
