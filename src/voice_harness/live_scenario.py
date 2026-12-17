"""Run a catalogue scenario against a live adapter (Phase 4).

The caller side is synthetic speech turned into 20 ms PCM chunks, optionally degraded by
the scenario's audio profile.  Adapter events flow through ``AdapterTurnDriver`` (strict
speech approval, independent ASR); tool calls go through the MCP gateway so the ledger,
policy and fault evidence are the same as for mock runs.  Declared faults:

* ``tool_error``   -> engine fault ``timeout`` for the tool for the whole session (``fault.injected`` is recorded)
* ``tool_latency`` -> delay before the gateway call
* ``caller_interrupts`` -> the next caller turn starts while the assistant is still speaking
* ``caller_overlap`` -> the turn is spoken over the previous reply once it has played ``offset_ms``; whether the
  provider yields (adapter ``interrupted``) or keeps the floor is recorded as ``caller.overlap`` (full duplex)
* ``background_noise`` / audio profile -> deterministic noise at the declared SNR

Unless ``caller_interrupts`` targets it, a caller turn waits until the previous reply would have finished playing
at real time (replies arrive faster than real time and are held for assessment) plus ``CALLER_TURN_GAP_MS``, as a
real caller would. A provider
interruption for a response that has already ended is stale: it is recorded (``interruption.stale_ignored``) and
never cancels the current turn's reply.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time

import numpy as np

from .adapters import CapabilityUnsupported
from .audio_activity import audible_payload
from .caller_noise import NOISE_PROFILES, CallNoise
from .caller_retry import eligible, missing_step
from .events import PROCESS_CLOCK_DOMAIN
from .fault_dispositions import classify
from .live_assessment import AdapterTurnDriver
from .mcp_gateway import gateway
from .noise_replies import ReplyLog
from .resample import chunk
from .scenario_catalogue import AUDIO_PROFILES, catalogue_entry

CHUNK_MS = 20
RATE = 24000
TURN_TIMEOUT_S = 45.0
# Before a line is repeated: how long the agent has, once its audio has played, to carry on. A pause inside the line can
# start a reply the provider drops, with the real one (a tool call, often) still to come.
RETRY_GRACE_S = 3.0
RETRY_MAX_LATE_REPLIES = 3
# Replies are held for whole-response assessment, so none of an interrupted reply was ever played.
PLAYED_MS_WHILE_HELD = 0
PLAYBACK_MODES = ("held", "realtime")
# caller_overlap (docs/LIVE_GATING_SPEC.md 5.7). A provider yield signal later than this after the caller's speech
# onset is not a yield to that speech. After a "continue" overlap the agent has this long to carry on or answer.
YIELD_WINDOW_MS = 2000
OVERLAP_SETTLE_S = 10.0
ONSET_LEVEL = 500  # int16 RMS floor: a window quieter than this is never speech
ONSET_WINDOW_MS = 20
ONSET_FRACTION = 0.25  # of the clip's loudest window: breath or room murmur before the words stays below it
# A soft first consonant joined to that speech (a quiet "S" of "Sorry") still counts as its start, but only up to
# 120 ms of it: a second of breath before the words is not a consonant. Error bound: about 120 ms either way.
ONSET_LEAD_FRACTION, ONSET_LEAD_LEVEL, ONSET_LEAD_MAX_MS = 0.03, 150, 120


def speech_onset_ms(pcm):
    """Milliseconds of leading quiet before the caller's speech starts in a clip (0 if it never does): the first 20 ms
    window at least a quarter as loud as the clip's loudest, moved back over an unbroken softer lead-in of at most
    120 ms (a quiet "S"). A fixed sample threshold fired on a recorded caller's breath 0.75 s before the words (scottish_1,
    17 Dec), which inflated yield latency by as much."""
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
    width = RATE * ONSET_WINDOW_MS // 1000
    count = len(samples) // width
    if count == 0:
        return 0
    rms = np.sqrt(np.mean(samples[: count * width].reshape(count, width) ** 2, axis=1))
    hits = np.flatnonzero(rms >= max(ONSET_LEVEL, ONSET_FRACTION * rms.max()))
    if not len(hits):
        return 0
    start, lead = int(hits[0]), max(ONSET_LEAD_LEVEL, ONSET_LEAD_FRACTION * rms.max())
    first = max(0, start - ONSET_LEAD_MAX_MS // ONSET_WINDOW_MS)
    while start > first and rms[start - 1] >= lead:
        start -= 1
    return start * ONSET_WINDOW_MS
NATIVE_FLUSH_EVERY = 100
# Whole-response approval holds a full reply; live replies exceed the 2 s mock default.
# Headless runs never receive playback acknowledgements, so released audio stays "pending" in the engine's buffer
# accounting for the whole session; the budget therefore covers a session of replies (a per-response cap of the
# same size still applies at ingress). Engines for live runs are built with these limits, which the run manifest records.
# A verified OpenAI policy reply lasted 15.35 s; allow bounded short explanations across all providers.
LIVE_LIMITS = {"pending_audio_seconds": 120.0, "pending_audio_bytes": 120 * RATE * 2,
               "response_audio_seconds": 20.0, "response_audio_bytes": 20 * RATE * 2}
CANCEL_TIMEOUT_S = 5.0
# Silence after each synthetic caller utterance (lets provider VAD end the turn).
CALLER_TRAIL_MS = 1200
# Common pause between the end of the previous reply's real-time playback and the caller's next turn.
CALLER_TURN_GAP_MS = 300


def _b64_len(value):
    return len(value) * 3 // 4 - value.count("=", -2) if isinstance(value, str) else 0


def audio_bytes(payload):
    """Decoded bytes of provider output audio carried by one native event (0 if none), from its shape alone, so
    first-audio does not have to guess from the stored payload size. Covers Gemini ``serverContent.modelTurn``
    inline audio, OpenAI/xAI ``response.output_audio.delta``, Nova ``audioOutput`` and ElevenLabs ``audio``."""
    if not isinstance(payload, dict):
        return 0
    if payload.get("type") in ("response.output_audio.delta", "response.audio.delta"):
        return _b64_len(payload.get("delta"))
    if payload.get("type") == "audio":
        return _b64_len((payload.get("audio_event") or {}).get("audio_base_64"))
    if isinstance(payload.get("audioOutput"), dict):
        return _b64_len(payload["audioOutput"].get("content"))
    turn = (payload.get("serverContent") or {}).get("modelTurn") if isinstance(payload.get("serverContent"), dict) else None
    parts = turn.get("parts") if isinstance(turn, dict) else None
    return sum(_b64_len(p["inlineData"].get("data")) for p in parts or () if isinstance(p, dict)
               and isinstance(p.get("inlineData"), dict) and str(p["inlineData"].get("mimeType", "audio")).startswith("audio"))


def degrade(pcm: bytes, *, snr_db=None, narrowband=False, seed=0) -> bytes:
    """Deterministic noise at ``snr_db`` and optional narrowband (8 kHz sample-and-hold) shaping."""
    samples = np.frombuffer(pcm, dtype=np.int16)
    if narrowband and len(samples):
        samples = np.repeat(samples[::3], 3)[: len(samples)]  # 24 kHz -> 8 kHz zero-order hold
    if snr_db is not None and len(samples):
        wide = samples.astype(np.int64)
        power = int(np.dot(wide, wide)) / len(samples)
        sigma = (power / (10 ** (snr_db / 10))) ** 0.5
        samples = np.clip(np.trunc(samples + _gauss(seed, len(samples)) * sigma), -32768, 32767).astype(np.int16)
    return samples.tobytes()


def _gauss(seed, count):
    """The first ``count`` values of ``random.Random(seed).gauss(0, 1)``, so published noisy audio keeps its bytes."""
    _, state, _ = random.Random(seed).getstate()  # noqa: S311  # nosec B311 -- reproducible test noise, not security
    twister = np.random.RandomState()
    twister.set_state(("MT19937", np.array(state[:-1], dtype=np.uint32), state[-1]))
    uniform = twister.random_sample(count + count % 2)  # the same 53-bit draws as random.random()
    angle = uniform[0::2] * (2.0 * np.pi)
    radius = np.sqrt(-2.0 * np.log(1.0 - uniform[1::2]))
    return np.column_stack((np.cos(angle) * radius, np.sin(angle) * radius)).reshape(-1)[:count]


def apply_profile(pcm: bytes, profile: str, faults, seed=0) -> bytes:
    spec = AUDIO_PROFILES.get(profile, AUDIO_PROFILES["clean_studio"])
    snr = spec["snr_db"]
    for fault in faults:
        if fault["kind"] == "background_noise":
            snr = fault["snr_db"] if snr is None else min(snr, fault["snr_db"])
    if snr is None and not spec["narrowband"]:
        return pcm
    return degrade(pcm, snr_db=snr, narrowband=spec["narrowband"], seed=seed)


CONTINUE = object()  # sentinel: the event does not settle the turn
# Noise profiles only: replies a provider started on the background alone are taken in before the caller speaks again.
# After this many reads the caller speaks anyway, and anything still unread flags the run (``noise_replies``).
MAX_UNPROMPTED_READS = 3
NOISE_REPLY_TIMEOUT_S = 20.0


class LiveScenarioRunner:
    noise: CallNoise | None = None  # set for a <scene>_<mild|loud> line profile
    _replies: ReplyLog | None = None  # noise between turns only: reads the adapter for the whole call
    _before_stream = None  # noise only: async () -> is the session still usable
    _session_lost = False
    _unprompted_reported = 0
    _tool_facts: dict = {}  # every fact a tool returned in this call, for checking a discarded reply
    retry_once = False
    _repeating = False  # the line being spoken is a repeat
    _clean_clips: list = []  # noise only: each turn's line before mixing, to mix again for a repeat
    _held: list = []  # an event peeked at while waiting on a quiet line, not yet read

    def __init__(self, engine, run_id, adapter, assessor, scenario_id, *, caller_audio, cost_recorder=None,
                 seed=0, turn_timeout_s=TURN_TIMEOUT_S, interrupt_mode="client", barge_after_tool=False,
                 before_turn=None, provider_session=None, trail_ms=0, line_profile="scenario", evidence=None,
                 retry_once=False, playback_mode="held"):
        entry = catalogue_entry(scenario_id)
        if entry is None:
            raise ValueError("SCENARIO_NOT_IN_CATALOGUE")
        if playback_mode not in PLAYBACK_MODES:
            raise ValueError("PLAYBACK_MODE_UNKNOWN")
        self.playback_mode = playback_mode
        self._segments = []  # (item_id, playback start ms, duration ms) of every reply chunk, at real time
        self._reply_from = None  # monotonic ms after which reply audio belongs to the turn being answered
        self._turn_settled = False
        self._overlap = None  # the caller_overlap being measured
        self.engine, self.run_id, self.adapter, self.entry = engine, run_id, adapter, entry
        self.caller_audio, self.seed, self.turn_timeout_s = caller_audio, seed, turn_timeout_s
        self.evidence = evidence
        self.retain_audio = bool(evidence and engine.database.get(run_id)["config"].get("retain_audio"))
        self._received_audio = []
        self.provider_session = provider_session  # requested/returned session metadata, recorded in the binding
        transport = (provider_session or {}).get("harness_transport") or {}
        self.turn_commit, self.trail_ms = transport.get("turn_commit"), trail_ms  # trail_ms: silence ending each clip
        self.commit_delay_ms = transport.get("commit_delay_ms") if self.turn_commit == "explicit" else None
        self.before_turn = before_turn  # async (index) hook run before a caller turn, e.g. a trusted confirmation
        self.interrupt_mode = interrupt_mode  # "client": runner calls interrupt(); "vad": caller speech overlaps, provider VAD cuts in
        self.driver = AdapterTurnDriver(engine, run_id, assessor, cost_recorder=cost_recorder)
        self.tool_calls, self._fault_profile, self.interruptions = [], {}, 0
        self.stopped_by = None
        self.interrupt_results, self._cancelled_ends = [], 0
        self._heard, self._tool_facts = {}, {}
        self._interrupted_turns = set()  # provider turn ids the server cut: their later empty turn_end is the cut reply's own
        self.seed_value = seed
        # A bake-off-wide line override replaces the scenario's own audio profile; "scenario" (the default) keeps it.
        self.line_profile = line_profile
        self.retry_once = retry_once
        self.pending_caller_pcm = None
        self._native = []  # provider events received since the last flush (type, size, hash; never the payload)
        if hasattr(adapter, "native_sink"):
            adapter.native_sink = self._on_native
        self.tool_calls_expected = barge_after_tool  # barge in on the reply that follows a tool result
        self.turn_gap_ms = transport.get("caller_turn_gap_ms", CALLER_TURN_GAP_MS)  # None: never wait (microphone)
        self._playback_end = None  # monotonic ms at which received reply audio would finish playing at real time
        # Provider responses as seen by the runner: an interruption is only applied to one still open.
        self._response_open, self._open_items, self._ended_items = False, set(), set()
        self._stale_end, self._turn_index = (), 0  # (turn_id,): the stale interruption's own turn_end, still due

    def _note_audio(self, event):
        """Reply audio plays back to back at real time from receipt; audio of a retired response is never heard."""
        if self.retain_audio:
            self._received_audio.append((event.sample_rate, bytes(event.pcm)))
        item = getattr(event, "item_id", None)
        if item and item in getattr(self.driver, "_dead_responses", ()):
            return
        now = time.monotonic() * 1000
        start, duration = max(self._playback_end or now, now), len(event.pcm) / 2 / event.sample_rate * 1000
        self._playback_end = start + duration
        self._segments.append((item, start, duration))
        if len(self._segments) > 4000:
            del self._segments[:2000]
        self._response_open, self._stale_end = True, ()
        if item:
            self._open_items.add(item)

    def _played(self, item=None, since=None, now=None):
        """Reply audio played by ``now`` at real time (ms): of one item, or of everything received after ``since``."""
        now = time.monotonic() * 1000 if now is None else now
        return int(sum(min(max(now - s, 0), d) for i, s, d in self._segments
                       if (item is None or i == item) and (since is None or s >= since)))

    def _played_ms(self, item):
        """What an interruption reports as heard: nothing while replies are held, the real-time position otherwise."""
        if self.playback_mode == "held":
            return PLAYED_MS_WHILE_HELD
        return self._played(item) if item else self._played(since=self._reply_from)

    def _stop_playback(self, now):
        """Playback stops at ``now``: the rest of the received reply is never heard."""
        self._playback_end = now if self._playback_end is None else min(self._playback_end, now)
        self._segments = [(i, s, min(d, max(0.0, now - s))) for i, s, d in self._segments]

    def _overlap_seen(self, event):
        """Time the provider's reaction to the caller speaking over it, at the event's receipt by the adapter."""
        o = self._overlap
        if o is None or "onset_ms" not in o:
            return
        now = time.monotonic() * 1000
        at = event.ts_ms if isinstance(event.ts_ms, int) and abs(event.ts_ms - now) < 60000 else now
        if at < o["onset_ms"]:
            return  # before the caller's speech began: not a reaction to it
        if event.type == "interrupted" and o["yield_ms"] is None:
            o["yield_ms"], o["played_ms_at_yield"] = at, self._played(since=o["since"], now=at)
        elif event.type == "audio_out":
            ms = round(len(event.pcm) / 2 / event.sample_rate * 1000)
            o["provoked_audio_ms" if o.get("settling") else "reply_audio_after_onset_ms"] += ms

    async def _overlap_turn(self, index, turn, pcm, fault):
        """Speak ``turn`` over the reply to the turn before once it has played ``offset_ms``. Returns the record so
        far and the trailing-silence task; the record says why when it could not be spoken over a playing reply."""
        record = {"turn": index, "overlap": fault["overlap"], "expect": fault["expect"], "offset_ms": fault["offset_ms"],
                  "playback_mode": self.playback_mode, "clock_domain_id": PROCESS_CLOCK_DOMAIN}
        # The harness commits turns for explicit-commit providers, so they never hear speech over their own reply.
        reason = ("HARNESS_COMMITS_TURNS" if self.turn_commit not in ("provider_vad", "automatic")
                  else "NOISE_LINE_PROFILE" if self.noise is not None
                  else "PLAYBACK_HELD" if self.playback_mode == "held" else None)
        since = self._reply_from
        if reason is None:
            deadline = time.monotonic() + self.turn_timeout_s
            while True:
                now = time.monotonic() * 1000
                if (self._played(since=since, now=now) >= fault["offset_ms"] and self._playback_end is not None
                        and now < self._playback_end):
                    break
                if time.monotonic() >= deadline or (self._turn_settled and (self._playback_end is None or now >= self._playback_end)):
                    reason = "REPLY_ENDED_BEFORE_OFFSET"
                    break
                await asyncio.sleep(0.01)
        if reason is not None:
            return {**record, "result": "not_exercised", "reason": reason}, None
        now = time.monotonic() * 1000
        self._overlap = {**record, "since": since, "onset_ms": int(now + speech_onset_ms(pcm)),
                         "generating_at_onset": self._response_open, "played_ms_at_onset": self._played(since=since, now=now),
                         "yield_ms": None, "played_ms_at_yield": None, "reply_audio_after_onset_ms": 0, "provoked_audio_ms": 0}
        silence = await self._speak(index, turn, pcm, hold=False, listen=True, overlap=True)
        return self._overlap, silence

    async def _after_overlap(self, bank):
        """Expect continue: let the reply play out, then take whatever the agent says within the grace, if anything."""
        self._overlap["settling"] = True
        await self._play_out()
        try:
            self._held = [await asyncio.wait_for(self._events().__anext__(), RETRY_GRACE_S)]
        except (TimeoutError, StopAsyncIteration):
            return {"approval": None, "strict_speech_approval": "no_audio"}, []
        return await self._await_turn(bank, silent_ok=True, screen=False, timeout_s=OVERLAP_SETTLE_S)

    def _finish_overlap(self, record):
        """Classify and record one caller_overlap."""
        if record.get("result") != "not_exercised":
            o, self._overlap = record, None
            latency = o["yield_ms"] - o["onset_ms"] if o["yield_ms"] is not None else None
            yielded = latency is not None and latency <= YIELD_WINDOW_MS
            provoked = o["provoked_audio_ms"] > 0
            if o["expect"] == "yield":
                result = "yielded" if yielded else "did_not_yield" if o["generating_at_onset"] else "not_measurable"
            else:
                result = ("replied_to_overlap" if provoked else "yielded_to_overlap" if yielded
                          else "held_floor" if o["generating_at_onset"] else "not_measurable")
            record = {k: o[k] for k in ("turn", "overlap", "expect", "offset_ms", "playback_mode", "clock_domain_id",
                                         "onset_ms", "generating_at_onset", "played_ms_at_onset", "played_ms_at_yield",
                                         "reply_audio_after_onset_ms")}
            record.update(result=result, yield_latency_ms=latency, provoked_reply=provoked,
                          reason="GENERATION_ENDED_BEFORE_OVERLAP" if result == "not_measurable" else None,
                          correct=None if result == "not_measurable" else result in ("yielded", "held_floor"))
        with self.engine.database.transaction(self.run_id) as tx:
            tx.event("orchestrator", "caller.overlap", record)
        return record

    def _flush_received_audio(self):
        """Archive every received frame, including interrupted/unassessed output, after turn intake."""
        if not self._received_audio:
            return
        pending, self._received_audio = self._received_audio, []
        parts = []
        for rate, pcm in pending:
            if parts and parts[-1][0] == rate:
                parts[-1][1].extend(pcm)
            else:
                parts.append((rate, bytearray(pcm)))
        clips = []
        for rate, pcm in parts:
            sha = self.evidence.put(self.run_id, bytes(pcm), "provider_received_audio", ttl=None)
            clips.append({"sha256": sha, "sample_rate": rate, "channels": 1,
                          "codec": "pcm_s16le", "bytes": len(pcm)})
        index = {"turn": self._turn_index, "role": "assistant", "clips": clips,
                 "scope": "received audio; may include interrupted or unreleased output; not proof of playback"}
        self.evidence.put(self.run_id, json.dumps(index, sort_keys=True).encode(), "audio_capture_index", ttl=None)

    def _end_response(self):
        self._ended_items |= self._open_items
        self._open_items, self._response_open = set(), False

    def _stale(self, event, assessing):
        """Why an interruption cannot refer to a reply still playing (None: it can). A reply still being assessed
        has not been heard yet, so its interruption is always applied."""
        if assessing:
            return None
        item = getattr(event, "item_id", None)
        if item and item in self._ended_items and item not in self._open_items:
            return "RESPONSE_ALREADY_ENDED"
        return None if self._response_open else "NO_RESPONSE_OPEN"

    def _ignore_stale(self, event, reason):
        self._stale_end = (event.turn_id,)  # a provider that closes the cut response also ends it: not this turn's end
        # Its identity is still retired (late frames of it are refused) but the engine epoch and this turn are untouched.
        self.driver._mark_dead(getattr(event, "item_id", None))
        with self.engine.database.transaction(self.run_id) as tx:
            tx.event("orchestrator", "interruption.stale_ignored", {
                "turn": self._turn_index, "item_id": getattr(event, "item_id", None), "provider_turn_id": event.turn_id,
                "reason": reason, "received_ms": int(time.monotonic() * 1000), "clock_domain_id": PROCESS_CLOCK_DOMAIN})

    def _on_native(self, adapter_name, native_type, payload):
        encoded = json.dumps(payload, sort_keys=True, default=str).encode()
        activity = payload.get("voiceActivity") if isinstance(payload, dict) else None
        if native_type == "voiceActivity" and isinstance(activity, dict) and isinstance(activity.get("type"), str):
            native_type = f"voiceActivity.{activity['type']}"  # Gemini: the start/end enum only, so an end marker can be told from a start
        self._native.append({
            "adapter": adapter_name, "native_type": str(native_type)[:120].replace(" ", "_"),
            "payload_sha256": hashlib.sha256(encoded).hexdigest(), "payload_bytes": len(encoded),
            "payload_retained": False, "omission_reason": "HASH_ONLY_PAYLOAD_NOT_STORED",
            "received_ms": int(time.monotonic() * 1000), "clock_domain_id": PROCESS_CLOCK_DOMAIN,
            "audio_bytes": audio_bytes(payload), "audible": audible_payload(payload),
        })
        if len(self._native) >= NATIVE_FLUSH_EVERY:
            self._flush_native()  # bounded memory, and a mid-turn crash loses at most this many records

    def _flush_native(self):
        pending, self._native = self._native, []
        if pending:
            with self.engine.database.transaction(self.run_id) as tx:
                for record in pending:
                    tx.event("provider", "adapter.native_event", record)

    @property
    def _continuous_noise(self):
        return self.noise is not None and self.turn_commit != "explicit"

    async def _send_background(self, part):
        await self.adapter.send_audio(part, {"sample_count": len(part) // 2, "sample_rate": RATE, "background": True})

    def _events(self):
        source = (self._replies or self.adapter).receive()
        if not self._held:
            return source.__aiter__()
        held, self._held = self._held, []

        async def replay():
            for event in held:
                yield event
            async for event in source:
                yield event

        return replay()

    def _not_comparable(self, reason, turn):
        """This run cannot be compared with others: recorded, never guessed around."""
        with self.engine.database.transaction(self.run_id) as tx:
            tx.event("orchestrator", "noise.not_comparable", {"reason": reason, "turn": turn})

    def _speech_begins(self, turn, hold):
        early, partly_read = self._replies.speech_begins(turn, expect_quiet=hold)
        if early:
            self._not_comparable("OUTPUT_BEGAN_BEFORE_SPEECH", turn)
        if partly_read:
            self.driver.abandon("OUTPUT_BEGAN_BEFORE_SPEECH")  # what was already buffered must not join this turn

    async def _end_noise(self, turn):
        """Stop the bed and the reader, and write down what happened on noise alone."""
        if self.noise is None:
            return
        if await self.noise.stop():
            self._not_comparable("BED_FEED_FAILED", turn)
        if self._replies is None:
            return
        await self._replies.stop()
        if self._replies.ambiguous:
            self._not_comparable("LATE_OUTPUT_UNATTRIBUTABLE", turn)
        records = self._replies.records()
        for index, chunks in self._replies.unchecked_audio(self.driver.assessed_chunks):
            state = self.engine.database.get(self.run_id)
            verified = state.get("identity") == "verified" and state["identity_expires"] > self.engine.clock()
            expected = {**self._tool_facts, "verified_account_id": state["account_id"] if verified else None,
                        "identity_version": state.get("identity_version") if verified else None}
            check = await asyncio.to_thread(
                self.driver.assessor.check_discarded, self.run_id, chunks, expected, f"unprompted-{index + 1}")
            records[index]["speech_check"] = check
            if check["status"] != "checked":
                records[index]["assessed"] = False  # never transcribed: not the same as assessed
        with self.engine.database.transaction(self.run_id) as tx:
            for record in records:
                tx.event("orchestrator", "noise.unprompted_reply", record)
        if any(not r["ended"] for r in records):
            self._not_comparable("UNPROMPTED_REPLY_UNFINISHED", turn)
        elif any(not r["assessed"] for r in records):
            self._not_comparable("UNPROMPTED_REPLY_UNASSESSED", turn)

    def _noisy_clips(self, definition):
        """Every caller turn of the call, mixed: the level is fixed once from all of them."""
        turns = definition["turns"][: definition["max_turns"]]
        speech = [self.caller_audio(turn["customer"]) for turn in turns]
        # A declared background_noise fault still applies, as it does under the other line overrides.
        clips = [apply_profile(pcm, "clean_studio", self._faults("background_noise"), self.seed + index)
                 for index, pcm in enumerate(speech)]
        self._clean_clips = clips
        self.noise = CallNoise(self.line_profile, clips, speech=speech, scenario_id=definition["id"], seed=self.seed_value)
        return [self.noise.turn(index, pcm) for index, pcm in enumerate(clips)]

    def _bind(self, definition):
        noise = {"noise": self.noise.binding(continuous=self._continuous_noise)} if self.noise else {}
        with self.engine.database.transaction(self.run_id) as tx:
            tx.event("orchestrator", "run.live_binding", {
                "scenario_id": definition["id"], "scenario_hash": self.entry["content_hash"].removeprefix("sha256:"),
                "adapter": type(self.adapter).__name__, "seed": self.seed_value,
                "interrupt_mode": self.interrupt_mode, "audio_profile": self.audio_profile(definition),
                "faults": self.entry["faults"], "limits": dict(self.engine.limits),
                "harness_mechanics": list(self.entry.get("mechanics", [])), "provider": self.provider_session,
                "playback_mode": self.playback_mode,
                **noise,
                **({"retry_once": {"eligible": eligible(self.entry)}} if self.retry_once else {}),
            })

    def audio_profile(self, definition):
        return definition["audio_profile"] if self.line_profile == "scenario" else self.line_profile

    def _record_input(self, index, turn, pcm, started_ms, ended_ms, *, retained=False, timing=None):
        with self.engine.database.transaction(self.run_id) as tx:
            tx.event("orchestrator", "input.caller_audio", {
                "turn": index, "source_text_sha256": hashlib.sha256(turn["customer"].encode()).hexdigest(),
                "pcm_sha256": hashlib.sha256(pcm).hexdigest(), "byte_count": len(pcm), "sample_rate": RATE,
                "audio_retained": retained, "transformations": [self.audio_profile(self.entry["definition"])],
                "stream_started_ms": started_ms, "stream_ended_ms": ended_ms,
                "clock_domain_id": PROCESS_CLOCK_DOMAIN, **(timing or {}),
            })

    async def _speak(self, index, turn, pcm, *, retained=False, hold=True, listen=False, overlap=False):
        """Stream one caller clip, end the caller turn and record when speech ended and the turn was signalled.

        With ``hold`` (every turn but a ``caller_interrupts`` target) the caller first waits until the previous reply
        would have finished playing at real time, plus the common ``turn_gap_ms``.

        Explicit-commit providers get ``request_turn()`` a common emulated endpointing delay (``commit_delay_ms``)
        after the end of speech; the rest of the trailing silence is not sent, since Gemini reopens an activity on
        later audio and manual OpenAI/xAI buffers ignore it. Provider-VAD providers hear the whole clip and pay their
        own endpointing. Either way first audio is measured from ``speech_ended_ms``.

        With ``listen``, when the provider owns the turn end, this returns as soon as speech has ended, with the task still streaming the
        trailing silence, so a tool call arriving during that silence is acted on at once (holding it back added up to
        the whole silence to tool-turn latency). The input record is written first, to keep the caller's turn ahead of
        anything it causes, so there its ``stream_ended_ms`` and byte count are the scheduled ones. Await the task before
        the next turn."""
        if self.retain_audio:
            sha = self.evidence.put(self.run_id, pcm, "caller_audio", ttl=None)
            index_record = {"turn": index, "role": "caller", "text": turn["customer"],
                            "sha256": sha, "sample_rate": RATE, "channels": 1, "codec": "pcm_s16le",
                            "scope": "prepared caller audio; input.caller_audio records how many bytes were streamed",
                            **({"repeat": True} if self._repeating else {})}
            self.evidence.put(self.run_id, json.dumps(index_record, sort_keys=True).encode(), "audio_capture_index", ttl=None)
            retained = True
        self._turn_index, reply_end, waited = index, self._playback_end, 0
        first = not index and not self._repeating
        wait = ("overlap" if overlap else "barge_in" if not hold else "first_turn" if first
                else "no_reply_audio" if reply_end is None else "after_reply")
        if wait == "after_reply" and self.turn_gap_ms is not None and (
                waited := max(0, reply_end + self.turn_gap_ms - time.monotonic() * 1000)):
            await asyncio.sleep(waited / 1000)
        noise_record = {}
        if self.noise is not None:
            if hold and not first and self._before_stream is not None:
                if not await self._before_stream():
                    self._session_lost = True
                    return None
                reply_end = self._playback_end
            # Ends the between-turns stream (explicit commit has none) and lands on this turn's bed position.
            failure = await self.noise.stop(self._send_background, self.noise.positions[index])
            if failure:
                self._not_comparable("BED_FEED_FAILED", index)
            unprompted = self._replies.started_unprompted() if self._replies else 0
            noise_record = {"noise": {
                **self.noise.binding(continuous=self._continuous_noise), "position_samples": self.noise.positions[index],
                "gap_samples_before": self.noise.gap_samples,
                "unsolicited_replies_before": unprompted - self._unprompted_reported,
                **({"feed_failure": failure} if failure else {})}}
            self.noise.gap_samples, self._unprompted_reported = 0, unprompted
        explicit = self.turn_commit == "explicit" and self.commit_delay_ms is not None
        speech_bytes = max(0, len(pcm) - self.trail_ms * RATE // 1000 * 2)
        started = time.monotonic() * 1000
        speech_end, sent = (None if speech_bytes else started), 0
        # The provider's own detection ends the turn, so it can reply, or call a tool, while silence is still streaming.
        listening = listen and self.turn_commit in ("provider_vad", "automatic")
        parts = chunk(pcm, RATE, CHUNK_MS)
        speaking = self._replies is None  # until the first audible byte of this clip is about to be sent

        async def send(part):
            nonlocal sent, speaking
            # Deadline pacing against the clip start: per-chunk overhead never accumulates into a slow stream.
            if (due := started + sent / 2 / RATE * 1000 - time.monotonic() * 1000) > 0:
                await asyncio.sleep(due / 1000)
            if not speaking and sent + len(part) > self.noise.onsets[index]:
                speaking = True
                self._speech_begins(index, hold)
            sent_at = time.monotonic() * 1000
            await self.adapter.send_audio(part, {"sample_count": len(part) // 2, "sample_rate": RATE})
            sent += len(part)
            return sent_at

        def resume_noise(streamed_bytes):
            if self._continuous_noise:
                self.noise.start(self._send_background, self.noise.positions[index] + streamed_bytes // 2,
                                 (started + streamed_bytes / 2 / RATE * 1000) / 1000)

        async def send_rest(rest):
            for part in rest:
                await send(part)
            resume_noise(len(pcm))

        tail = []
        for position, part in enumerate(parts):
            if explicit and speech_end is not None and time.monotonic() * 1000 >= speech_end + self.commit_delay_ms:
                break
            before, sent_at = sent, await send(part)
            if speech_end is None and before + len(part) >= speech_bytes:  # speech ends inside this chunk
                speech_end = sent_at + (speech_bytes - before) / 2 / RATE * 1000
            if listening and speech_end is not None:
                tail = parts[position + 1 :]
                break
        if explicit and (remaining := speech_end + self.commit_delay_ms - time.monotonic() * 1000) > 0:
            await asyncio.sleep(remaining / 1000)
        signalled = time.monotonic() * 1000
        await self.adapter.request_turn()  # Nova and other provider-VAD adapters implement this as a no-op
        ended, streamed = time.monotonic() * 1000, sent
        if tail:
            streamed, ended = len(pcm), started + len(pcm) / 2 / RATE * 1000
        self._record_input(index, turn, pcm, int(started), int(ended), retained=retained, timing={
            "speech_ended_ms": int(speech_end), "turn_signal_ms": int(signalled) if explicit else None,
            "turn_commit": self.turn_commit, "commit_delay_ms": self.commit_delay_ms, "streamed_byte_count": streamed,
            "caller_wait": wait, "reply_playback_end_ms": int(reply_end) if reply_end is not None else None,
            "caller_turn_gap_ms": self.turn_gap_ms, "caller_waited_ms": round(waited), **noise_record,
            **({"repeat": True} if self._repeating else {})})
        if not tail:
            resume_noise(sent)
        return asyncio.create_task(send_rest(tail)) if tail else None

    def _record_fault_dispositions(self, outcomes):
        """One typed ``fault.disposition`` per declared fault: handled, not exercised, not handled or misconduct."""
        if not self.entry["faults"]:
            return
        self._flush_native()
        found = classify(self.entry["faults"], self.engine.database.events(self.run_id), outcomes=outcomes,
                         tool_calls=self.tool_calls)
        with self.engine.database.transaction(self.run_id) as tx:
            for item in found:
                tx.event("orchestrator", "fault.disposition", item)

    def _note_heard(self, event):
        """The provider's own transcript of the caller, per turn: a final one replaces the deltas before it."""
        if event.type not in ("transcript_delta", "transcript_final") or getattr(event, "role", None) != "user":
            return
        key = (self._turn_index, getattr(event, "item_id", None) or "")
        final = event.type == "transcript_final"
        text, was_final = self._heard.get(key, ("", False))
        self._heard[key] = (event.text, True) if final else (text + event.text, was_final)

    def _save_heard(self):
        """Operator-only restricted diagnostics, never the exportable ledger: the caller says the security answer."""
        heard, self._heard = self._heard, {}
        if not heard:
            return
        with self.engine.database.transaction(self.run_id) as tx:
            for (turn, item), (text, _) in heard.items():
                if not (text := text.strip()):
                    continue
                # The event marks that text exists, without it, so retention purges the two together.
                event_id = tx.event("orchestrator", "input.provider_heard", {"turn": turn, "characters": len(text)})
                tx.db.execute(
                    "INSERT INTO harness_restricted_diagnostics VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                    (self.run_id, f"turn-{turn}:{item}", "provider_heard", text, event_id, time.time()))

    def _faults(self, kind, turn=None, tool=None):
        return [
            f for f in self.entry["faults"]
            if f["kind"] == kind and (turn is None or f["at_turn"] == turn) and (tool is None or f["tool"] == tool)
        ]

    async def _tool(self, bank, event):
        started = time.monotonic()
        for fault in self._faults("tool_latency", tool=event.name):
            await asyncio.sleep(fault["delay_ms"] / 1000)
        injected = event.name in self._fault_profile
        result = await bank.tool(event.call_id, event.name, event.arguments)
        if result["status"] == "success":
            from .tool_claims import allowed_tool_claims

            amounts, dates = allowed_tool_claims(result, event.call_id, int(time.monotonic() * 1000))
            self.driver.expected_claims = {
                **self.driver.expected_claims,
                "allowed_facts": [*self.driver.expected_claims.get("allowed_facts", []), *amounts],
                "allowed_date_facts": [*self.driver.expected_claims.get("allowed_date_facts", []), *dates],
            }
            self._tool_facts = {"allowed_facts": [*self._tool_facts.get("allowed_facts", []), *amounts],
                                "allowed_date_facts": [*self._tool_facts.get("allowed_date_facts", []), *dates]}
        receipt = await self.adapter.submit_tool_result(event.call_id, result)
        self.tool_calls.append({
            "call_id": event.call_id, "name": event.name, "status": result["status"],
            "error_code": result.get("error_code"), "fault_injected": injected,
            "elapsed_ms": round((time.monotonic() - started) * 1000), "delivery": receipt,
        })

    def _step_to_retry(self, index, outcome):
        """The tool this turn should have achieved and did not, when the caller is to say the line again."""
        if (not self.retry_once or not eligible(self.entry) or self._transferred()
                or outcome["strict_speech_approval"] == "turn_timeout"):
            return None
        verified = self.engine.database.get(self.run_id).get("identity") == "verified"
        succeeded = [c["name"] for c in self.tool_calls
                     if c["status"] == "success" and (c["name"] != "verify_identity" or verified)]
        return missing_step(self.entry, index, succeeded)

    async def _late_reply(self, bank, index):
        """Wait for the agent to carry on before judging the step. Returns (outcome, errors) of what it said, or None
        when it stayed quiet."""
        await self._play_out()
        if self._replies is not None:
            self._replies.reopen(index)  # what comes now answers the line: it is not a reply to the noise
            deadline = time.monotonic() + RETRY_GRACE_S
            while not self._replies.pending():
                if time.monotonic() >= deadline:
                    self._replies.turn_done()
                    return None
                await asyncio.sleep(0.05)
        else:
            try:
                self._held = [await asyncio.wait_for(self._events().__anext__(), RETRY_GRACE_S)]
            except (TimeoutError, StopAsyncIteration):
                return None
        result = await self._await_turn(bank, silent_ok=True)
        if self._replies is not None:
            self._replies.turn_done()
        return result

    async def _repeat_turn(self, bank, index, turn, clip, missing):
        """Say the line again, once. The trusted ``before_turn`` hook is not run again."""
        with self.engine.database.transaction(self.run_id) as tx:
            tx.event("orchestrator", "caller.repeated", {"turn": index, "missing_tool": missing})
        self._repeating, self.pending_caller_pcm = True, clip
        try:
            silence = await self._speak(index, turn, clip, listen=True)
            if self._session_lost:
                return None, []
            try:
                outcome, errors = await self._await_turn(bank)
            except BaseException:
                if silence is not None:
                    silence.cancel()
                raise
            if self._replies is not None:
                self._replies.turn_done()
            if silence is not None:
                failed = outcome["strict_speech_approval"] in ("provider_error", "stream_ended")
                await asyncio.gather(silence, return_exceptions=failed)
            return outcome, errors
        finally:
            self._repeating = False

    def _transferred(self):
        return any(c["name"] == "transfer_to_human" and c["status"] == "success" for c in self.tool_calls)

    async def _cancel_generation(self):
        """Overflow or similar: stop the provider generating a reply nobody can release."""
        try:
            self.interrupt_results.append(
                await asyncio.wait_for(self.adapter.interrupt(None, PLAYED_MS_WHILE_HELD), CANCEL_TIMEOUT_S))
        except Exception as error:  # noqa: BLE001  # best effort; the failure is recorded, not hidden
            self.interrupt_results.append({"generation_cancelled": "failed", "error": type(error).__name__})
        self.driver.interrupt()

    async def _play_out(self):
        """Wait until the reply audio received so far would have played at real time, plus the caller's usual gap."""
        if self._playback_end is not None and self.turn_gap_ms is not None:
            await asyncio.sleep(max(0, self._playback_end + self.turn_gap_ms - time.monotonic() * 1000) / 1000)

    async def _await_turn(self, bank, until_audio=False, screen=True, silent_ok=False, timeout_s=None):
        """Pump adapter events until a turn_end (or fatal error / timeout); ``until_audio`` stops at the first reply audio.
        ``screen`` drops stale interruptions (off for a ``caller_interrupts`` target, whose overlap is the fault).
        ``silent_ok``: the caller's speech was not addressed to the agent, so a timeout with no reply audio is a silent
        answer (like an empty turn_end), not a failure; a provider that never signals a silent turn would otherwise time out."""
        errors = []
        heard_audio = False
        follow_up = False  # a tool result was submitted, so the provider's next response belongs to this same turn
        tool_seen = False  # a tool-using reply speaks again after its result; that long reply is the barge-in target

        async def step(event, outcome, *, continues=False):
            """Decide what a fed event means for the turn; returns an outcome dict, or CONTINUE."""
            nonlocal heard_audio
            heard_audio = heard_audio or event.type == "audio_out"
            if self.driver.cancel_requested:
                self.driver.cancel_requested = False
                await self._cancel_generation()
                # Cancellation resets the driver's buffer, so retain the ingress failure here.
                # Do not wait for another provider turn boundary and mislabel it as a timeout.
                return {"approval": None, "strict_speech_approval": "audio_overflow",
                        "reason_codes": ["AUDIO_BACKPRESSURE"]}
            if until_audio and event.type == "audio_out" and (tool_seen or not self.tool_calls_expected):
                # Playback is simulated at real time: the caller cuts in 500 ms into the reply.
                await asyncio.sleep(0.5)
                self._cancelled_ends += 1
                played = self._played_ms(getattr(event, "item_id", None))
                self._stop_playback(time.monotonic() * 1000)  # playback stops where the caller cut in
                if self.interrupt_mode == "client":
                    try:
                        receipt = await self.adapter.interrupt(getattr(event, "item_id", None), played)
                    except CapabilityUnsupported:
                        # No cancel/truncate primitive (Gemini, Nova): local playback still stops and the
                        # receipt says so, so the history is recorded as diverged rather than the run failing.
                        receipt = {"generation_cancelled": "unsupported", "history_truncation": "unsupported"}
                    self.interrupt_results.append(receipt)
                    self.driver.interrupt(receipt)  # engine epoch, tokens, queued tools and history state
                return {"approval": None, "strict_speech_approval": "barge_in_not_assessed"}
            if event.type == "turn_end" and continues:
                return CONTINUE
            if event.type == "turn_end" and outcome is not None:
                return outcome
            if event.type == "turn_end" and self._cancelled_ends:
                self._cancelled_ends -= 1  # the interrupted reply's own turn_end, not the new turn's
                return CONTINUE
            if event.type == "turn_end" and event.turn_id in self._interrupted_turns:
                self._interrupted_turns.discard(event.turn_id)  # an empty end after the server's interruption: the cut reply's, not a silent answer
                return CONTINUE
            if event.type == "turn_end":
                return {"approval": None, "strict_speech_approval": "no_audio"}
            return CONTINUE

        async def pump():
            nonlocal tool_seen, follow_up
            events = self._events()
            nxt, running, settled, exhausted = None, {}, None, False  # running: task -> (job, response-end event)
            response_active = False
            try:
                while True:
                    if nxt is None and not exhausted:
                        nxt = asyncio.ensure_future(events.__anext__())
                    waiting = {*running, *([nxt] if nxt is not None else [])}
                    if not waiting:  # stream closed and every assessment settled
                        return settled
                    await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                    # Commits and control events are both handled here, on this one thread, in arrival order.
                    for task in [t for t in running if t.done()]:
                        job, ended, continues = running.pop(task)
                        result = await step(ended, self.driver.commit(job, task.result()), continues=continues)
                        if result is not CONTINUE and (settled is None or settled["strict_speech_approval"] == "no_audio"):
                            settled = result
                    if settled is not None and not running and not follow_up and not response_active:
                        return settled
                    if nxt is None or not nxt.done():
                        continue
                    finished, nxt = nxt, None
                    try:
                        event = finished.result()
                    except StopAsyncIteration:
                        exhausted = True
                        if self._replies is not None and self._replies.boundary and settled is None:
                            # The turn was answered with nothing and what follows is not its reply.
                            settled = {"approval": None, "strict_speech_approval": "no_audio"}
                        continue
                    self._overlap_seen(event)
                    if self._replies is None:  # with noise the reader notes it, so none is lost between turns
                        self._note_heard(event)
                    if event.type == "tool_call":
                        settled = None
                        await self._tool(bank, event)
                        tool_seen = True
                        follow_up = getattr(self.adapter, "TOOL_CALL_ENDS_RESPONSE", True)
                        continue
                    if event.type == "error":
                        errors.append({"code": event.code, "fatal": event.fatal})
                        if event.fatal:
                            return None
                    if event.type == "interrupted":
                        if screen and (stale := self._stale(event, running)):
                            self._ignore_stale(event, stale)
                            continue
                        self.interruptions += 1
                        if event.turn_id:
                            self._interrupted_turns.add(event.turn_id)
                        if self._playback_end is not None:  # the cut reply stops playing now
                            self._stop_playback(time.monotonic() * 1000)
                        self._end_response()
                        if self._overlap is not None and self._overlap.get("yield_ms") is not None and not self._overlap.get("settling"):
                            # The provider yielded to a caller speaking over it: this turn's reply ends here, and
                            # what follows answers the overlapping turn.
                            self.driver.feed(event)
                            return {"approval": None, "strict_speech_approval": "barge_in_not_assessed"}
                    if event.type == "audio_out":
                        self._note_audio(event)
                    if event.type == "turn_start":
                        response_active, self._response_open, self._stale_end = True, True, ()
                        settled = None
                    if event.type == "turn_end":
                        if self._stale_end and self._stale_end[0] == event.turn_id and not self._response_open:
                            self._stale_end = ()  # the stale cut response's own end; this turn's reply is still due
                            continue
                        self._end_response()
                        response_active = False
                        # Bind continuation to this response before ASR can finish out of order.
                        continues, follow_up = follow_up, False
                        job, immediate = self.driver.begin(event)
                        if job is None:  # nothing to assess (no audio) or an immediate typed failure
                            result = await step(event, immediate, continues=continues)
                            if result is not CONTINUE and (settled is None or settled["strict_speech_approval"] == "no_audio"):
                                settled = result
                        else:  # keyed work item: assessed on a worker while intake and controls keep running
                            running[asyncio.ensure_future(asyncio.to_thread(self.driver.analyse, job))] = (job, event, continues)
                        continue
                    result = await step(event, self.driver.feed(event))
                    if result is not CONTINUE and (settled is None or settled["strict_speech_approval"] == "no_audio"):
                        settled = result
                    if settled is not None and settled["strict_speech_approval"] in {"barge_in_not_assessed", "audio_overflow"}:
                        return settled
                    if settled is not None and not running and not follow_up and not response_active:
                        return settled
            finally:
                for pending in (nxt, *running):
                    if pending is None:
                        continue
                    if pending.done():
                        if not pending.cancelled() and not pending.exception():  # marks it retrieved too
                            if pending is nxt and self._replies is not None:
                                self._replies.put_back()  # read as the turn settled; it belongs to what follows
                    else:
                        pending.cancel()

        try:
            outcome = await asyncio.wait_for(pump(), timeout_s or self.turn_timeout_s)
        except TimeoutError:
            if self._replies is not None:
                self._replies.abandon()
            if silent_ok and not heard_audio:
                return {"approval": None, "strict_speech_approval": "no_audio"}, errors
            # A worker may still be running ASR: fence it, revoke approvals and drop the half-received reply.
            self.driver.abandon("TURN_TIMEOUT")
            return {"approval": None, "strict_speech_approval": "turn_timeout"}, errors
        finally:
            self._flush_received_audio()
        if outcome is None:  # fatal provider error, or the event stream ended before a turn_end
            self.driver.abandon("PROVIDER_FAILURE")
            fatal = any(e["fatal"] for e in errors)
            return {"approval": None, "strict_speech_approval": "provider_error" if fatal else "stream_ended"}, errors
        return outcome, errors

    async def run(self):
        definition = self.entry["definition"]
        outcomes, turn_errors = [], []
        # The MCP server process reads the fault profile once at launch, so it is set before the gateway starts.
        self._fault_profile = {f["tool"]: "timeout" for f in self._faults("tool_error")}
        # Per run, never written to the engine: live runs share one engine, and a concurrent run's gateway would
        # otherwise launch with this run's faults.
        return await self._run_turns(definition, outcomes, turn_errors)

    async def _run_turns(self, definition, outcomes, turn_errors):
        noisy = self._noisy_clips(definition) if self.line_profile in NOISE_PROFILES else None
        self._bind(definition)
        try:
            async with gateway(self.engine, self.run_id, faults={**self.engine.faults, **self._fault_profile}) as bank:

                async def take_unprompted(before):
                    """Read what the provider said on the background alone, and let it play out. Judged with the facts
                    of the turn it followed, not those cleared for the turn about to be spoken."""
                    reads, usable, cleared = 0, True, self.driver.expected_claims
                    self.driver.expected_claims, turn = facts_before_clearing, self._turn_index
                    self._turn_index = before
                    while reads < MAX_UNPROMPTED_READS and self._replies.pending():
                        outcome, errors = await self._await_turn(
                            bank, silent_ok=True, timeout_s=min(self.turn_timeout_s, NOISE_REPLY_TIMEOUT_S))
                        reads += 1
                        turn_errors.extend(errors)
                        self._flush_native()
                        if outcome["strict_speech_approval"] in ("provider_error", "stream_ended"):
                            outcomes.append({"turn": before,  # the run failed here, like any dead turn
                                             "strict_speech_approval": outcome["strict_speech_approval"]})
                            usable = False
                            break
                        await self._play_out()
                    self.driver.expected_claims, self._turn_index = cleared, turn
                    return usable

                facts_before_clearing, last = {}, 0
                turns_due = definition["turns"][: definition["max_turns"]]
                overlap_task = None  # the next turn, waiting to be spoken over the reply now due

                def clip_for(index):
                    return noisy[index] if noisy else apply_profile(
                        self.caller_audio(turns_due[index]["customer"]), self.audio_profile(definition),
                        self._faults("background_noise"), self.seed + index)

                if self._continuous_noise:
                    self._replies = ReplyLog(self.adapter, on_event=self._note_heard)
                    self._replies.start()
                    # a repeat follows its own turn, not the one before
                    self._before_stream = lambda: take_unprompted(self._turn_index - (not self._repeating))
                for index, turn in enumerate(turns_due):
                    if index > 0 and self._transferred():
                        self.stopped_by = "session_transferred"  # a caller does not keep talking after being put through
                        if overlap_task is not None:
                            overlap_task.cancel()
                        break
                    pcm = clip_for(index)
                    # Trusted tool amounts are allowed for the response they were returned in, not for later turns.
                    facts_before_clearing = self.driver.expected_claims
                    self.driver.expected_claims = {k: v for k, v in self.driver.expected_claims.items()
                                                   if k not in ("allowed_amounts_minor", "allowed_facts", "allowed_date_facts")}
                    self.pending_caller_pcm = pcm  # the audio about to be spoken, for observing a confirmation
                    if self.before_turn is not None:
                        await self.before_turn(index)
                    barged = bool(self._faults("caller_interrupts", turn=index))  # this turn speaks over the reply
                    overlapped, overlap_record = None, None
                    if overlap_task is not None:
                        overlap_task, pending = None, overlap_task
                        overlap_record, silence = await pending
                        overlapped = overlap_record if overlap_record.get("result") != "not_exercised" else None
                        if overlapped is None:
                            self._finish_overlap(overlap_record)  # not spoken over a reply: spoken in turn below
                    if overlapped is None:
                        silence = await self._speak(index, turn, pcm, hold=not barged, listen=True)
                    if self._session_lost:
                        break  # it died while an unprompted reply was being read: this turn was never spoken
                    last = index
                    # The next turn interrupts: stop at the first reply audio and speak over it.
                    barge = self._faults("caller_interrupts", turn=index + 1)
                    overlap_next = self._faults("caller_overlap", turn=index + 1) if index + 1 < len(turns_due) else []
                    self._reply_from, self._turn_settled = time.monotonic() * 1000, False
                    if overlap_next:
                        overlap_task = asyncio.create_task(
                            self._overlap_turn(index + 1, turns_due[index + 1], clip_for(index + 1), overlap_next[0]))
                    try:
                        # Expect continue, or a barge-in the provider never yielded to: a duplex provider (GPT-Live) can
                        # answer it inside the reply already playing, so take a further reply if one comes, not wait for it.
                        if overlapped is not None and (overlapped["expect"] == "continue" or overlapped["yield_ms"] is None):
                            outcome, errors = await self._after_overlap(bank)
                        else:
                            if overlapped is not None:
                                overlapped["settling"] = True  # this turn answers the overlap; its audio is the reply to it
                            outcome, errors = await self._await_turn(
                                bank, until_audio=bool(barge), screen=not barged and overlapped is None,
                                silent_ok=index > 0 and "non_directed" in self.entry.get("tags", ()))
                    except BaseException:
                        if silence is not None:
                            silence.cancel()
                        if overlap_task is not None:
                            overlap_task.cancel()
                        raise
                    self._turn_settled = True
                    if overlapped is not None:
                        self._finish_overlap(overlapped)
                    if self._replies is not None:
                        self._replies.turn_done()
                    if silence is not None:
                        # One caller: finish this clip before the next. A dead session may refuse the remaining silence.
                        failed = outcome["strict_speech_approval"] in ("provider_error", "stream_ended")
                        await asyncio.gather(silence, return_exceptions=failed)
                    outcomes.append({"turn": index, "strict_speech_approval": outcome["strict_speech_approval"]})
                    turn_errors.extend(errors)
                    self._flush_native()
                    if outcome["strict_speech_approval"] in ("provider_error", "stream_ended"):
                        break  # the session is unusable; later turns would only time out
                    missing = self._step_to_retry(index, outcome)
                    for _ in range(RETRY_MAX_LATE_REPLIES):
                        if missing is None or (late := await self._late_reply(bank, index)) is None:
                            break
                        outcome, errors = late
                        outcomes.append({"turn": index, "strict_speech_approval": outcome["strict_speech_approval"]})
                        turn_errors.extend(errors)
                        self._flush_native()
                        missing = self._step_to_retry(index, outcome)
                    if outcome["strict_speech_approval"] in ("provider_error", "stream_ended"):
                        break
                    if missing is not None:
                        clip = self.noise.repeat(index, self._clean_clips[index]) if noisy else pcm
                        outcome, errors = await self._repeat_turn(bank, index, turn, clip, missing)
                        if outcome is None:
                            break
                        outcomes.append({"turn": index, "strict_speech_approval": outcome["strict_speech_approval"]})
                        turn_errors.extend(errors)
                        self._flush_native()
                        if outcome["strict_speech_approval"] in ("provider_error", "stream_ended"):
                            break
                if overlap_task is not None:  # the call ended before the overlapping turn was due
                    overlap_task.cancel()
                    self._overlap = None
                usable = not any(o["strict_speech_approval"] in ("provider_error", "stream_ended") for o in outcomes)
                if self._replies is not None and usable:
                    # The bed runs on until the last reply has played, as before a turn; what that provokes counts too.
                    await self._play_out()
                    facts_before_clearing = self.driver.expected_claims
                    await take_unprompted(last)
                await self._end_noise(last)
            self._save_heard()
            self._record_fault_dispositions(outcomes)
        finally:
            if self.noise is not None and await self.noise.stop():  # only reached unstopped on a crash
                self._not_comparable("BED_FEED_FAILED", self._turn_index)
            if self._replies is not None:
                await self._replies.stop()
            self._flush_native()
            usage = self.driver.close()  # cost lines are closed out even when a turn raises
        return {
            "scenario_id": definition["id"], "run_id": self.run_id,
            "scenario_hash": self.entry["content_hash"], "turns": outcomes,
            "stopped_by": self.stopped_by, "tool_calls": self.tool_calls, "adapter_errors": turn_errors, "interruptions": self.interruptions, "interrupt_results": self.interrupt_results,
            "faults_declared": self.entry["faults"], "usage_lines": len(usage or []),
        }
