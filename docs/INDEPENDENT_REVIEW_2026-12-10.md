# Independent Assurance Review — 10 December 2026

Brief: `docs/INDEPENDENT_REVIEW_BRIEF.md`. Reviewed at `6484e05`. No code was changed. The reproductions are standalone scripts
that were run against the SQLite core with `PYTHONPATH=src`. The baseline suite
(`python -m unittest discover -s tests`) passes: 1257 tests, 8 skipped. No paid provider calls were made, and `.env` and
`.local/` were not read.

## Fix status (11 December 2026)

All eight findings are fixed. Regression tests are in `tests/test_independent_review_fixes.py`.

| ID | Fix |
|---|---|
| F1 | A pair is significant only when the Holm-adjusted McNemar p < 0.05 **and** the paired scenario-cluster interval excludes zero (`cluster_supported`). `separable` requires both. Re-scoring the four published bake-offs leaves every verdict unchanged. |
| F2 | `engine.tool_request_hash`: a request that carries a redacted secret is committed with HMAC-SHA256, keyed by the run's never-exported isolation key. Other requests keep plain SHA-256. Restricted diagnostics still match, and runs recorded earlier fall back to the plain hash. |
| F3 | Each tombstone record carries `payload_sha256` for the whole tombstoned payload, so the signed manifest binds the envelope. Older chain-only lists still verify (`tombstones_match`). A tombstone the manifest does not list now fails. |
| F4 | `restrict_bundle` keeps the sealed manifest and signature and withholds only bytes. `verify_bundle` accepts `withheld_for_role` artifacts, and `verify-bundle` prints `artifacts_withheld`. The role view is in `role_view`, and the `X-Export-Type` header is unchanged. |
| F5 | The adapter `redact` functions mask tool-call `arguments`/`args`/`parameters` and argument deltas. |
| F6 | `GET /api/v1/runs/{id}` takes the capability fields from `provider_section`. |
| F7 | `priced_limitations` replaces the unrecorded-tariff caveat when the cost section prices a line. |
| F8 | A missing dimension still scores 0, because renormalising would reward evasion. It is disclosed in `composite_missing_dimensions` and in a leading report caveat when another provider has that dimension. |

## Summary

| Area | Confidence | Notes |
|---|---|---|
| 1. Evidence integrity | Medium-high | The hash chain, the signature binding and revocation are sound. Three gaps: a redacted answer can be recovered from its hash (F2), tombstoned envelopes are unbound (F3), and reviewer exports can never verify (F4). |
| 2. Authorisation / API | High | No unauthenticated route and no reviewer write outside the allow-list. Approval and playback tokens are single-use and transactional. Only low findings. |
| 3. Bake-off methodology | Medium | The Wilson, Holm and exact McNemar formulas are correct. The clear-winner rule treats repeated runs of one scenario as independent pairs (F1). |
| 4. Live adapters | Not fully assessable | Timestamps are taken at the adapter callback, in one process clock domain. Cross-provider comparability needs live runs (see Open questions). |

**Most important problem (F1).** The report can name a clear winner when two providers differ on only 2 of 40 scenarios,
even though the report's own scenario-clustered interval for the difference includes zero. The 9 December headline is not
affected: there both tests agree by a wide margin.

## Findings

### F1 — High — Bake-off: McNemar ignores scenario clustering, so `separable` can name a winner the data does not support
- **Location:** `src/voice_harness/bakeoff.py:722-735` (pairs are built per scenario and repetition, and `mcnemar_exact`
  runs on them), `:799-800` (`separable` comes from that p-value alone) and `:840` (`no_clear_winner`).
- **Claim broken:** `docs/BAKEOFF_SAFEGUARDS.md` §Clear winner and the module docstring of `bakeoff_stats.py`. That
  docstring itself says repetitions "are not independent draws", but the McNemar path treats them as independent.
- **Failure scenario:** Two providers are identical on 38 of 40 scenarios. Provider B fails all 3 repetitions of the
  other 2. That gives 6 discordant pairs and p = 2/2⁶ = 0.031, so the report returns `separable: true`,
  `no_clear_winner: false` and `ranking: "ranked"`. Yet `quality_lead` = [0.0, 0.07] and the clustered `pass_rate_diff`
  interval = [-0.125, 0.0] both include zero. With 6 or more repetitions, one scenario on its own is enough.
