# Runtime performance and Rust architecture review

Date: 2026-12-08. Code reviewed: `main` at `17bce79`. Brief: `docs/RUNTIME_PERFORMANCE_REVIEW_BRIEF.md`.
No production code was changed by the review. No paid provider calls were made.

**Update, 2026-12-08, after the review:** F1, F7 and the load-test half of F2 are fixed in the working tree, with tests. The findings below describe the code at `17bce79`. With the fix, Nova's end-of-speech lag is about 21 ms from 1 to 8 s of speech **[M]**; a live re-run on 8 December confirmed it (`reports/latency-benchmark-2026-12-08.html`). The same pattern in `benchmark.py` is fixed too (`phase1-reference-v2`).

**A second measurement fault, missed by this review, was found in that re-run and fixed:** the scripted runner did not act on a tool call until the caller's 1.2 s of trailing silence had been sent, inflating tool-answer latency for providers that call early (Nova, Gemini and slightly ElevenLabs). The review's statement that concurrency does not bias provider timings still holds; its coverage of harness-added latency was incomplete.

**Further update, 2026-12-08: F4 and F12 are fixed, and a pacing check runs with the tests.** The telephone senders, AI-caller input, ElevenLabs silence feed and barge-in probes now share one deadline pacer (`pacing.py`). `tests/test_pacing.py` drives the telephone, AI-caller, ElevenLabs and GPT-Live senders against slow sends and fails any new loop that sleeps a fixed time after sending; before the fix the telephone senders took about 30% longer than the audio under a 5 ms send cost. The evidence write stays on the telephone send loop (F5): the schedule now absorbs it. No call was placed, so the effect at the far end is unmeasured.

**The check work also found a fault introduced by the tool-call fix above:** ElevenLabs started its silence feed as speech ended, while the runner was still streaming trailing silence, so it received about twice real time. That could make its first-audio time look better. It is fixed. The 8 December re-run did not include ElevenLabs, so no published figure is affected.

**Further update, 2026-12-08: F6 and F8 are improved; F5 is only partly addressed.** A commit now rewrites run state and projection rows only when they changed, the chain head is read once per commit, and the audio WebSocket checks the ledger every 50 ms (and after each control message) instead of before every frame. Evidence format, gate logic and contracts are unchanged. Single runs on the same host and method as section 5 **[M]**:

| Measure | Before | After |
|---|---:|---:|
| WebSocket, 16 sessions: round trip p95 | 1,014 ms | 8 ms |
| WebSocket, 24 sessions: frames accepted / p95 | 54% / 1,809 ms | 100% / 21 ms |
| Turn path, 36 sessions: delivered / offered | 89% | 98% |
| Turn path, 50 sessions: delivered / offered | 60% | 73% |
| Live replay, 6 runs: longest loop stall, SQLite / PostgreSQL | 184 / 195 ms | 132 / 146 ms |
| Live replay, 24 runs: longest loop stall, SQLite / PostgreSQL | 626 / 1,013 ms | 548 / 331 ms |

- **Cost:** at 5 and 10 WebSocket sessions the median round trip rose from about 3 ms to 6-8 ms (three alternating runs of the poll change). Keeping the CPUs busy closed about half the gap; the rest is unexplained. A release or stop raised from outside the socket now arrives within 50 ms rather than at the next frame.
- **F5 remains open.** Stalls still exceed the section 16 bounds (100 ms at 6 runs, 250 ms at 24). On SQLite the loop threads queue on the one in-process lock (`Database.connection`); on PostgreSQL they wait on synchronous statements. The remaining large cost is held audio in run state (F3), which the review's earlier trial showed roughly halves SQLite stalls. SQLite write-ahead logging was tried and made stalls worse. A writer thread was not built: assessment, release and interruption rely on running without interleaving on the loop, so moving them needs its own design.

**Further update, 2026-12-08: F3 is fixed, which also takes most of F5.** Held reply audio moved from run state to `harness_unit_audio`, written and deleted in the same transaction as the unit. State keeps only a marker, so every discard path is unchanged. Release re-checks the SHA-256 and refuses on missing or altered bytes, leaving the token unconsumed. Runs stored the old way are moved on their next commit; rolling the code back would leave audio held by newer runs unreleasable, not released. This was built without the feature flag the Phase 6B spec proposed. Single runs **[M]**:

| Measure | Before | After |
|---|---:|---:|
| Commit p95 with 2 MB held, state change, SQLite / PostgreSQL | 9.5 / 15.4 ms | 1.2 / 1.5 ms |
| Live replay, run state size | 1,004 KB | 4 KB |
| Live replay, 6 runs: longest loop stall, SQLite / PostgreSQL | 139 / 127 ms | 116 / 131 ms |
| Live replay, 24 runs: longest loop stall, SQLite / PostgreSQL | 698 / 491 ms | 185 / 205 ms |

The Phase 6B H2 gate (at least 50% faster) is met. For F5, the section 16 bound on the longest stall is now met at 24 runs (under 250 ms) but not at 6 (under 100 ms). The writer thread remains unbuilt.

**Further update, 2026-12-08: the low findings are closed.**
- **F9:** live transcription uses one pooled client per process. The latency effect is unmeasured (it needs paid calls).
- **F10:** `degrade()` is vectorised and byte-identical to the original, so no profile version changes: 49 ms to 3 ms for 8 s of audio **[M]**. `tests/test_low_findings.py` keeps the original as a reference.
- **F11:** the artifact sweep stopped rewriting unchanged state with the F8 change. The metadata sweep now reads one record, not all of them, until a run's oldest reaches the retention period: 169 ms to 20 ms for 100 runs of 250 events **[M]**.
- **F13:** hashing no longer deep-copies the event (0.053 to 0.048 ms per event **[M]**). Canonical bytes and ledger hashes are unchanged; no native canonicaliser.
- **F14:** disclosed. Bake-off reports that mix Nova or Gemini with 24 kHz providers now state the delay.

