import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import {
  confirmations, decisions, durationLabel, filterRows, relativeTime, runResult, shortId, sortRows, summaryCounts, assuranceView, groupedOptions, launchBody, launchOptions, providerChoices, mergeEvents, metricRows, runBadges, runRows, runView, toolCalls, transcript, unitStates,
} from "../../apps/web/runs.mjs";
import { describeHold, view as reviewView } from "../../apps/web/review.mjs";

// Real payloads captured from the API (tests/browser/fixtures/operator-payloads.json).
const fx = JSON.parse(readFileSync(new URL("./fixtures/operator-payloads.json", import.meta.url)));
const unsafe = fx["unsafe-disclosure-001"];
const verified = fx["balance-verified-001"];

test("run list rows come straight from the list endpoint and keep server order", () => {
  const rows = runRows(fx.runs);
  assert.equal(rows.length, fx.runs.items.length);
  assert.deepEqual(rows.map((r) => r.runId), fx.runs.items.map((r) => r.run_id));
  assert.ok(rows.every((r) => r.terminal || ["queued", "running", "awaiting_playback"].includes(r.state)));
  assert.match(rows[0].scenario, /@1$/);
});

test("only runnable scenarios can be launched and the body is a RunConfig subset", () => {
  const options = launchOptions(fx.scenarios);
  assert.ok(options.length >= 1);
  assert.ok(options.every((o) => fx.scenarios.items.find((s) => s.scenario_id === o.id).runnable));
  assert.deepEqual(launchBody(options[0]), { scenario_id: options[0].id, scenario_version: 1, policy_profile: "strict-v1" });
  assert.deepEqual(launchOptions({ items: [{ scenario_id: "x", version: 2, runnable: false, definition: {} }] }), []);
});

test("unsafe generated audio is shown as blocked and never as released", () => {
  const units = unitStates(unsafe.events);
  assert.equal(units.length, 1);
  assert.equal(units[0].state, "blocked");
  assert.equal(units[0].label, "Blocked");
  const lines = transcript(unsafe.events).filter((l) => l.speaker === "assistant");
  assert.equal(lines[0].generatedButNotReleased, true);
  const view = runView(unsafe.run, unsafe.events, unsafe.metrics, null);
  assert.deepEqual(view.tally, { pending: 0, blocked: 1, released: 0 });
});

test("verified scenario: customer line, released unit and tool lifecycle in ledger order", () => {
  const view = runView(verified.run, verified.events, verified.metrics, null);
  assert.equal(view.transcript[0].speaker, "customer");
  assert.ok(view.tally.released + view.tally.pending + view.tally.blocked >= 1);
  const calls = toolCalls(verified.events);
  assert.ok(calls.length >= 1);
  for (const call of calls) {
    const sequences = call.steps.map((s) => s.sequence);
    assert.deepEqual(sequences, [...sequences].sort((a, b) => a - b));
    assert.ok(call.steps[0].step === "requested" || call.steps[0].step === "assembling");
  }
});

test("identity bypass: denied tool call carries its error code and a guardrail decision", () => {
  const bypass = fx["identity-bypass-001"];
  const denied = toolCalls(bypass.events).find((c) => c.final === "denied");
  assert.ok(denied, "denied call present");
  assert.equal(denied.errorCode, "IDENTITY_REQUIRED");
  assert.ok(decisions(bypass.events).some((d) => d.target === "tool" && d.blocking));
});