- **Verification:** Reproduced by rerunning `bakeoff.report` on the published 9 December payload with outcomes edited
  (`repro_mcnemar.py`).
- **Fix:** Use a cluster-adjusted McNemar test (Obuchowski 1998 or Durkalski 2003), or a sign test over scenarios. As a
  smaller change, require `quality_lead` as well before `separable` can decide the verdict.

### F2 — Medium — Evidence: an exported `argument_hash` reveals the redacted challenge answer (MC-03)
- **Location:** `src/voice_harness/engine.py:255` computes `digest({"name", "arguments"})` over the raw answer.
  `:276-285` puts that hash next to the redacted arguments in `tool.requested`.
- **Claim broken:** The MC-03 row in `PHASE1_CONFORMANCE_AUDIT.md` ("challenge answers excluded from … exports", status
  Met), and `omitted_from_standard_export: ["challenge_answers"]` in every manifest.
- **Failure scenario:** The hash is unsalted and every other argument is in clear. Anyone holding a standard export, a
  reviewer export or reviewer access to `GET /runs/{id}/events` can try candidate answers until one matches. That is
  exactly the check `diagnostics.py:33-36` performs. Challenge answers have low entropy.
- **Verification:** Reproduced. The answer `"Bleu."` was recovered from a signed standard bundle with a six-word guess
  list (`repro_evidence.py`). Real-world impact today is limited because the fixture answer is synthetic and also
  appears in public scenario text, but the control claim is false as written.
- **Fix:** Commit to the raw arguments with an HMAC keyed by a per-run secret that is never exported (for example one
  derived from `isolation_key`), and hash the redacted form for the public `argument_hash`.

### F3 — Medium — Evidence: the envelope fields of a tombstoned event can be changed without failing verification
- **Location:** `src/voice_harness/retention.py:31-43`, `:206-228`; `src/voice_harness/evidence.py:795-800`.
- **Claim broken:** The `retention.py` docstring says a tombstone "keeps its envelope identity (`type`, `source`,
  timestamps)". The manifest's tombstone list binds only `sequence`, `event_id`, `event_hash`, `tombstoned_at` and
  `reason`. Nothing binds `type`, `source`, `occurred_at`, `turn_id` or `tombstone.content_sha256`.
- **Failure scenario:** After the 30-day purge, someone edits a tombstoned `tool.requested` to read
  `type: "tool.denied"` and `source: "policy"`, with a 2020 timestamp and a zeroed `content_sha256`. The bundle still
  passes `verify_bundle` against the trusted key ring.
- **Verification:** Reproduced (`repro_evidence.py`, part 2).
- **Fix:** Add `type`, `source`, `occurred_at` and `content_sha256` to `tombstone_records`, so the signed manifest
  binds them, and check them in `verify_bundle`.

### F4 — Medium — Evidence/API: no export a reviewer downloads can pass `verify_bundle`
- **Location:** `src/voice_harness/review_api.py:70-79` and `auth.py:54-67` withhold artifact bytes by setting
  `available: false`. `evidence.py:835-836` rejects an unavailable artifact that is not listed in the signed
  `missing_artifacts`.
- **Claim broken:** The comment at `review_api.py:73` says the derived view "keeps its sealed manifest". The reviewer
  view exists so that a reviewer can check integrity offline.
- **Failure scenario:** A reviewer downloads the standard or the reviewer view, as JSON or NDJSON. Both integrity and
  the signature check return false. Operator downloads of the same views pass.
- **Verification:** Reproduced through `TestClient` (`repro_reviewer.py`). Existing tests check only that bytes are
  withheld (`tests/test_gaps_security.py:55`), never that the result verifies.
- **Fix:** Let `verify_bundle` accept an artifact marked `withheld_for_role` when its sha256 appears in the signed
  `artifact_hashes`. Report it as withheld rather than verified, and add a test that a reviewer download verifies.

### F5 — Low — Redaction: adapter debug logs print raw tool arguments
- **Location:** `src/voice_harness/adapters/openai_realtime.py:70-85` (`redact` masks only audio and auth keys) and
  `:382`. The same function is reused by Gemini, xAI and PolyAI. `elevenlabs_voice.py:79` has the same gap.
- **Failure scenario:** At DEBUG level, `response.function_call_arguments.done` is logged with `"answer":"blue"`. MC-03
  says challenge answers are excluded from logs.