**Evidence tags used for every performance figure**

| Tag | Meaning |
|---|---|
| **[M]** | Measured during this review |
| **[P]** | Measured previously and read from a repository artifact or local ledger |
| **[E]** | Estimated from measurements; assumptions stated |
| **[H]** | Hypothesis, not tested |

A tag in a table caption or column applies to every figure under it.

---

## 1. Executive summary

**Do not introduce Rust. Fix three Python defects, then change how run state is persisted.**

1. **The Nova Sonic adapter inflates Nova's measured latency.** Its audio pump sleeps a fixed 20 ms after each send, so it drains slower than real time. End of speech reaches Nova 59 ms late for a 1 s utterance and 265 ms late for 8 s **[M]**. Production ledgers show the same: Nova's end-of-speech delay grows 44 ms per second of utterance (n=459) while OpenAI Realtime, xAI and Gemini stay between -4 and +3 ms/s **[P]**. On the 31 October latency benchmark, Nova's plain-turn median of 1,442 ms would be about 1,100 to 1,240 ms without the lag **[E]**, which can change its rank from third to first or second. A scratch deadline-paced pump holds the lag flat at about 20 ms **[M]**.
2. **The "24-session limit" is mostly a measurement artefact.** The load test divides measured turns by an elapsed time that includes warm-up turns. At 24 sessions the highest possible score is 83% (50 of 60 turns), and the reported 82% is that. In steady state on PostgreSQL 24 sessions deliver 100% of offered load **[M]**. On host SQLite they deliver 87-88% (three 10 s runs with the corrected calculation), so there the shortfall is partly real; 12 sessions deliver 99.9% **[M]**.
3. **A real ceiling exists higher up and it is the GIL.** The load-test turn path saturates at about 1,500 turns/s per process, between 24 and 36 sessions **[M]**. The same interpreter, code and database go from about 1,100 to 2,700-5,000 turns/s when the GIL is turned off **[M]**.
4. **Concurrency does not skew provider timings at bake-off scale.** With up to 24 concurrent live runs, the harness's first-audio timestamp error stayed below 2 ms at p95 **[M]**, against provider latencies of 1.1 to 2.1 s **[P]**.
5. **The dominant harness cost is a design choice, not the language.** Released reply audio stays as base64 inside the run-state JSON, and every ledger transaction rewrites that JSON. One two-turn run writes 11.8 MB of state to record 0.77 MB of audio **[M]**. Real run states are 574 KB at the median and 2.1 MB at the maximum **[P]**.
6. **Audio processing is already native and negligible.** Resampling 100 ms takes 0.023 ms and processing one provider audio event takes 0.02 ms **[M]**. A Rust media engine would optimise the cheapest part of the system.

## 2. Current architecture assessment

### Execution model (verified against code)

| Aspect | Actual behaviour |
|---|---|
| Process | One Python process (`uvicorn.run`, no workers) |
| API | FastAPI on one asyncio loop; DB work partly via `to_thread`, partly inline (`api.py:1102`, `1125`, `1289`, `1328`, `1340`) |
| Run execution | `ThreadPoolExecutor(max_workers=10)` (`api.py:101`); each live run calls `asyncio.run` in its own thread, so one event loop per run |
| Bake-off concurrency | Capped at 6 (`api.py:178`) |
| Tool execution | One MCP server subprocess per run (`mcp_gateway.py:24-35`); start-up 304 ms median **[M]** |
| Nova | Extra Node subprocess per session, JSON lines over pipes |
| Persistence | Synchronous. SQLite: one process-wide `RLock` and a new connection per transaction (`storage.py:43,94-95`). PostgreSQL: pool of 1 to 20 (`storage.py:31`) |
| Where live bake-offs run | On the macOS host with SQLite (`make serve-live`), not in Compose |
| ASR | External HTTP, in `to_thread`, at most 2 at once per run |

### Documentation checked against code

| Claim | Finding |
|---|---|
| `PHASE5_STATUS.md`: at 24 sessions the harness delivers 82% of offered turns, so the limit is single-process serialisation | **Wrong as measured** (section 6). The conclusion that a per-process serialisation limit exists is right, but it starts above 24 sessions |
| `PHASE5_STATUS.md`: keep concurrency at or below 12 sessions per process | Safe but based on the artefact. Measured live-runner timestamps are still accurate at 24 **[M]** |
| `PHASE5_STATUS.md`: pacing lag is about 3 ms | True for the load test. Not true for the Nova pump or telephone sender, which it never exercises |
| `PHASE6_SPEC.md`: the delay is on the provider leg, not harness to browser | Supported |
| Spec §18: no Python per-sample loops for audio work | **Violated** by `degrade()` (`live_scenario.py:80-93`) |
| `resample.py` docstring: native libsoxr | Correct |
| `load_test.py` measures the harness turn path | It measures a synthetic path. It does not call `Engine` turns, the API, any adapter or `LiveScenarioRunner`, and its run state stays tiny |

## 3. Critical execution path analysis

### Scripted live run (`LiveScenarioRunner`)

| Step | Where | Runs on | Cost | Affects a measured latency? |
|---|---|---|---|---|
| Synthesise and degrade caller audio | `live_scenario.py:516` | run loop | noise 29 ms, narrowband+noise 34 ms for 5.7 s **[M]** | No (before the stream starts) |
| Stream caller frames, deadline-paced | `live_scenario.py:274-284` | run loop | negligible | Sets the anchor; correct |
| Adapter input pump (Nova) | `nova_sonic.py:299-313` | run loop | **59-265 ms late** **[M]** | **Yes, Nova only** |
| Receive and hash native events | `live_scenario.py:203-214` | run loop | 0.02 ms/event **[M]** | No |
| Flush 100 native events | `live_scenario.py:216-223` | run loop, synchronous | 10-18 ms SQLite, 17-29 ms PostgreSQL **[M]** | Rarely; tail only |
| Hold reply audio | `engine.py:949-1005` | run loop | one transaction, grows with state | Adds to release latency |
| Independent ASR | `live_assessment.py:70-96` | worker thread | external | Release latency |
| Revise, approve, release, record | `live_assessment.py:98-160, 461-487` | run loop | about 6 transactions, 2-13 ms each **[M]** | Release latency |

