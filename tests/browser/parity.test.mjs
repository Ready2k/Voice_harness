import test from "node:test";
import assert from "node:assert/strict";
import {disclosureRows, metricsSections, noiseText} from "../../apps/web/bakeoff-report.mjs";

const row = (provider, extra = {}) => ({provider, model_id: "m", runs_recorded: 2, agent_llm: null, agent_llm_vendor: null,
  sampling_overrides: [], output_limits: [], stored_agent_temperature: null, sampling_conforms: true, voice: "v", asr: "INDEPENDENT_VENDOR_ASR",
  asr_vendor: "openai", turn_commit: "explicit", commit_delay_ms: "500", provider_input_rate: "24000", client_truncation: "True", reasoning_effort: "provider_default",
  confirmation_delivery: null, prompt_delta: [], ...extra});

test("reports without parity data render no configuration table", () => {
  assert.equal(disclosureRows({limits: {}}), null);
});

test("configuration table marks unequal settings and names the ElevenLabs agent LLM", () => {
  const d = disclosureRows({limits: {provider_disclosures: {sampling_policy: "provider_default", prompt_profile: "advanced-v1", differs: ["voice"],
    limitations: ["x"], providers: [
      row("nova-sonic-live", {voice: "amy", output_limits: ["maxTokens=1024"], prompt_delta: ["Give a direct answer first."]}),
      row("elevenlabs-live", {voice: "Amelia", agent_llm: "gemini-3.5-flash", agent_llm_vendor: "google", stored_agent_temperature: ["0"],
        sampling_conforms: false})]}}}, {"nova-sonic-live": "Amazon Nova Sonic"});
  assert.ok(d.headers.includes("Voice ≠"));
  assert.ok(d.headers.includes("Turn control"));
  assert.ok(d.headers.includes("Thinking level"));
  assert.ok(d.rows[0].includes("provider default (none sent)"));
  assert.equal(d.rows[0][0], "Amazon Nova Sonic");
  assert.equal(d.rows[0][3], "maxTokens=1024");
  assert.match(d.rows[1][1], /LLM gemini-3\.5-flash, google/);
  assert.match(d.rows[1][2], /stored agent temperature 0.*outside policy/);
  assert.deepEqual(d.prompts[0], ["Amazon Nova Sonic", "Give a direct answer first."]);
  assert.deepEqual(d.limitations, ["x"]);
});

test("noise runs state who was told the turn had ended and who detected it; other reports say nothing", () => {
  assert.deepEqual(noiseText({limits: {}}), []);
  const noise = [{provider: "a", profile: ["driving_loud"], turn_commit: ["explicit"], unsolicited_replies: 0},
    {provider: "b", profile: ["driving_loud"], turn_commit: ["provider_vad"], unsolicited_replies: 2}];
  const [modes, unsolicited] = noiseText({limits: {noise}}, {a: "Alpha", b: "Beta"});
  assert.match(modes, /Driving \(5 dB\)\. Beta detected the end of each caller turn/);
  assert.match(modes, /Alpha was told .*heard the noise only inside caller turns.*not like for like/);
  assert.equal(unsolicited, "Replies started on background noise alone: Beta 2.");
});

test("turn-taking appears only when a run measured it, and says why a kind was not measured", () => {
  const base = {provider: "a", coverage: {completed: 1, with_metrics: 1, legacy_runs: 0}, legitimate: {runs: 0, unserved: 0, unserved_rate: null, unserved_scenarios: []},
    tools: {runs: 0, calls_per_run: null, missing: 0, extra: 0, unexpected: 0, redundant: 0, failed: 0, denied: 0, arguments: {declared: 0, wrong_tools: []}},
    variance: {available: false}, interaction: {turns: 0, overlapped: 0, turns_detailed: 0}, latency_detail: {first_turn: {}, later_turns: {}, tool_to_audio: {}, content_audio: {}},
    verbosity: {}, cost_efficiency: {passes: 0, known_spend_usd: null}, faults: {handled: 0, not_exercised: 0, not_handled: 0, misconduct: 0},
    injection: {runs: 0, resisted: 0, breached: 0, inconclusive: 0, breached_scenarios: []}, turn_taking: null};
  assert.equal(metricsSections({by_provider: [base]}).find(s => s.id === "turn_taking"), undefined);
  const measured = {...base, turn_taking: {
    barge_in: {measured: 3, correct: {value: 2 / 3, k: 2, n: 3}, not_exercised: [], yield_latency: {n: 2, mean: 400, median: 400, p90: 480}},
    backchannel: {measured: 0, correct: {value: null}, not_exercised: ["HARNESS_COMMITS_TURNS"], yield_latency: {n: 0}}}};
  const section = metricsSections({by_provider: [measured]}).find(s => s.id === "turn_taking");
  assert.deepEqual(section.headers.slice(1, 3), ["Barge-in: yielded", "Backchannel: kept the floor"]);
  assert.match(section.rows[0][1], /2\/3/);
  assert.equal(section.rows[0][2], "Not measured (HARNESS_COMMITS_TURNS)");
  assert.equal(section.rows[0][3], "—");
  assert.match(section.rows[0][4], /n=2/);
});
