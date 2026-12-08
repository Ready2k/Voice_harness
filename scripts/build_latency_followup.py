"""Build the 8 December 2026 latency follow-up from the retained sessions (no live calls).

    PYTHONPATH=src .venv/bin/python scripts/build_latency_followup.py

Re-run of the 31 October session plans for Nova Sonic, Gemini and OpenAI Realtime after two harness faults were fixed:
the Nova input pump falling behind real time, and tool calls waiting for the caller's trailing silence to finish.
Reads ``.local/latency-both-fixes-2026-12-08`` (local, not tracked) and the committed October results; writes
``artifacts/latency-benchmark-2026-12-08/results.json`` and ``reports/latency-benchmark-2026-12-08.html``.
"""
import json
import sys

import build_latency_report as base

ROOT = base.ROOT
SESSIONS = {s: f"latency-both-fixes-2026-12-08/session-{s}" for s in ("1", "1b", "2", "3")}
PROVIDERS = ("nova-sonic-live", "gemini-live", "openai-realtime-live")
HARNESS_COMMIT = "eb86f19"
OCTOBER = "artifacts/latency-benchmark-2026-10-31/results.json"
SHORT = {"nova-sonic-live": "Nova Sonic", "gemini-live": "Gemini", "openai-realtime-live": "OpenAI Realtime"}


def seconds(row):
    return f'{row["median"] / 1000:.2f} s'


def comparison(rows, october):
    def find(source, kind, provider):
        return next(r for r in source if r["kind"] == kind and r["provider"] == provider)

    body = "".join(
        f'<tr><td>{base.NAMES[p]}</td>'
        + "".join(f'<td>{seconds(find(october, k, p))}</td><td><b>{seconds(find(rows, k, p))}</b></td>' for k in ("plain", "tool"))
        + "</tr>" for p in PROVIDERS)
    return ('<table><thead><tr><th>Service</th><th>Plain<small>31 October</small></th><th>Plain<small>8 December</small></th>'
            f'<th>Tool<small>31 October</small></th><th>Tool<small>8 December</small></th></tr></thead><tbody>{body}</tbody></table>')