Whole assessment hold (ASR, checks, approval) on 3 November: p50 581 ms, p95 867 ms, n=1,176 **[P]**.

### API audio WebSocket (`/api/v1/runs/{id}/ws`)

Every inbound 20 ms frame costs an event query, a full state read, a clock-expiry check and a write transaction, each a separate thread hop (`api.py:1153-1270`). This is the only path that persists one ledger event per audio frame.

## 4. Detailed source code findings

Classification columns: Impact (negligible, low, medium, high, critical), Confidence (measured, strongly evidenced, suspected, unknown), Effort (S, M, L), Risk (low, medium, high), Priority (P0-P3).

| ID | Finding | Impact | Confidence | Effort | Risk | Priority |
|---|---|---|---|---|---|---|
| F1 | Nova pump drifts behind real time | critical | measured | S | low | P0 |
| F2 | Load-test and benchmark throughput include warm-up time | high | measured | S | low | P0 |
| F3 | Reply PCM retained in run state and rewritten on every transaction | high | measured | M | medium | P1 |
| F4 | Telephone senders pace slower than real time | high | strongly evidenced | S | low | P1 |
| F5 | Synchronous persistence on real-time event loops | medium | measured | M | medium | P2 |
| F6 | API audio WebSocket collapses between 16 and 24 sessions | medium | measured | M | medium | P2 |
| F7 | Nova pump splices silence into speech | medium | measured | S | low | P0 (with F1) |
| F8 | GIL ceiling in the persistence path | medium | measured | M | medium | P2 |
| F9 | New HTTP client for every ASR call, never closed | low | suspected | S | low | P2 |
| F10 | Per-sample Python loops in `degrade()` | low | measured | S | medium | P2 |
| F11 | Retention sweep rewrites run state even when nothing expires | low | suspected | S | low | P3 |
| F12 | Other fixed-sleep pacing loops | low | strongly evidenced | S | low | P3 |
| F13 | Event construction and hashing overhead | low | measured | M | high | P3 |
| F14 | Nova and Gemini 16 kHz resampler holds audio in bursts | negligible | measured/estimated | S | low | P3 |

### F1 and F7: Nova input pump (confirmed)

- **File:** `src/voice_harness/adapters/nova_sonic.py:299-313`, `NovaSonicAdapter._pump_loop`.
- **Issue:** `await asyncio.sleep(self.pump_interval_s)` runs after each send, so the period is 20 ms plus send time plus timer overshoot (20.7 ms mean **[M]**). The caller feeds on a drift-free schedule, so audio queues in `_audio_buf`. Line 306 also zero-pads a partial frame; the streaming resampler emits 0 or about 980 bytes per 960-byte input **[M]**, so 16.5 ms of silence lands inside each utterance **[M]**.
- **Measured on the host, 3 repetitions per length:**

| Speech length | 1 s | 3 s | 5 s | 8 s |
|---|---:|---:|---:|---:|
| Current pump, end-of-speech lag **[M]** | 59 ms | 117 ms | 170 ms | 265 ms |
| Scratch deadline-paced pump **[M]** | 21 ms | 21 ms | 19 ms | 20 ms |
| Silence spliced, current / scratch **[M]** | 16.5 / 0 ms | 16.5 / 0 ms | 16.5 / 0 ms | 16.5 / 0 ms |

- **Impact:** every Nova first-audio and endpointing figure from the host is biased upward. `openai_live.py:124-151` already solves the same problem correctly.
- **Fix:** pace against one monotonic schedule; wait briefly for a full frame while caller audio is in flight.
- **Risks:** Nova needs a continuous stream, so keep silence flowing when idle. Past and new Nova latency figures are not comparable.
- **Measure:** the fake-transport test above as a unit test with a lag bound; then the ledger slope of `userSpeechEnd` delay against utterance length should be near zero on a live re-run.

### F2: throughput arithmetic (confirmed)

- **File:** `load_test.py:37,69,84`; same pattern in `benchmark.py:86,187,223`.
- **Issue:** `len(latencies) / elapsed` counts only post-warm-up turns but `elapsed` includes warm-up. The ceiling is `turns/(turns+10)`: 99% at 1 session, 94% at 6, 89% at 12, 83% at 24.
- **Fix:** rate each session over its own measured window; run at least 20 s per step; report error against offered load.
- **Risks:** `perf_gate` baselines compare p95 latency, so check whether any consumer reads the throughput field before changing it. Keep `artifacts/phase5-load-2026-10-29.json` as it is and annotate in prose.

### F3: audio inside run state (confirmed)

- **File:** `engine.py:1005` (`hold_audio` stores base64 PCM), `1284-1309` (`release_audio` keeps it), `storage.py:158,164-166` (every transaction decodes, deep-copies and rewrites the whole state).
- **Why it persists:** PCM is dropped on playback acknowledgement (`engine.py:1321`). Headless live runs never acknowledge, so it stays until the retention purge.
- **Measured, one transaction with one event [M]:**

| Run-state size | 0 KB | 574 KB | 1,160 KB | 2,100 KB | 5,000 KB |
|---|---:|---:|---:|---:|---:|
| SQLite, host | 0.8 ms | 2.4 ms | 3.7 ms | 8.3 ms | 14.1 ms |
| PostgreSQL, container | 1.6 ms | 4.9 ms | 7.6 ms | 12.6 ms | 28.1 ms |