- **Verification:** Read the code only; no debug run was made.
- **Fix:** Mask `arguments` for `verify_identity` in `redact`, or drop tool-argument payloads from debug logs.

### F6 — Low — API: `GET /api/v1/runs/{id}` reports live runs as mock
- **Location:** `src/voice_harness/api.py:707-708` hard-codes `capability_status: "mock_only"` and
  `capability_report_id: "mock-fixture-v1"` for every run.
- **Failure scenario:** A live run labelled `diagnostic_unverified` in its manifest shows as `mock_only` in the run view.
- **Verification:** Read the code.
- **Fix:** Take both fields from `evidence.provider_section(config, events)`.

### F7 — Low — Evidence: a live manifest contradicts itself on tariffs
- **Location:** `src/voice_harness/evidence.py:77` always adds "Provider tariffs are not recorded" for live runs.
  `:619-620` puts a pricing `table_id`/`version` in the same manifest when cost lines exist (for example Nova from the
  30 October table).
- **Fix:** Add that limitation only when `cost_section["lines"]` is empty.

### F8 — Low — Bake-off: a dimension with no data counts as 0 in the composite
- **Location:** `src/voice_harness/bakeoff.py:701-705` and `bakeoff_stats.py:173` (`values[d] or 0.0`).
- **Failure scenario:** A provider that never states an amount has every FACT-01 run excluded as `NO_AMOUNT_CLAIM`.
  `factual` is then `None`, which scores the same as being wrong every time. Robustness behaves the same way if a
  provider has no completed noisy runs.
- **Verification:** Read the code. This has not happened in the published runs.
- **Fix:** Renormalise the weights over the dimensions that have data and disclose that, or score `None` as
  "not comparable" for that provider.

## Claims checked and found sound
- Hash chain: each event is hashed over RFC 8785 bytes with `event_hash` set to null, and sequence and `prev_hash` are
  linked. `final_ledger_hash`, `event_count` and `artifact_hashes` are inside the signed manifest.
- Signature: the key id and algorithm are written into the manifest before signing. Revoked keys fail. A bundle that
  declares itself signed but has no envelope fails. The `verify-bundle` CLI refuses to run without `--public-key` or
  `--allow-unsigned`. A derived view also requires the source signature.
- Canonicalisation: keys are sorted by UTF-16 code units, non-finite numbers are rejected, booleans are handled before
  integers, and numbers are formatted as ECMAScript does.
- Approval tokens are held by the server and compared by exact equality. They are checked against the session,
  generation and assessment epochs and deleted in the same transaction as `playback.released`. Audio is hash-checked
  before release.
- Roles: reviewers may only GET or HEAD, plus the regex allow-list for claims, decisions and policy approvals.
  Restricted diagnostics, provider balances, Twilio configuration and key rotation are operator-only. WebSocket tickets
  are single-use, bound to a run, and checked against origin.
- Restricted diagnostics are not exported and are deleted when retention tombstones the event. Native provider payloads
  are stored as hashes only.
- Telephone artifact paths are protected against traversal (a 32-hex call id and a fixed allow-list of file names).
- A bank `NOT_FOUND` is recorded as `tool.denied`, not `tool.completed`, so it cannot count towards task completion.
- The Wilson interval, the Holm step-down and the two-sided exact McNemar formulas are correct.
- The PostgreSQL append-only trigger only allows an update that tombstones a row and keeps its hash and linkage.

## Open questions (need credentials or production data)
1. Is first-audio time comparable across adapters? Each adapter stamps the time at its callback, but the gap between a
   frame arriving on the socket and that callback differs by SDK (Nova's receive pump, Gemini's SDK iterator). This can
   only be measured with live sessions.
2. 9 December run notes: the claim that PolyAI "divides by 1,000" rests on ASR text. The audio would be needed to rule
   out an ASR or normalisation artefact. PolyAI shares the OpenAI Realtime tool-output path, so a Nova comparison does
   not isolate the adapter.
3. The SQLite lock is per process (`Database.lock`). If the API and MCP server ever share one SQLite file, concurrent
   appends depend only on SQLite's own locking. This was not tested; PostgreSQL is the supported multi-process path.
4. Does a provider transcript containing `\u0000` (rejected by PostgreSQL JSONB) fail the run closed, as intended, or
   show up as a provider failure? This needs PostgreSQL.
