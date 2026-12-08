# Voice Harness: Runtime Performance and Rust Architecture Assessment

## Role

Act as a Principal Software Architect and Senior Performance Engineer with expertise in Python, Rust, asynchronous programming, real-time audio processing, speech-to-speech AI, WebSockets, WebRTC and high-concurrency distributed systems.

Conduct a detailed, evidence-led review of the entire Voice Harness codebase to determine whether introducing Rust, optimising Python or adopting an alternative runtime would materially improve performance, scalability, reliability and measurement accuracy.

Do not assume Rust is the answer. Challenge the premise and recommend changes only where supported by evidence.

## 1. Understand the existing architecture

Review the entire repository, including source code, dependencies, tests, architecture documentation, historical benchmarks and deployment configurations.

Pay particular attention to:

- `README.md`
- `docs/ARCHITECTURE.md`
- `docs/ENGINEERING.md`
- `docs/PHASE5_STATUS.md`
- `docs/PHASE6_SPEC.md`
- `docs/voice_evals_spec_v0.3.md`
- `docs/LATENCY_BENCHMARK_SPEC.md`
- `artifacts/phase5-load-2026-10-29.json`
- Existing performance baselines and latency reports.

Establish the current architecture, execution model, threading model, asynchronous event loops, process boundaries, dependencies and critical execution paths.

Verify documentation against the actual implementation. Do not assume documentation accurately reflects the latest code.

## 2. Detailed source code review

Inspect the implementation at file, class and function level.

Prioritise:

- `resample.py`
- `audio_activity.py`
- `inbound_queue.py`
- `engine.py`
- `execution.py`
- `playback.py`
- `live_scenario.py`
- `interactive_caller.py`
- `manual_session.py`
- `live_assessment.py`
- `telephony_demo.py`
- `telephone_providers.py`
- `delegate_dialogue.py`
- `benchmark.py`
- `websocket_benchmark.py`
- `load_test.py`
- `clock_*.py`
- `evidence.py`
- `storage.py`
- `relational.py`
- All provider adapters.
- The Nova Sonic Node.js bridge.
- Browser audio processing and AudioWorklet implementation.

Discover additional relevant modules rather than restricting the review to this list.

For every identified performance issue, provide:

- File path and line numbers.
- Relevant function or class.
- Explanation of the issue.
- Whether the issue is confirmed or suspected.
- Expected performance impact.
- Recommended remediation.
- Implementation complexity.
- Associated risks.
- How the improvement can be measured.

## 3. Identify performance bottlenecks

Investigate the following areas:

### CPU and memory

- CPU-intensive Python operations.
- Global Interpreter Lock contention.
- Blocking operations within asynchronous execution paths.
- Excessive memory allocation and copying.
- Garbage collection overhead.
- Audio buffer duplication.
- Unnecessary format conversions.
- JSON and base64 serialisation overhead.
- Opportunities for zero-copy or reduced-copy processing.

### Concurrency

- Event loop contention.
- Single-process serialisation.
- Queue contention and lock contention.
- Task scheduling delays.
- Thread pool saturation.
- Database connection pool limitations.
- Backpressure propagation.
- Slow consumers.
- Head-of-line blocking.
- Cancellation and resource cleanup.
- Opportunities for session-level parallelism.

### Real-time media

- PCM encoding and decoding.
- Audio resampling.
- Voice activity detection.
- Audio frame scheduling.
- Audio pacing and jitter.
- Buffer management.
- Barge-in and interruption handling.
- Twilio media streams.
- Telephony codecs and DTMF handling.
- WebSocket transport overhead.
- Potential WebRTC integration.

### Measurement accuracy

- Timestamp capture points.
- Monotonic clock usage.
- Scheduling delay introduced by the harness.
- Measurement overhead.
- Cross-provider measurement consistency.
- Distinction between provider latency, network latency, policy enforcement latency and harness processing latency.
- Whether increasing concurrency biases provider comparisons.

## 4. Investigate the existing scaling limitation

The Phase 5 load test documented the following results:

| Concurrent sessions | Turn latency p95 | Pacing lag p95 | Throughput | CPU cores used |
|---|---:|---:|---:|---:|
| 1 | 8.5 ms | 3.3 ms | 49/50 | 0.12 |
| 6 | 11.6 ms | 3.0 ms | 283/300 | 0.37 |
| 12 | 8.9 ms | 2.8 ms | 533/600 | 0.34 |
| 24 | 20.5 ms | 17.0 ms | 982/1200 | 0.67 |