- `harness_runs` is 458 MB of the 964 MB 3 November ledger **[P]**. Manual sessions allow up to 900 s of pending audio (`manual_session.py`, `MANUAL_LIMITS`), so state can grow far larger **[E]**.
- **Fix:** store pending PCM outside the state document (a `harness_unit_audio` table or content-addressed object written in the same transaction), referenced by `audio_sha256`; delete on release for runs with no playback client.
- **Risks (why medium):** touches approval units, fail-closed behaviour and retention. Release must verify the hash of the bytes it reads and fail closed if they are missing. `evidence.purge` and AC-15 tests must follow.
- **Measure:** state bytes written per run; transaction p95 against audio held.
- **Note:** removing PCM in a scratch replay did **not** change first-audio accuracy **[M]**. The benefit is release latency, disk growth and head-room, not provider timing.

### F4: telephone pacing (strongly evidenced)

- **File:** `telephony_demo.py:811-825` (`native_sender`), `1137-1160` (`play_phrase`); `events.py:141-160` (`Ledger.append` with `fsync`).
- **Issue:** sleep of one full frame after send, capture and (native mode) an `fsync`'d ledger append on the loop.
- **Measured:** a replica of the same per-frame work and sleep order ran 9.4-9.8% slower than real time on the host **[M]**; blocking work p50 0.9 ms, p95 1.4 ms **[M]**. The replica was not the telephone class itself, and no call was placed.
- **Impact:** likely small gaps in audio at the far end and a stretched "sent" timeline **[H]**.
- **Fix:** deadline pacing; move the ledger append off the send loop while keeping "no audio sent if evidence cannot be written".
- **Risks:** barge-in clearing depends on queue and epoch checks; keep them per frame.
- **Measure:** wall time against audio duration; Twilio mark round-trip.

### F5: synchronous persistence on event loops

- **File:** `live_scenario.py:198,221,226,239,302`, `live_assessment.py:116,426,461-526`, `mcp_gateway.py:41`, `api.py:1102,1289,1328,1340`.
- **Measured:** in the replay, loop stalls reached 41 ms at 1 run, 183 ms at 6, 387 ms at 12 and 666 ms at 24 (maximum values; p99 stayed at 2 ms or less in the clean scenario) **[M]**. The maxima were not attributed to a specific call **[H]**: likely a burst of commits contending on the SQLite lock.
- **Fix:** one ordered writer per run on a dedicated thread, with the caller awaiting durability. Do **not** make evidence writes fire-and-forget.
- **Risk:** reordering would break the hash chain; cancellation must not abandon a write that gates a release.

### F6: API audio WebSocket

- **File:** `api.py:1153-1270`; `inbound_queue.py:34-70`.

| Sessions (50 frames/s each), round trip **[M]** | 1 | 5 | 10 | 16 | 24 | 50 |
|---|---:|---:|---:|---:|---:|---:|
| PostgreSQL p95 (ms) | 9.7 | 5.3 | 4.4 | 5.8 | 1,928 | 1,912 |
| PostgreSQL frames accepted | 100% | 100% | 100% | 100% | 77% | 8% |
| SQLite host p95 (ms) | 5.2 | 3.1 | 1.6 | not run | 1,860 | 1,934 |
| SQLite host frames accepted | 100% | 100% | 100% | not run | 31% | 5% |

The server fails closed correctly (`AUDIO_BACKPRESSURE`). uvloop gave the same collapse at 24 and a worse p95 at 16 (15.4 ms against 5.8 ms, one run each) **[M]**.
- **Fix:** poll the ledger only on change or on a timer, not per message; combine the reads; batch per-frame events if the evidence contract allows.
- **Risk:** revoke and stop messages are delivered by that poll, so interruption latency must be re-tested.

### F9: ASR client per call (confirmed in code, impact untested)

`asr.py:127` creates `httpx.Client(timeout=30)` when none is injected, which is the production case, and never closes it. Each reply pays a new TCP and TLS handshake, perhaps 50-150 ms of release latency **[H]**. Reuse one client per process. Measuring this needs a live or local TLS endpoint.

### F10: `degrade()`

29-43 ms of blocking Python per utterance against about 0.6 ms for a NumPy equivalent **[M]**. It runs before streaming, so it does not bias latency. A NumPy version uses a different random generator and **changes the audio bytes**, breaking comparability with published noisy-line runs. Do it only with a versioned audio-profile id, or leave it.

### F11 to F14

- **F11:** `api.py:280-299` calls `purge` and `purge_metadata` on 100 runs every 30 s; each opens a transaction that rewrites state (`storage.py:164`). About 2 transactions x 4 ms x 100, near 0.8 s of lock time per 30 s, at the median state size **[E]**. Select only runs with something due.
- **F12:** `interactive_caller.py:79,205` and `elevenlabs_voice.py:258` use the same sleep-after-send pattern. The first stretches AI-caller input; the second sends only silence.
- **F13:** event build plus seal is 0.046 ms; pure-Python RFC 8785 is about 3x `json.dumps` **[M]**. In a SQLite flush profile, `asdict`/deep-copy was 21% and canonical JSON 17% of self time **[M]**. A native canonicaliser would need byte-exact parity or every ledger hash changes. Not worth it.
- **F14:** the 24 to 16 kHz stream resampler emits in roughly 30 ms bursts and retained 7 ms of audio after 1.2 s of input **[M]**, so Nova and Gemini receive audio up to about 30 ms later than 24 kHz providers **[E]**. Disclose rather than change.

### Remediation, risk and measurement for the remaining findings

