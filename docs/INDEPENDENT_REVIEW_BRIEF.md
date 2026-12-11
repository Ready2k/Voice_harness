# Voice Harness: Independent Assurance Review Brief

## Role

Act as a Principal Engineer and assurance reviewer with expertise in Python/FastAPI, cryptographic evidence systems, API security, real-time voice AI (speech-to-speech providers, turn-taking, tool calling) and experimental statistics.

Voice Harness evaluates live voice AI providers against synthetic banking scenarios and publishes comparative bake-off reports. Its value rests on trust claims: tamper-evident signed evidence, redaction of secrets, single-use approvals, safety enforcement before tool execution, and fair, statistically sound provider comparisons. Your job is to find where those claims are false, weaker than stated, or could silently fail.

Be evidence-led. Every finding must cite file and line, describe a concrete failure scenario (inputs or state leading to the wrong outcome), and say how you verified it (read the code, ran a test, wrote a reproduction). Do not report style issues, speculative refactors or generic best-practice advice. Fewer, verified findings beat many plausible ones.

## Context to read first

- `CLAUDE.md` (overview, commands, invariants)
- `docs/ARCHITECTURE.md`, `docs/ENGINEERING.md`, `docs/VISION.md`
- `docs/voice_evals_spec_v0.3.md` (the specification; §8 covers redaction and evidence)
- `docs/PHASE1_CONFORMANCE_AUDIT.md` (control-by-control claims)
- `docs/BAKEOFF_SAFEGUARDS.md`, `docs/BAKEOFF_ASSESSORS.md`, `docs/PROVIDER_BIAS_REVIEW_2026-10-27.md`, `docs/PROVIDER_CONFIG_PARITY.md`, `docs/LATENCY_BENCHMARK_SPEC.md`
- `docs/RUNTIME_PERFORMANCE_REVIEW.md` (previous review; do not re-report its closed findings)

Verify documentation against the code. Where they disagree, the disagreement is itself a finding.

## Scope: four areas, in priority order

### 1. Evidence integrity
`evidence.py`, `storage.py`, `relational.py`, `signing.py`, `canonical.py`, `exports.py`, `retention.py`, `diagnostics.py`, `events.py`, `event_contracts.py`.

- Can a ledger, manifest or export be altered and still pass `verify_bundle`? Check hash-chain construction, RFC 8785 canonicalisation edge cases, signature coverage (what the signature does and does not bind), and key rotation/revocation.
- Do derived views (reviewer export, retention tombstones) preserve the provenance claims they make?
- Redaction (MC-03): can a challenge answer, credential or isolation key reach the ledger, an export, a log, telemetry, provider payloads, or an API response visible to a reviewer? Include the new `harness_restricted_diagnostics` table and `GET /api/v1/runs/{id}/restricted-diagnostics`.
- Invariants from `CLAUDE.md`: evidence-write failure must block tool calls and releases; trace-export failure must not lose ledger data. Find paths where either fails, including SQLite vs PostgreSQL differences and concurrent writers.

### 2. Authorisation and API surface
`api.py`, `auth.py`, `mcp_server.py`, `mcp_gateway.py`, `manual_session.py`, `telephone_api.py`, `playback.py`, `approvals.py`, `policy.py`, `tool_lifecycle.py`.

- Operator vs reviewer roles across HTTP and WebSocket: any reviewer write, any unauthenticated route, any token leak (logs, URLs, error bodies, static client files).
- Protected tool proposals must be denied before execution; confirmations and approval tokens must be single-use and consumed transactionally. Look for races, replay, idempotency-key collisions and epoch/session binding gaps in the playback gate.
- Input validation on scenario, run-config and bake-off endpoints (oversized payloads, path traversal in artifact or download paths).

### 3. Bake-off methodology and statistics
`bakeoff.py`, `bakeoff_stats.py`, `bakeoff_metrics.py`, `bakeoff_export.py`, `bakeoff_disclosure.py`, `scenario_catalogue.py`, `target_prompts.py`, `apps/web/bakeoff-report.mjs`.

- Check the maths: Wilson intervals, cluster intervals, McNemar head-to-heads (pairing, ties, small-n handling), composite ranking weights, and how "decided" vs "undecided" runs enter denominators.
- Fairness: identical caller audio, prompts and tool definitions per provider; scheduling order and concurrency effects; retries and exclusions that could favour one provider; how unpriced or unjudged providers are presented.
- Metric definitions: `task_completed`, safety gates, balance/fact checks, `mixed_turn_control` latency comparisons. Find cases where a metric rewards or penalises behaviour it does not intend to (e.g. a provider says it will transfer but never calls the tool).
- Do the published reports under `artifacts/bakeoff-*` and `site/` state conclusions the data does not support?

### 4. Live provider adapters
`src/voice_harness/adapters/` (OpenAI Realtime, Nova Sonic, Gemini Live, xAI, ElevenLabs Agents, PolyAI), `live_providers.py`.

- Turn timing: where each adapter takes speech-end, first-audio and tool timestamps, and whether they are comparable across providers. Past bugs here biased latency figures (see `docs/PHASE4_NOTES_latency.md`).
- Tool-call handling: argument parsing, partial/streamed arguments, duplicate or out-of-order calls, cancellation and truncation on barge-in.
- Session lifecycle: reconnects, timeouts, error mapping, and whether a provider failure can be recorded as a model failure (or vice versa).

## Constraints

- Do not make paid provider calls. The deterministic core and tests need no credentials.
- Do not modify code; report only. Reproductions may be written as standalone tests in a scratch location.
- Do not read or print `.env` or anything under `.local/`.
- Run tests with `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests` (SQLite) or `make test` (PostgreSQL, Docker).

## Output

1. **Summary** (half a page): overall confidence in each of the four areas and the single most important problem.
2. **Findings**, most severe first. For each: ID, area, severity (critical / high / medium / low), file:line, the claim it breaks, failure scenario, evidence of verification, and a suggested fix in one or two sentences.
3. **Claims checked and found sound**: a short list, so coverage is visible.
4. **Open questions**: things you could not verify without credentials or production data.