Investigate why the harness falls behind at 24 concurrent sessions despite low aggregate CPU utilisation.

Do not accept the existing explanation of single-process serialisation without verification.

Determine whether the bottleneck originates from:

- Python execution and GIL limitations.
- Event loop scheduling.
- Database persistence.
- Synchronous I/O.
- Shared state and locking.
- Audio pacing implementation.
- Instrumentation overhead.
- Benchmark methodology.
- Container resource constraints.
- Another architectural limitation.

Identify the actual limiting resource and explain the evidence supporting the conclusion.

## 5. Execute performance profiling

Where the environment permits, execute the existing benchmarks and introduce temporary, non-invasive profiling instrumentation.

Consider appropriate tools such as:

- py-spy.
- cProfile.
- Scalene.
- tracemalloc.
- asyncio debugging and event loop lag measurement.
- PostgreSQL query and connection pool profiling.
- Operating system CPU, memory and I/O metrics.

Use the existing mock provider and synthetic workloads to avoid external API costs.

Record:

- Hardware and operating system.
- Python version and runtime configuration.
- Container resource limits.
- Dependency versions.
- Benchmark configuration.
- Warm-up periods and sample sizes.
- Repeatability and observed variance.

Distinguish actual measurements from estimates and hypotheses.

Do not fabricate benchmark results if execution is unavailable.

## 6. Evaluate alternative runtime strategies

Compare the following options:

### Option A: Retain existing Python

Maintain the existing implementation and establish whether its performance is sufficient for the intended workload.

### Option B: Optimised Python

Investigate:

- Improved asyncio scheduling.
- uvloop compatibility.
- Reduced serialisation and copying.
- Optimised native libraries.
- NumPy or other suitable audio processing libraries.
- Database and persistence improvements.
- Improved queue and backpressure management.

### Option C: Parallel Python execution

Investigate:

- Multiprocessing.
- Independent session workers.
- Process-level isolation.
- Horizontal scaling.
- Free-threaded Python, subject to dependency compatibility.

### Option D: Hybrid Python and Rust

Investigate a native Rust media-processing engine integrated through PyO3 and Maturin.

Assess suitability for:

- Audio encoding and decoding.
- Resampling.
- Voice activity detection.
- Frame scheduling.
- Audio buffering.
- High-concurrency media processing.
- Reduced-copy buffer handling.
- Telephony media processing.

Evaluate the overhead of crossing the Python/Rust boundary, GIL handling, asynchronous runtime interoperability, cancellation, packaging and deployment.

### Option E: Standalone Rust media service

Evaluate a separately deployable Rust media engine using Tokio.

Consider binary streaming, IPC, gRPC or other appropriate communication mechanisms.

Assess whether introducing a process or network boundary would offset the performance benefits.

### Option F: Alternative languages and runtimes

Consider Go, C++, Node.js and other relevant technologies where they provide a credible advantage.

Do not recommend a language purely on the basis of synthetic language benchmarks.

## 7. Architectural principles and non-negotiable constraints

Voice Harness is an evaluation and assurance platform for real-time voice AI in regulated environments.

Performance improvements must not compromise:

- Independent guardrail enforcement.
- Pre-playback audio approval.
- Immutable approval units.
- Fail-closed behaviour.
- Tool execution authorisation.
- Single-use approval tokens.
- Session isolation.
- Cancellation semantics.
- Deterministic evaluation.
- Provider neutrality.
- Hash-chained evidence.
- Ed25519-signed evidence bundles.
- Reproducibility.
- Auditability.
- Existing security controls.

No native media engine may bypass the playback gate or independently authorise audio release.

Preserve existing API contracts, provider interfaces and evidence formats wherever possible.

Evaluate the impact of Rust on supply-chain security, dependency management, build reproducibility, cross-platform compatibility and operational support.

## 8. Benchmark and scalability strategy

Design a comparative benchmark covering:

- 1 concurrent session.
- 6 concurrent sessions.
- 12 concurrent sessions.
- 24 concurrent sessions.
- 50 concurrent sessions.
- 100 concurrent sessions.
- 250 concurrent sessions.
- 500 concurrent sessions.