| ID | Remediation | Main risk | How to measure |
|---|---|---|---|
| F5 | Ordered per-run writer thread | Reordered or lost evidence | Loop-lag p99 and max in the live replay |
| F6 | Event-driven ledger poll, combined reads | Slower revoke/stop delivery | WebSocket ladder; time from interrupt to `playback.stopped` |
| F8 | Fewer statements per transaction; processes if needed (section 6) | Projection drift; cross-process state | Steady-state ladder, turns/s per process |
| F9 | One pooled client | Stale connection errors surfacing as `ASR_TRANSPORT_ERROR` (fails closed) | `adapter_assessment_hold_duration` before and after, paired |
| F10 | Vectorise under a new profile id | Comparability with earlier noisy-line runs | Microbenchmark; audio hash per profile version |
| F11 | Select only runs with due items | Missing a purge or expiry notice | Retention timeline tests; lock time per sweep |
| F12 | Deadline pacing | Very low | Wall time against audio duration |
| F13 | Leave alone | Changes every ledger hash if canonical bytes differ | Microbenchmark; RFC 8785 test vectors |
| F14 | Disclose in bake-off report | None | Output-sample delay per resampler chunk |

### Areas reviewed with no material finding

Playback gate (`playback.py`), mu-law codecs (already vectorised NumPy), `audio_activity.py` (NumPy), adapter queue budgets, garbage collection (maximum pause 0.15 ms in a 2,000-event write **[M]**), browser worklets (copying only), `clock_sync.py` and monotonic clock use. WebRTC is covered by Phase 6 and nothing here changes that plan. Session cancellation and provider-disconnect recovery were read but **not load-tested**.

## 5. Profiling and benchmark results

### Environment

| Item | Value |
|---|---|
| Hardware | Apple M4 Pro, 12 cores (8 performance, 4 efficiency), 24 GiB |
| Host | macOS 27.2.1, Python 3.14.5, SQLite 3.53.2 |
| Containers | OrbStack, Docker 29.8.2, Linux 7.2.12 aarch64; harness 8 CPUs and 1 GiB (2 CPUs where stated) |
| Container Python | 3.13.16; image dependencies identical to `requirements.lock` |
| Libraries | psycopg 3.3.6, psycopg-pool 3.3.3, numpy 2.5.4, soxr 1.1.0, uvicorn 0.54.0, websockets 17.2; no uvloop |
| Database | PostgreSQL 17.11, throwaway container, `fsync=on`, `synchronous_commit=on` |
| Temporary tools | py-spy, uv, CPython 3.14.10 free-threaded, uvloop; installed in scratch space only |

Host and container Python versions differ, so compare within a table, not across.

### Unmodified load test, 5 repetitions [M]

| Sessions | Turn p95 range (ms) | Pacing lag p95 range (ms) | Reported throughput | Ceiling from warm-up |
|---|---|---|---:|---:|
| 1 | 6.2-6.5 | 6.2-6.6 | 99% | 99% |
| 6 | 7.5-8.3 | 5.3-5.5 | 94% | 94% |
| 12 | 9.4-10.6 | 4.3-4.6 (one run 59.4) | 89% | 89% |
| 24 | 6.5-9.8 | 3.3-3.7 | 82% | 83% |

No run found a knee. The original 20.5 ms and 17.0 ms at 24 sessions **[P]** did not reproduce in these five.

### Steady-state ladder, load-test turn path, PostgreSQL [M]

50 turns/s per session offered. 1 to 24 sessions: 1,000 turns each; 36 and above: 500 turns each; 10 warm-up turns. One run per row.

| Sessions | Turn p50/p95/p99 (ms) | Pacing lag p50/p95/p99 (ms) | Delivered | CPU cores | Peak RSS (MB) |
|---:|---|---|---:|---:|---:|
| 1 | 4.7 / 6.6 / 8.5 | 3.5 / 6.2 / 7.1 | 100% | 0.10 | 67 |
| 6 | 5.6 / 7.8 / 9.6 | 3.4 / 5.6 / 6.5 | 100% | 0.29 | 69 |
| 12 | 6.4 / 9.0 / 10.3 | 1.3 / 2.8 / 3.4 | 100% | 0.47 | 72 |
| 24 | 3.6 / 6.1 / 8.7 | 0.6 / 2.7 / 3.3 | 100% | 0.49 | 77 |
| 36 | 20.6 / 28.2 / 40.3 | 1,165 / 1,466 / 1,532 | 88% | 1.14 | 79 |
| 50 | 29.4 / 40.7 / 253 | 2,788 / 6,499 / 6,945 | 59% | 0.99 | 84 |
| 100 | 61.5 / 74.5 / 301 | 12,053 / 22,775 / 23,622 | 30% | 0.96 | 98 |
| 250 | 155 / 172 / 408 | 35,955 / 67,166 / 70,700 | 13% | 1.01 | 124 |
| 500 | 303 / 638 / 1,026 | 79,743 / 156,721 / 163,177 | 6% | 0.93 | 198 |

Variance: that batch ran 24 sessions three times (the table shows the first); one repeat had pacing lag p95 of 302 ms (still 100% delivered), and other 36-session runs delivered 88% to 100%. Treat the knee as "somewhere from 24 to 50", not an exact number. RSS grew about 0.26 MB per session on this path **[E]**.

### Live-runner replay, SQLite on host [M]

Real `LiveScenarioRunner`, engine, MCP gateway and assessment with a scripted provider (8 s reply, 100 ms deltas every 40 ms) and instant scripted ASR. One thread and loop per run, as in the API. 2 turns, one run per cell, `happy-balance-clean-001`.

| Concurrent runs | First-audio timestamp error p50/p95 (ms) | All-event error p99/max (ms) | Loop lag p99/max (ms) | CPU cores |
|---:|---|---|---|---:|
| 1 | 1.4 / 1.4 | 1.6 / 30 | 0.8 / 41 | 0.02 |
| 6 | 0.6 / 1.2 | 33 / 87 | 0.9 / 183 | 0.11 |
| 12 | 0.6 / 1.0 | 59 / 127 | 1.4 / 387 | 0.22 |
| 24 | 0.6 / 1.0 | 43 / 143 | 2.0 / 666 | 0.41 |

Every reply was approved and released. The noisy-line scenario gave the same first-audio result (p95 at most 1.2 ms). Limits: no TLS, WebSocket decompression, real ASR or judge traffic, so real runs carry somewhat more CPU **[H]**.