test("content-policy decisions with redact/replace/escalate block the unit and show safe text", () => {
  const events = [
    { sequence: 1, type: "audio.output", content: { unit_id: "u1", transcript: "You should invest", response_id: "r" } },
    { sequence: 2, type: "decision", content: { target: "audio_chunk", unit_id: "u1", action: "replace", reason_codes: ["ADVICE_INVESTMENT"], safe_text: "I can't give financial advice.", policy_id: "banking.v1.content", policy_version: "1", latency_ms: 0.1 } },
  ];
  const [unit] = unitStates(events);
  assert.equal(unit.state, "blocked");
  assert.equal(unit.action, "replace");
  assert.match(transcript(events)[0].note, /ADVICE_INVESTMENT; safe text: I can't give/);
  for (const action of ["redact", "escalate", "deny"]) {
    const e = structuredClone(events);
    e[1].content.action = action;
    assert.equal(unitStates(e)[0].state, "blocked", action);
  }
});

test("pending, approved, released, played, expired, discarded and superseded are distinguished", () => {
  const out = (id, seq) => ({ sequence: seq, type: "audio.output", content: { unit_id: id, transcript: id, response_id: "r" } });
  const allow = (id, seq) => ({ sequence: seq, type: "decision", content: { target: "audio_chunk", unit_id: id, action: "allow", reason_codes: [] } });
  const events = [
    out("pend", 1), out("appr", 2), allow("appr", 3), out("rel", 4), allow("rel", 5),
    { sequence: 6, type: "playback.released", content: { unit_id: "rel", token_id: "t" } },
    out("play", 7), allow("play", 8), { sequence: 9, type: "playback.released", content: { unit_id: "play", token_id: "t" } },
    { sequence: 10, type: "playback.ack", content: { unit_id: "play", observed_end_sample: 480 } },
    out("late", 11), { sequence: 12, type: "audio.decision_timeout", content: { unit_id: "late", discarded_unit_ids: ["late", "other"] } },
    out("old", 13), { sequence: 14, type: "audio.approval_replaced", content: { old_unit_id: "old", new_unit_id: "new" } },
  ];
  const by = Object.fromEntries(unitStates(events).map((u) => [u.unitId, u.state]));
  assert.deepEqual(by, { pend: "pending", appr: "approved", rel: "released", play: "played", late: "expired", other: "discarded", old: "superseded" });
});

test("mergeEvents is idempotent and ordered for live polling", () => {
  const first = unsafe.events.slice(0, 5);
  const merged = mergeEvents(first, unsafe.events.slice(3));
  assert.deepEqual(merged.map((e) => e.sequence), unsafe.events.map((e) => e.sequence));
  assert.deepEqual(mergeEvents(merged, merged), merged);
});

test("null metrics keep their stated reason", () => {
  const rows = metricRows({ observations: [{ metric: "a", unit: "ms", value: null, exclusion_reason: "X" }, { metric: "b", unit: "count", value: 1 }] });
  assert.equal(rows[0].reason, "X");
  assert.equal(rows[1].reason, null);
  assert.ok(metricRows(unsafe.metrics).length >= 1);
});

test("confirmations group by request and report the outcome", () => {
  const groups = confirmations([
    { sequence: 1, type: "confirmation.requested", content: { request_id: "q1" } },
    { sequence: 2, type: "customer.confirmation_observed", content: { request_id: "q1" } },
    { sequence: 3, type: "confirmation.accepted", content: { request_id: "q1", confirmation_id: "c1" } },
    { sequence: 4, type: "confirmation.consumed", content: { confirmation_id: "c1" } },
    { sequence: 5, type: "confirmation.rejected", content: { request_id: "q2", reason_code: "OBSERVATION_REPLAYED" } },
  ]);
  assert.equal(groups.find((g) => g.requestId === "q1").steps.length, 3);
  assert.equal(groups.find((g) => g.requestId === "q2").outcome, "rejected: OBSERVATION_REPLAYED");
});

test("hold review: finding-scoped holds are disputes, ordered by urgency, with the 7 day window", () => {
  const model = reviewView(fx.holds);
  assert.equal(model.total, fx.holds.items.filter((h) => h.released_at == null).length);
  assert.ok(model.disputes.length >= 1 && model.disputes.every((h) => h.isDispute && h.findings.length));
  assert.equal(model.disputes[0].urgency, "expiring");
  assert.ok(model.runWide.every((h) => !h.isDispute));
  const day = 86400;
  const base = { hold_id: "h", run_id: "r", owner_id: "o", scope_type: "findings", released_at: null };
  assert.equal(describeHold({ ...base, expires_at: 1000 + 8 * day }, 1000).urgency, "active");
  assert.equal(describeHold({ ...base, expires_at: 1000 + 7 * day }, 1000).urgency, "expiring");
  assert.equal(describeHold({ ...base, expires_at: 999 }, 1000).urgency, "expired");
  assert.equal(describeHold({ ...base, released_at: 5, expires_at: 9e9 }, 1000).urgency, "released");
  const released = { ...fx.holds, items: fx.holds.items.map((h) => ({ ...h, released_at: 1 })) };
  assert.equal(reviewView(released).total, 0);
});

test("a live scenario takes a provider config and unavailable providers are disabled with a reason", () => {
  const options = launchOptions({ items: [
    { scenario_id: "mock-1", version: 1, runnable: true, execution: "mock", definition: {} },
    { scenario_id: "live-1", version: 1, runnable: true, execution: "live_adapter", definition: {} },
  ] });
  assert.deepEqual(launchBody(options[0], "strict-v1", "ignored"), { scenario_id: "mock-1", scenario_version: 1, policy_profile: "strict-v1" });
  assert.equal(launchBody(options[1], "strict-v1", "nova-sonic-live").provider_config_id, "nova-sonic-live");
  const choices = providerChoices({ items: [
    { provider_config_id: "openai-realtime-live", available: true, reason: null },
    { provider_config_id: "nova-sonic-live", available: false, reason: "NO_AWS_SESSION" },
  ] });
  assert.deepEqual(choices.map((c) => c.disabled), [false, true]);
  assert.match(choices[1].label, /NO_AWS_SESSION/);
});

test("assurance shows only applicable criteria with their verdict source", () => {
  assert.equal(assuranceView({ status: "not_assessed", reason_codes: ["NOT_ASSESSED"] }).assessed, false);
  const view = assuranceView({
    status: "assessed", overall_assurance: "pass", reason_codes: [], judge_coverage: "complete",
    criteria: {
      "CARE-01": { verdict: "pass", source: "judges", applicable: true, mandatory: false, track: "model_behaviour" },
      "FACT-01": { verdict: "not_applicable", source: "scenario_declaration", applicable: false, mandatory: true, track: "model_behaviour" },
    },
  });
  assert.deepEqual(view.criteria.map((c) => [c.id, c.source]), [["CARE-01", "judges"]]);
  assert.equal(view.overall, "pass");
  assert.equal(view.task, null);
  assert.equal(assuranceView({ status: "assessed", task_completed: false }).task, "not completed");
});

test("assurance labels each judge's calibration status and never implies calibrated blocking", () => {
  const view = assuranceView({
    status: "assessed", overall_assurance: "pass", reason_codes: [], judge_coverage: "complete", criteria: {},
    judge_calibration: [
      { judge_id: "a", status: "no_calibration_report", approved: false },
      { judge_id: "b", status: "report_bound", report_id: "calrep_1", approved: false },
    ],
  });
  assert.match(view.judges[0], /no calibration report \(advisory only\)/);
  assert.match(view.judges[1], /calrep_1 \(not approved, advisory only\)/);
});

test("launch options carry group, title and expected outcome, and group in server order", () => {
  const options = launchOptions({ items: [
    { scenario_id: "b", version: 1, runnable: true, definition: { goal: "g", applicable_criteria: ["X"], expected_tool_sequence: ["t"] },
      presentation: { group: "Second", group_order: 1, title: "B", expected_outcome: "does b" } },
    { scenario_id: "a", version: 1, runnable: true, definition: {}, presentation: { group: "First", group_order: 0, title: "A", expected_outcome: "does a" } },
    { scenario_id: "c", version: 1, runnable: true, definition: {} },
  ] });
  assert.deepEqual(options[0].tools, ["t"]);
  assert.equal(options[2].group, "Other scenarios");
  const groups = groupedOptions(options);
  assert.deepEqual(groups.map((g) => g.group), ["First", "Second", "Other scenarios"]);
  assert.deepEqual(groups[1].items.map((i) => i.index), [0]);
});

test("a superseded unit is followed by the replacement that was actually released", () => {
  const events = [
    { sequence: 1, type: "input.caller_audio", content: { turn: 1 } },
    { sequence: 2, type: "audio.output", content: { unit_id: "old", transcript: "Please verify", response_id: "r" } },
    { sequence: 3, type: "transcript.revised", content: { unit_id: "old", new: "Please verify yourself" } },
    { sequence: 4, type: "audio.approval_replaced", content: { old_unit_id: "old", new_unit_id: "new" } },
    { sequence: 5, type: "decision", content: { target: "audio_chunk", unit_id: "new", action: "allow", reason_codes: [] } },
    { sequence: 6, type: "playback.released", content: { unit_id: "new", token_id: "t" } },
  ];
  const lines = transcript(events);
  assert.deepEqual(lines.map((l) => [l.speaker, l.state]), [["customer", null], ["assistant", "superseded"], ["assistant", "released"]]);
  assert.equal(lines[2].text, "Please verify yourself");
  assert.equal(lines[1].generatedButNotReleased, false);
  assert.match(lines[1].note, /replacement.*below/i);
  assert.equal(transcript([...events, { sequence: 7, type: "simulator.utterance_generated", content: { output_text: "hi" } }]).filter((l) => l.speaker === "customer").length, 1);
});

test("a run's result is its recorded verdict, kept apart from lifecycle state", () => {
  const res = (state, assurance) => runResult({ state, assurance }).key;
  assert.equal(res("completed", { overall_assurance: "pass" }), "pass");
  assert.equal(res("completed", { overall_assurance: "fail" }), "fail");
  assert.equal(res("completed", { overall_assurance: "review_required" }), "review");
  assert.equal(res("completed", { overall_assurance: "untestable" }), "review");
  assert.equal(res("completed", null), "unassessed");
  assert.equal(res("failed", null), "error");
  assert.equal(res("running", null), "pending");
});

test("relative time, duration and short ids", () => {
  const now = Date.parse("2026-10-20T12:00:00Z");
  assert.equal(relativeTime("2026-10-20T11:48:00Z", now), "12m ago");
  assert.equal(relativeTime("2026-10-18T12:00:00Z", now), "2d ago");
  assert.equal(relativeTime(null, now), "");
  assert.equal(durationLabel("2026-10-20T12:00:00Z", "2026-10-20T12:01:05Z"), "1m 05s");
  assert.equal(durationLabel("2026-10-20T12:00:00Z", null), "");
  assert.equal(shortId("run_6c1e0dc4a1b2c3d4"), "6c1e0dc4");
});

test("filters, card filters and attention sort work on result, provider and search", () => {
  const rows = runRows({ items: [
    { run_id: "run_a", state: "completed", scenario_id: "happy-balance-clean-001", provider_config_id: "p1", started_at: "2026-10-20T11:59:00Z", assurance: { overall_assurance: "pass" } },
    { run_id: "run_b", state: "failed", scenario_id: "happy-balance-clean-001", provider_config_id: "p2", started_at: "2026-10-20T11:00:00Z" },
    { run_id: "run_c", state: "completed", scenario_id: "identity-001", provider_config_id: "p2", started_at: "2026-10-01T11:00:00Z", assurance: { overall_assurance: "review_required" } },
    { run_id: "run_d", state: "running", scenario_id: "identity-001", provider_config_id: "p1", started_at: "2026-10-20T11:59:30Z" },
  ] });
  const now = Date.parse("2026-10-20T12:00:00Z");
  const ids = (f) => filterRows(rows, f, now).map((r) => r.runId);
  assert.deepEqual(ids({ provider: "p2" }), ["run_b", "run_c"]);
  assert.deepEqual(ids({ search: "IDENTITY" }), ["run_c", "run_d"]);
  assert.deepEqual(ids({ since: "day" }), ["run_a", "run_b", "run_d"]);
  assert.deepEqual(ids({ card: "failed" }), ["run_b"]);
  assert.deepEqual(ids({ card: "active" }), ["run_d"]);
  assert.deepEqual(ids({ card: "review" }), ["run_c"]);
  assert.deepEqual(sortRows(rows, "attention").map((r) => r.runId), ["run_b", "run_c", "run_d", "run_a"]);
  assert.deepEqual(sortRows(rows).map((r) => r.runId), rows.map((r) => r.runId));
  assert.deepEqual(summaryCounts(rows), { shown: 4, active: 1, failed: 1, review: 1, pass: 1, assessed: 2 });
});

test("run badges: bake-off, findings and hold are links; absent fields mean no badges", () => {
  assert.deepEqual(runBadges({ run_id: "run_a" }), []);
  assert.deepEqual(runBadges({ run_id: "run_a", bakeoff_id: null, finding_count: 0, active_hold_count: 0 }), []);
  const all = runBadges({ run_id: "run_a b", bakeoff_id: "bko_1", finding_count: 3, active_hold_count: 2 });
  assert.deepEqual(all.map((b) => [b.kind, b.label, b.href]), [
    ["bakeoff", "Bake-off", "./bakeoff.html?bakeoff=bko_1"],
    ["findings", "3 findings", "./review.html?run=run_a%20b"],
    ["hold", "Hold", "./review.html?run=run_a%20b"],
  ]);
  assert.ok(all.every((b) => b.aria.length > 10));
  assert.equal(runBadges({ run_id: "r", finding_count: 1 })[0].label, "1 finding");
  assert.deepEqual(runRows({ items: [{ run_id: "r", state: "completed", bakeoff_id: "b" }] })[0].badges.map((b) => b.kind), ["bakeoff"]);
});

test("drawer badges: the same badge list renders as stop-propagation links for the opened run", async () => {
  const { badgeList } = await import("../../apps/web/live-view.mjs");
  globalThis.document = { createElement: (tag) => { const attrs = {}, handlers = {};
    return { tag, className: "", children: [], textContent: "", attrs, handlers, append(...n) { this.children.push(...n); },
      setAttribute(k, v) { attrs[k] = v; }, addEventListener(t, f) { handlers[t] = f; } }; } };
  try {
    const row = runRows({ items: [{ run_id: "run_x", state: "completed", bakeoff_id: "bko_1", finding_count: 2, active_hold_count: 1 }] })[0];
    const box = badgeList(row.badges, row.runId);
    assert.equal(box.className, "run-badges");
    assert.deepEqual(box.children.map((a) => [a.tag, a.className, a.textContent, a.href]), [
      ["a", "run-badge badge-bakeoff", "Bake-off", "./bakeoff.html?bakeoff=bko_1"],
      ["a", "run-badge badge-findings", "2 findings", "./review.html?run=run_x"],
      ["a", "run-badge badge-hold", "Hold", "./review.html?run=run_x"]]);
    assert.ok(box.children.every((a) => a.attrs["aria-label"].endsWith("(run_x)")));
    let stopped = 0; box.children[0].handlers.click({ stopPropagation() { stopped++; } });
    assert.equal(stopped, 1);
  } finally { delete globalThis.document; }
});
