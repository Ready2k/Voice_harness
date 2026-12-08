# Phase 6B spec: runtime evaluation (proposed 2026-12-08)

Status: proposal, nothing built. Runs beside the Phase 6 transport study (`PHASE6_SPEC.md`) and shares none of its gates.
Basis: `docs/RUNTIME_PERFORMANCE_REVIEW.md`. **This workstream does not adopt Rust.** It tests whether Python, once its
defects are fixed, meets the need, and states what evidence would reopen the question.

## Hypotheses

| ID | Hypothesis | Falsified if |
|---|---|---|
| H1 | The Nova end-of-speech bias is caused by the input pump | after pacing is fixed, live `userSpeechEnd` delay still rises more than 10 ms per second of utterance |
| H2 | Keeping audio out of run state cuts release-path persistence cost by at least half at 2 MB of held audio | transaction p95 improves by less than 50% |
| H3 | With H2 and an off-loop writer, one process keeps first-audio error under 10 ms and loop lag max under 250 ms at 24 live runs | either bound is missed in 2 of 5 runs |
| H4 | Worker processes scale the turn path near-linearly to 4 | 4 processes give less than 2.5x one process |

## Scope and exclusions

In scope: pacing loops, persistence layout, writer threading, benchmark method, optionally worker processes.
Excluded: Rust, Go or C++ code; changes to policy, approval, playback gate semantics, evidence format or API contracts;
WebRTC (Phase 6); free-threaded Python until `psycopg-binary` and all locked dependencies ship free-threaded wheels.

## Baseline methodology

Freeze a baseline on the target commit before any change: the ladder, live-runner replay, WebSocket ladder and Nova
pacing test from the review, 5 repetitions each, median and range, environment recorded. Steady-state rate only (no
warm-up in the denominator). Server and load generator in separate processes.

## Stages, candidates and gates

| Stage | Work | Effort [E] | Go / no-go |
|---|---|---|---|
| S0 | Fix benchmark arithmetic; promote replay and pacing checks into `scripts/` and tests | 2-3 days | A planted fixed-sleep pump and a planted 40 ms timestamp delay are both detected; a null run is clean |
| S1 | Deadline pacing for Nova, telephone and caller senders | 2-3 days | Lag under 40 ms at 8 s; senders within 1% of real time. Then, with an approved spend, a Nova live re-run tests H1 |
| S2 | PCM out of run state, behind `HARNESS_UNIT_AUDIO_STORE` | 1-2 weeks | H2 holds and every safety gate below passes; otherwise remove the flag and keep the current layout |
| S3 | Ordered per-run writer | 1-2 weeks | H3 holds; chaos tests unchanged |
| S4 | Worker processes on PostgreSQL | 2-3 weeks | **Start only if a requirement above 24 concurrent runs is written down.** H4 holds; single-use and isolation tests pass across processes |
| S5 | Decision record | 1 day | Update the review's ADR with results |

## Proof-of-concept design (S2)

- New store keyed by `(run_id, audio_sha256)`, inserted in the same transaction as the approval unit.
- Unit state keeps hash, byte count, range and epochs; no bytes.
- `release_audio` reads the bytes, recomputes SHA-256, and raises (fail closed) on absence or mismatch.
- Headless runs delete bytes after release; runs with a playback client delete on acknowledgement.
- Retention purge, preservation holds and recovery cover the new store.
- Existing exports and event contracts are unchanged.

## Acceptance criteria

Section 16 of the review.

## Safety and evidence regression tests

Required at every stage, on SQLite and PostgreSQL:

- `make test` and `make chaos-postgres` pass; contracts show no drift.
- Reproducibility digests for the built-in scenarios are unchanged.
- Bundles exported before the change still verify; new ones verify offline with signature.
- New tests: missing or altered audio bytes block release; an evidence-write failure between hold and release leaves
  nothing releasable and the token unconsumed; a replayed token fails; interruption revokes queued audio; purge and
  holds behave as before.
- Mutation check for each new guard.

## Rollback

S1: revert the commit; label figures by harness commit, which the manifest already records. S2 and S3: feature flag off;
the new table is additive and old runs are never migrated in place. S4: run one process.

## Effort

About 4-6 engineer-weeks for S0-S3 and 2-3 more for S4 **[E]**. Provider spend only for the S1 live check, with an
operator-approved cap.

## Reopening the runtime question

Only on one of the triggers in the review's ADR (section 17). A native proposal must then name the profiled hot spot,
show byte-exact parity where hashes are involved, and hold no release authority.