### Not measured

Runs of 50+ concurrent **live** or API sessions with PostgreSQL beyond the tables above; memory per live session; recovery from provider disconnects under load; slow-consumer behaviour beyond the WebSocket overrun; Linux x86; Scalene and tracemalloc (cProfile and py-spy were used).

### Existing tests

Host suite with SQLite: 1,212 tests, 1 failure, 8 skipped, 259 s **[M]**. The failure is `test_openai_live_adapter...test_registry_and_transport_are_distinct_from_realtime`: it expects a `verified` capability report, and the OpenAI Live report expired on 2026-11-05. It is date-dependent and not caused by this review, which changed no code. The Compose/PostgreSQL suite, browser tests and `make perf-gate` were not run.

Consequence for the Nova re-run: capability reports must be re-probed first (`PHASE5_STATUS.md`, carried-over items), or live runs are labelled `diagnostic_unverified`.

## 6. Root cause of the scaling limitation

### Part 1: the reported shortfall at 24 sessions

Arithmetic artefact (F2). The latency spike in the single 29 October run did not recur in five repetitions; its cause **cannot be determined** from the saved artifact, which holds no stage timings or pool statistics. A transient host or database stall is the likeliest explanation **[H]**, consistent with the one outlier seen here.

### Part 2: the real ceiling above 24 sessions

One factor changed at a time, same container and database:

| Candidate cause | Experiment **[M]** | Result | Verdict |
|---|---|---|---|
| Connection pool of 20 | pool of 100 | 36/50 sessions: 94%/63% against 100%/75% baseline | Not the limit |
| Disk commit | `synchronous_commit=off` | 92%/70% | Not the limit |
| Container CPU quota | 2 CPUs instead of 8 | 94% at 36, same shape | Not the limit |
| Database server CPU | `docker stats` at 50 sessions | PostgreSQL 54% of one core, harness 126% | Not the limit |
| Non-database turn work, pacing | persistence removed | 500 sessions deliver 99% | Not the limit |
| One Python process | 4 processes | 100% at 50, 87% at 100 (about 4,300 turns/s) | **Limit is per process** |
| GIL | free-threaded 3.14, `PYTHON_GIL=1` vs `0`, 3 repetitions | at 50 sessions 41-48% vs 98-100%; at 100: 17-21% vs 54-100% | **GIL confirmed** |
| GIL switch interval | 0.5 ms vs 50 ms | about 1,700 vs 1,370 turns/s | Supports lock hand-off |

PostgreSQL wait states at saturation: 53% of samples `idle in transaction / ClientRead` (server waiting for Python to send the next statement), 30% WAL write or sync, 15% idle **[M]**. The WAL waits are not binding, because turning synchronous commit off changed nothing.

**Conclusion:** the limiting resource is the interpreter lock of the single harness process, contended by many threads each making several short, synchronous database round trips per transaction. GIL-holding samples split into psycopg and pool 37-45%, event build and hashing 25-27%, load-test loop 15-24%, state handling 11-13% **[M]**.

Two caveats. The free-threaded test used pure-Python psycopg because `psycopg-binary` 3.3.6 has no free-threaded wheel, so its absolute rates are not comparable with the production stack. And py-spy attributed GIL ownership to only about 20-25% of wall time, which does not by itself show saturation; the on/off control is the evidence, and py-spy is used only for the relative split.

## 7. Python optimisation opportunities

In order of value:

1. Deadline-pace the Nova pump (F1, F7).
2. Correct the benchmark arithmetic and add a live-path timing test to the perf gate (F2).
3. Move PCM out of run state (F3).
4. Deadline-pace telephone and caller senders (F4, F12).
5. Reuse the ASR client (F9).
6. Ordered off-loop writer per run (F5).
7. Cheaper WebSocket poll and fewer round trips per transaction (F6, F8): pipeline statements, skip unchanged projection upserts (`storage.py:167-216` upserts every call, unit and confirmation on every commit), drop the redundant deep copy of freshly decoded state (`storage.py:158`).
8. If more throughput is ever needed: run several worker processes. This needs work first: `live_tasks`, `jobs`, `manual_bridges` and `tickets` are in-process dictionaries, and SQLite serialises across processes too, so multi-process means PostgreSQL.

Not recommended: uvloop (no gain **[M]**); free-threaded Python for now (no `psycopg-binary` wheel); replacing libsoxr or NumPy.

## 8. Rust suitability by component

| Component | Share of cost today | Rust verdict | Reason |
|---|---|---|---|
| Resampling | 0.023 ms / 100 ms **[M]** | No | Already libsoxr |
| mu-law codec, RMS activity | vectorised NumPy | No | Already native |
| Voice activity, DTMF | provider-side or trivial | No | Nothing to move |
| Frame scheduling and pacing | the defects (F1, F4) | No | Wrong loop logic; fixed in Python to about 20 ms **[M]**. Rust with the same logic would drift too |
| Audio buffering | copies of a few hundred KB; base64 round trip of a 20 s unit 1.7 ms **[M]** | No | Problem is where it is stored (F3) |
| Base64, JSON, SHA-256 | 0.02 ms per event; SHA-256 of 960 KB 0.3 ms **[M]** | No | Already C |
| Event construction, RFC 8785 | 0.046 ms per event **[M]** | Not now | Byte-parity risk to the hash chain for a small gain |
| Persistence round trips | the ceiling | No | Cost is the number of statements; PyO3 would need a Rust database layer holding the transaction and policy logic |
| Policy, approvals, playback gate | negligible | **Never as a speed change** | Safety-critical and cheap |

**PyO3 considerations if ever revisited:** releasing the GIL only helps for work large enough to outweigh the boundary crossing; per-20 ms frames are too small. Async interop (Tokio against asyncio) complicates cancellation, which this system depends on. It adds a Rust toolchain, `cargo` lock and audit, per-platform wheels (macOS arm64 and Linux) and a second supply chain. No Rust toolchain is installed on the host, and no Rust prototype was built, so Rust performance claims here are **[H]**.