Distinguish between the current local evaluation workload and hypothetical future enterprise-scale load testing.

Measure:

- Turn latency p50, p95 and p99.
- Audio pacing lag p50, p95 and p99.
- Event loop scheduling delay.
- Audio jitter.
- Dropped or delayed frames.
- Throughput versus offered workload.
- CPU utilisation per session.
- Memory consumption per session.
- Queue depth.
- Database persistence latency.
- Connection pool contention.
- Startup and teardown latency.
- Recovery from provider disconnects.
- Backpressure and slow-consumer behaviour.
- Evidence integrity.
- Safety enforcement consistency.

Use repeated, controlled experiments with equivalent workloads and clearly defined measurement boundaries.

Where feasible, run baseline experiments during the review. Provide a reproducible methodology for experiments requiring implementation changes.

## 9. Evaluate business and architectural value

Assess whether each proposed improvement would benefit:

- Single-conversation response latency.
- Concurrent provider bake-offs.
- Automated AI customer simulation.
- Twilio and IVR testing.
- Large-scale synthetic contact centre load testing.
- Speech-to-speech model comparisons.
- Voice AI safety and assurance testing.
- Infrastructure efficiency.
- Deployment portability.
- Long-term maintainability.

Distinguish improvements to Voice Harness itself from improvements to the external AI provider or network.

Apply Amdahl's Law where appropriate to estimate realistic end-to-end improvements.

Identify where optimisations would produce negligible customer or engineering value.

## 10. Required deliverables

Create a detailed report at:

`docs/RUNTIME_PERFORMANCE_REVIEW.md`

Include:

1. Executive summary.
2. Current architecture assessment.
3. Critical execution path analysis.
4. Detailed source code findings with file and line references.
5. Profiling and benchmark results.
6. Root cause analysis of existing scaling limitations.
7. Python optimisation opportunities.
8. Rust suitability assessment by component.
9. Alternative runtime comparison.
10. Recommended target architecture with Mermaid diagrams.
11. Estimated performance benefits, with assumptions.
12. Security and assurance implications.
13. Implementation complexity and technical debt assessment.
14. Prioritised remediation backlog.
15. Proposed proof-of-concept scope.
16. Benchmark and acceptance criteria.
17. Architectural decision record.
18. Final recommendation: retain Python, optimise Python, introduce Rust selectively or undertake a wider migration.

For each proposed change, classify:

- Performance impact: negligible, low, medium, high or critical.
- Confidence: measured, strongly evidenced, suspected or unknown.
- Implementation effort: small, medium or large.
- Architectural risk: low, medium or high.
- Priority: P0, P1, P2 or P3.

Include a separate decision matrix comparing all runtime options across performance, scalability, safety, maintainability, ecosystem maturity, deployment complexity and cost.

## 11. Proposed implementation roadmap

If the evidence supports further investigation, create:

`docs/PHASE6B_RUNTIME_EVALUATION_SPEC.md`

Define an independent runtime evaluation workstream alongside the existing Phase 6 transport study.

Include:

- Hypotheses.
- Scope and exclusions.
- Baseline methodology.
- Candidate implementations.
- Proof-of-concept design.
- Measurable acceptance criteria.
- Safety and evidence regression tests.
- Go/no-go decision gates.
- Rollback strategy.
- Estimated engineering effort.

Do not commit to Rust adoption before the evaluation is complete.

## 12. Execution boundaries

This is initially a review and assessment exercise.

You are authorised to:

- Read the entire repository.
- Inspect Git history where relevant.
- Execute existing tests and benchmarks.
- Run local profiling.
- Create isolated, temporary benchmarking scripts.
- Create the requested review and specification documents.

You are not authorised to:

- Rewrite production application code.
- Change existing application behaviour.
- Modify safety or assurance controls.
- Change historical benchmark results.
- Introduce permanent runtime dependencies.
- Execute paid external AI provider calls.
- Expose credentials or secrets.
- Commit or push changes without explicit approval.

If existing uncommitted changes are present, preserve them.

At completion, provide a concise summary of the most important findings, supporting evidence, generated documents, unresolved questions and recommended next steps.

Be rigorous, sceptical and evidence-driven. The objective is to establish whether a runtime change is justified, not to justify a predetermined migration to Rust.