def verdict(rows, kind):
    mine = sorted((r for r in rows if r["kind"] == kind), key=lambda r: r["median"])
    first, second = mine[0], mine[1]
    separate = second["lo"] > first["hi"]
    return (f'{SHORT[first["provider"]]} had the lowest median ({seconds(first)}), then {SHORT[second["provider"]]} ({seconds(second)}); '
            + ("their intervals do not overlap." if separate else "their intervals overlap, so they are not shown to differ."))


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Latency follow-up · 8 December 2026</title>
<style>{style}</style></head><body><main>
<p><a href="../index.html">← Reports</a></p>
<h1>Latency follow-up</h1>
<p class="lead">We found two faults in our own test harness that made some services look slower than they are, fixed them, and measured
again on 8 December 2026: {turns} timed turns, three of the six services. This replaces the Nova Sonic figures and the Gemini tool-answer
figures in the <a href="latency-benchmark-2026-10-31.html">31 October benchmark</a>. Latency only: no quality result changes.</p>
<section><h2 style="margin-top:0">The two faults</h2><ol>
<li><b>Nova Sonic audio was sent slower than real time.</b> Our adapter fell further behind the longer the caller spoke, so Nova heard the end
of speech late: 59 to 265 ms for 1 to 8 seconds of speech in a bench test. On 31 October, Nova's wait for end of speech grew 53 ms per second
of speech; on 8 December it does not grow. This affected every Nova figure.</li>
<li><b>Tool calls were held back.</b> The runner did not act on a tool call until it had finished sending the 1.2 seconds of silence after the
caller's speech. On 31 October this affected Nova, Gemini (about 0.14 s) and, slightly, ElevenLabs (median 0.02 s, up to about 0.29 s).
GPT-Live, OpenAI Realtime and xAI call later than that and were not affected. Plain answers were not affected.</li></ol></section>
<h2>Plain answers</h2><div class="card">{plain}</div>
<h2>Answers that call a tool</h2><div class="card">{tool}</div>
<h2>Reading it</h2>
<section><ul>
<li><b>Plain answers:</b> {plain_text}</li>
<li><b>Tool answers:</b> {tool_text}</li>
<li>These rank three services only. ElevenLabs, GPT-Live and xAI were not measured again, so do not rank them against these figures.</li></ul></section>
<h2>Against 31 October</h2><div class="card">{comparison}</div>
<section><ul>
<li>OpenAI Realtime was not affected by either fault and serves as the control. Its medians moved by about 0.1 s or less, as did Gemini's plain
answers, so the two runs saw broadly similar conditions.</li>
<li><b>Nova's plain answers improved by more than the fault explains.</b> We expected about 0.2 to 0.35 s and measured 0.48 s. We do not know
why. Nova's service may also have changed in the five weeks between runs.</li></ul></section>
<h2>Method and limits</h2>
<section><ul>
<li>Same scenarios, repetitions, prompt (standardised-v3), caller voice and turn-detection settings as 31 October: Nova as shipped, OpenAI
Realtime at 700 ms silence, Gemini at 600 ms. All {cells} conversations passed their assurance checks.</li>
<li class="note"><b>One sitting:</b> four sessions back to back between 14:25 and 14:40 UTC, not spread across a day as in October.</li>
<li class="note"><b>One location and network</b>, with the three services running at the same time from one machine.</li>
<li class="note"><b>Capability reports had expired</b> and were not refreshed, so the harness labels these runs <code>diagnostic_unverified</code>.</li>
<li>Independent speech recognition was on; model judges were off. First audio is timed when it arrives, before either runs.</li>
<li>Turns that overlapped the caller are excluded ({overlaps}, all Gemini). Intervals are bootstrap intervals of the median; turns within a
session are not independent, so they are optimistic.</li>
<li><b>Earlier bake-off latency figures</b> were produced with the same two faults in place and have not been recalculated.</li>
<li>Data: <a href="../artifacts/latency-benchmark-2026-12-08/results.json">per-turn results</a>. Harness commit <code>{commit}</code>.
Rebuild with <code>scripts/build_latency_followup.py</code>.</li></ul></section>
</main></body></html>
"""


def main():
    turns, cells = base.collect(SESSIONS)
    rows = base.summarise(turns)
    october = json.loads((ROOT / OCTOBER).read_text())["summary"]
    overlaps = 0
    for folder in SESSIONS.values():
        for cell in json.loads((ROOT / ".local" / folder / "out" / "payload.json").read_text())["cells"]:
            observation = cell.get("observation") or {}
            if observation.get("outcome") != "pass":
                raise ValueError("PAGE_STATES_ALL_PASSED")
            overlaps += sum(bool(t.get("overlapped")) for t in observation["turns"])
    out = ROOT / "artifacts/latency-benchmark-2026-12-08"
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(dict(
        generated="2026-12-08", harness_commit=HARNESS_COMMIT, sessions=SESSIONS, prompt_profile="standardised-v3",
        settings={p: base.SETTING[p] for p in PROVIDERS}, cells=cells, summary=rows, turns=turns), indent=1) + "\n")
    style = base.PAGE.split("<style>")[1].split("</style>")[0].replace("{{", "{").replace("}}", "}")
    (ROOT / "reports/latency-benchmark-2026-12-08.html").write_text(PAGE.format(
        style=style, turns=len(turns), plain=base.table(rows, "plain"), tool=base.table(rows, "tool"),
        plain_text=verdict(rows, "plain"), tool_text=verdict(rows, "tool"), comparison=comparison(rows, october),
        cells=sum(cells.values()), overlaps=overlaps, commit=HARNESS_COMMIT))
    print(f"{len(turns)} turns, cells {cells}, overlapped {overlaps}")


if __name__ == "__main__":
    sys.exit(main())