## 9. Alternative runtime comparison

| Option | Assessment |
|---|---|
| A. Keep Python as is | Throughput is adequate for today's 6-run bake-offs, but **measurement correctness is not** (F1) |
| B. Optimised Python | Fixes every defect found. Recommended |
| C. Parallel Python | Processes: about 3x on the load path **[M]**, needs shared-state work. Free-threading: promising **[M]**, ecosystem not ready |
| D. Python + Rust (PyO3) | Targets components that are already fast |
| E. Standalone Rust (Tokio) media service | Adds an IPC hop and a second place where audio exists, which complicates "nothing bypasses the gate". The approval and ledger path, where the cost is, would still be Python. The Nova Node bridge shows the price of a process boundary: start-up (about 33 ms warm SDK import **[M]**) and a second pump to get right |
| F. Go, C++, Node | Go would suit a rewritten high-concurrency media gateway; no such requirement exists. C++ adds memory-safety risk for no measured need. Node already handles the one SDK Python lacks. None changes the persistence design |

### Decision matrix

Scores 1 (worst) to 5 (best). These are architectural judgements informed by the measurements, not measurements.

| Option | Performance | Scalability | Safety | Maintainability | Ecosystem | Deployment | Cost | Total /35 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A. Retain | 2 | 2 | 4 | 4 | 5 | 5 | 5 | 27 |
| **B. Optimised Python** | 4 | 3 | 4 | 4 | 5 | 5 | 4 | **29** |
| C1. Multi-process | 4 | 4 | 3 | 3 | 5 | 3 | 3 | 25 |
| C2. Free-threaded | 4 | 4 | 3 | 3 | 2 | 3 | 3 | 22 |
| D. PyO3 hybrid | 3 | 3 | 3 | 2 | 4 | 2 | 2 | 19 |
| E. Rust service | 3 | 4 | 2 | 2 | 4 | 1 | 1 | 17 |
| F. Go or other rewrite | 4 | 5 | 2 | 2 | 3 | 2 | 1 | 19 |

## 10. Recommended target architecture

Same language, same process by default, same gate. Changes: audio bytes leave the state document, pacing is deadline-based, and each run has one ordered writer.

```mermaid
flowchart LR
  subgraph today["Today"]
    A1[Adapter + run loop] -->|synchronous transaction| S1[(Run state JSON incl. base64 PCM)]
    A1 --> L1[(Ledger)]
  end
```

```mermaid
flowchart LR
  P[Provider] <--> A[Adapter: deadline-paced pumps]
  A --> R[Run loop: receipt timestamps]
  R -->|await durable| W[Ordered writer, one per run]
  W --> L[(Hash-chained ledger)]
  W --> S[(Small run state: hashes, epochs, tokens)]
  W --> B[(Pending audio by SHA-256)]
  R --> ASR[Independent ASR, pooled client]
  ASR --> G{Engine approval + playback gate}
  B -->|hash verified or fail closed| G
  G --> C[Client]
```

Only if a real need for more than about 24 concurrent runs appears:

```mermaid
flowchart TB
  API[API process] --> Q[(PostgreSQL job queue)]
  Q --> W1[Run worker 1]
  Q --> W2[Run worker 2]
  W1 & W2 --> DB[(PostgreSQL ledger)]
```

## 11. Estimated performance benefits

| Change | Expected benefit | Basis and assumptions |
|---|---|---|
| F1 Nova pump | removes about 40-250 ms of bias for typical utterances | **[M]** on host with fake transport; live effect on Nova's endpointing assumed one-for-one **[E]** |
| F3 PCM out of state | transaction cost at median state 2.4 to 0.8 ms (SQLite); state written per two-turn run from 11.8 MB to under 0.2 MB | transaction **[M]**; volume **[E]** |
| F3 on release latency | about 15-40 ms less per reply | 6-8 transactions at 2-6 ms saved each **[E]** |
| F4 pacing | 10% drift to near zero | **[E]** from the Nova scratch result |
| F9 ASR reuse | 50-150 ms per reply | **[H]** |
| F10 | 30-40 ms per caller turn, not latency-visible | **[M]** |
| Multi-process | about 3x with 4 processes | **[M]** on load path only |

**Amdahl's law.**

- First-audio latency: the harness's own timestamping error is under 2 ms in about 1,400 ms, under 0.15% **[M]/[P]**. Making the harness infinitely fast cannot improve a provider's figure by more than that. F1 is different: it is an added delay, not compute.
- Gated release: the assessment hold is 581 ms p50 **[P]**, mostly external ASR **[H]**, after a reply of several seconds is generated. If local persistence is about 50 ms of a 3 s caller-felt wait **[E]**, a 3x faster runtime saves about 33 ms, near 1%.
- A conversation is paced by speech. Rust would not make a call shorter.

### Business value by use case

| Use case | What helps | What does not |
|---|---|---|
| Single conversation latency | F9, F3 slightly | Rust |
| Provider bake-offs and S2S comparison | **F1 (fairness)** | Throughput work |
| Automated AI customer | F12 | |
| Twilio and IVR testing | F4 | |
| Safety and assurance testing | F3 (head-room), F5 | A second runtime |
| Large synthetic contact-centre load testing | Multi-process or a separate load generator | Hypothetical; no requirement today |
| Infrastructure, portability, maintainability | Staying single-language | |

## 12. Security and assurance implications

| Change | Control at stake | Requirement |
|---|---|---|
| F1, F4, F12 | Evidence of what was sent and when | Recorded timestamps stay at the real send |
| F3 | Immutable approval units, fail-closed, retention | Release reads bytes by hash and refuses on mismatch or absence; written in the same transaction as the unit; purge and holds cover the new store |
| F5 | Evidence-write failure blocks tools and releases; hash-chain order | Caller awaits durability; one writer per run; no fire-and-forget; chaos tests unchanged |
| F6 | Revocation delivery | Revoke and stop latency bounded and tested |
| Multi-process | Single-use tokens, tickets, session isolation | Consumption stays a database constraint; tickets move out of process memory |
| Any native component | Gate bypass | It may transform bytes; it may never hold release authority |

Rust would add a second dependency ecosystem to hash-lock, audit and scan, compiled artefacts to reproduce for two platforms, and `unsafe` review in the FFI layer. For signed, reproducible evidence, that is cost without a measured return.

## 13. Implementation complexity and technical debt

- Small and contained: F1, F2, F4, F9, F12. Days.
- Medium: F3 (schema, engine, retention, tests), F5, F6. One to two weeks each **[E]**.
- Debt noticed on the way: `api.py` (1,417 lines) and `engine.py` (1,643) hold most logic; run state doubles as projection source and blob store; benchmarks do not exercise the live path, which is why F1 survived a "pacing lag" test.

## 14. Prioritised remediation backlog

| P | Item | Findings | Effort | Done when |
|---|---|---|---|---|
| P0 | Fix Nova pacing | F1, F7 | S | Unit test: lag under 40 ms at 8 s, no mid-speech padding; conformance passes |
| P0 | Decide how to label published Nova latency figures, then re-run | F1 | S plus provider spend | Reports annotated; new slope near 0 ms/s |
| P0 | Fix throughput arithmetic and correct `PHASE5_STATUS.md` | F2 | S | Steady-state rate reported; old artifact untouched |
| P1 | Add pacing assertions for every adapter and sender to CI | F1, F4, F12 | S | A planted fixed-sleep pump fails |
| P1 | Deadline-pace telephone senders | F4 | S | Within 1% of real time |
| P1 | PCM out of run state | F3 | M | State under 50 KB for headless runs; safety tests pass |
| P2 | Reuse ASR client | F9 | S | One connection per process |
| P2 | Ordered off-loop writer | F5 | M | No synchronous write on a run loop |
| P2 | WebSocket ingest path | F6 | M | 50 sessions accepted with p95 under 100 ms, if that load is required |
| P2 | Versioned vectorised `degrade` | F10 | S | Spec §18 met; profile id bumped |
| P3 | Retention query, remaining pacing, disclosures | F8, F11-F14 | S | |

## 15. Proposed proof-of-concept scope

No Rust proof of concept. Two Python ones, defined in `docs/PHASE6B_RUNTIME_EVALUATION_SPEC.md`:

1. PCM out of run state, behind a flag.
2. Multi-process run workers on PostgreSQL, **only** if a concurrency requirement above 24 is stated.

## 16. Benchmark and acceptance criteria

Ladder: 1, 6, 12, 24 (current local workload); 50, 100, 250, 500 (hypothetical enterprise load, report only, no pass mark).

Method: open-loop offered load; server and load generator in separate processes; at least 20 s per step after warm-up; 5 repetitions with median and range; same host, image and database; record the environment table in section 5.

| Metric | Acceptance at 6 runs | Acceptance at 24 |
|---|---|---|
| Delivered / offered | at least 99.5% | at least 99% |
| First-audio timestamp error p95 | under 5 ms | under 10 ms |
| Input pacing lag at end of 8 s utterance | under 40 ms every adapter | same |
| Event-loop lag p99 / max | under 5 / 100 ms | under 10 / 250 ms |
| Durable ledger acknowledgement p95 | under 100 ms (spec) | same |
| Dropped or discontinuous frames | 0 | 0, or a typed fail-closed stop |
| Evidence | every bundle verifies | same |
| Safety | `make test` and `make chaos-postgres` pass; verdicts identical to baseline | same |

Also record p50/p95/p99 turn latency and pacing lag, jitter, CPU and memory per session, queue depth, pool wait, start-up and teardown time, and provider-disconnect recovery (not measured in this review).

## 17. Architectural decision record

**ADR: runtime for Voice Harness** (proposed, 2026-12-08)

- **Context:** concern that Python limits performance and measurement accuracy. Spec §18 requires measured bottlenecks before choosing a runtime.
- **Decision:** stay on Python. Fix pacing and measurement defects, then restructure persistence. Do not adopt Rust or another runtime.
- **Evidence:** media processing is native and cheap; the accuracy error found is a loop-logic bug fixed in Python; the throughput limit is above current need and comes from the persistence design plus one process.
- **Consequences:** one language and supply chain. A per-process ceiling remains; the answer to more load is processes.
- **Revisit when:** a stated requirement exceeds 100 concurrent real-time sessions per host; **or** after F3, F5 and multi-process work a profiled CPU hot spot in harness code still takes over 30% of a core's time at the required load; **or** the harness becomes a media gateway on the caller's audio path.

## 18. Final recommendation

**Optimise Python. Do not introduce Rust, selectively or otherwise, and do not migrate.**

Start with the Nova pump: it is small, it affects a published comparison, and no runtime decision depends on it.

### Open questions for the owner

1. How should the published Nova latency figures (31 October benchmark and pages that quote it) be labelled until a re-run?
2. Is there any real requirement above 6 concurrent live runs? Without one, F6 and multi-process work can wait.
3. Is a re-run budget available to confirm the Nova correction live?
4. Does the telephone gap (F4) match anything heard on pilot calls?

## Reproducing this review

Scripts and raw results are kept in `.local/runtime-review-2026-12-08/` (git-ignored, this machine only). `env.sh` there assumes a scratch path that needs editing. Key scripts: `nova_pacing.py`, `nova_fixed.py`, `slope.py`, `ladder.py`, `ws_ladder.py`, `live_replay.py`, `micro.py`, `misc.py`, `phone_pacing.py`. The ledger analyses read local `.local/**.sqlite` files read-only; those hold synthetic data and are not in git.
