"""Phase 0 live probe for PolyAI Dialog-RSN-1 (``wss://api.studio.poly.ai/v1/realtime``, spec section 3 procedure).

Speaks the raw wire protocol rather than driving the adapter, so nothing is taken from OpenAI Realtime by analogy: a row
is marked only when PolyAI itself sent the event. Makes billed calls (connected time plus text tokens).
Usage (key from ``POLYAI_API_KEY``, ``POLY_API_KEY`` or ``polyai``; never printed or logged):
    PYTHONPATH=src python scripts/probe/polyai_probe.py [--no-speech] [--max-seconds 240]
Writes ``polyai-probe-<ts>.jsonl`` and ``polyai-observations-<ts>.json`` to artifacts/phase0/ (audio = length + hash).
Build the report with ``python -m voice_harness.probe from-polyai-observations <observations.json> --report-id <id>``.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import websockets

from voice_harness.adapters.polyai_realtime import (
    DEFAULT_MODEL,
    DEFAULT_URL,
    LONG_REPLY_PROMPT,
    URL_ENV,
    key_from_env,
)
from voice_harness.pacing import Pacer

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "artifacts" / "phase0"
RATE = 24000
CHUNK = 960  # 20 ms of 24 kHz s16le
TOOL = {"type": "function", "name": "get_account_summary", "description": "Look up an account's nickname and balance.",
        "parameters": {"type": "object", "properties": {"account_id": {"type": "string"}}, "required": ["account_id"]}}
# Prompts matter here: in the 13 December 2026 10:40 and 10:41 runs the model declined to read out "policy text" and either
# declined to count to thirty or said one number, so the tool and interruption stages had nothing to observe.
INSTRUCTIONS = ("Banking test assistant. Keep answers to one short sentence unless asked for more detail. "
                "Use get_account_summary for account questions.")
ALIGNMENT_WORDS = ("align", "timestamp", "word_time", "start_ms", "end_ms", "viseme")


def redact(ev: dict) -> dict:
    """Audio becomes length + hash; everything else in this synthetic session is kept."""
    out = dict(ev)
    for key in ("audio", "delta"):
        value = out.get(key)
        if isinstance(value, str) and (key == "audio" or ev.get("type") == "response.output_audio.delta"):
            out[key] = {"b64_len": len(value), "sha": hashlib.sha256(value.encode()).hexdigest()[:16]}
    return out


def keys_of(obj) -> set[str]:
    if isinstance(obj, dict):
        return set(obj).union(*(keys_of(v) for v in obj.values()))
    return set().union(*(keys_of(v) for v in obj)) if isinstance(obj, list) else set()


class Probe:
    def __init__(self, out: Path = OUT):
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H-%M-%S-%f")[:-3] + "Z"
        out.mkdir(parents=True, exist_ok=True)
        self.log_path, self.obs_path = out / f"polyai-probe-{stamp}.jsonl", out / f"polyai-observations-{stamp}.json"
        self.seq, self.connected = 0, 0.0
        self.evidence: dict[str, list[str]] = {}
        self.notes: dict[str, list[str]] = {}
        self.outcomes: dict[str, object] = {}
        self.tokens = {"input": 0, "cached": 0, "output": 0, "audio": 0}
        self.meta: dict = {"startedAt": datetime.now(UTC).isoformat(), "python": sys.version.split()[0],
                           "websockets": websockets.__version__}

    def mark(self, row: str, ev_id: str, note: str | None = None) -> None:
        self.evidence.setdefault(row, []).append(ev_id)
        if note:
            self.note(row, note)

    def note(self, row: str, text: str) -> None:
        self.notes.setdefault(row, []).append(text)

    def log(self, session: str, direction: str, ev: dict) -> str:
        self.seq += 1
        ev_id = f"poly_ev_{self.seq}"
        with self.log_path.open("a") as f:
            f.write(json.dumps({"id": ev_id, "t": datetime.now(UTC).isoformat(), "session": session, "dir": direction,
                                "type": ev.get("type", "?"), "detail": redact(ev)}) + "\n")
        return ev_id

    def write(self, model: str) -> None:
        spend = self.connected / 60 * 0.02 + ((self.tokens["input"] - self.tokens["cached"]) * 2 + self.tokens["cached"] * 0.2
                                              + self.tokens["output"] * 5) / 1e6
        self.meta.update(connectedSeconds=round(self.connected, 1), tokens=self.tokens, estimatedUsd=round(spend, 4))
        self.obs_path.write_text(json.dumps({
            "meta": self.meta, "evidence": self.evidence, "notes": self.notes, "outcomes": self.outcomes,
            "log_file": f"artifacts/phase0/{self.log_path.name}",
            "flags": {"sdk": f"websockets {websockets.__version__} python {self.meta['python']}", "model": model}}, indent=2) + "\n")


class Session:
    def __init__(self, probe: Probe, label: str):
        self.p, self.label = probe, label
        self.events: list[tuple[str, dict]] = []
        self.ws = self.reader = None
        self.audio: dict[str, int] = {}  # item id -> received PCM bytes

    async def open(self):
        self.ws = await websockets.connect(os.environ.get(URL_ENV) or DEFAULT_URL, max_size=None, open_timeout=15,
                                           additional_headers={"X-API-KEY": key_from_env()})
        self.opened = time.monotonic()
        self.reader = asyncio.create_task(self._read())
        return await self.wait("session.created", 15)

    async def _read(self) -> None:
        try:
            async for raw in self.ws:
                ev = json.loads(raw)
                if ev.get("type") == "response.output_audio.delta":
                    item = ev.get("item_id")
                    self.audio[item] = self.audio.get(item, 0) + len(base64.b64decode(ev["delta"]))
                if ev.get("type") == "response.done":
                    usage = (ev.get("response") or {}).get("usage") or {}
                    details = usage.get("input_token_details") or {}
                    self.p.tokens["input"] += details.get("text_tokens") or 0
                    self.p.tokens["audio"] += details.get("audio_tokens") or 0
                    self.p.tokens["cached"] += details.get("cached_tokens") or 0
                    self.p.tokens["output"] += usage.get("output_tokens") or 0
                self.events.append((self.p.log(self.label, "in", ev), ev))
        except Exception as e:  # noqa: BLE001
            self.p.log(self.label, "in", {"type": "ws_closed", "error": type(e).__name__})

    async def send(self, ev: dict) -> str:
        i = self.p.log(self.label, "out", ev)
        await self.ws.send(json.dumps(ev))
        return i

    async def wait(self, types, timeout: float = 30.0, start: int = 0, pred=lambda e: True):
        """First (index, id, event) at or after ``start`` whose type matches, or None."""
        types = (types,) if isinstance(types, str) else types
        end, i = time.monotonic() + timeout, start
        while True:
            while i < len(self.events):
                ev_id, ev = self.events[i]
                if ev.get("type") in types and pred(ev):
                    return i, ev_id, ev
                i += 1
            if time.monotonic() > end or self.reader.done():
                return None
            await asyncio.sleep(0.02)

    async def update(self, session: dict):
        """session.update, then whichever of session.updated or error answers it."""
        start = len(self.events)
        await self.send({"type": "session.update", "session": {"type": "realtime", **session}})
        return await self.wait(("session.updated", "error"), 10, start)

    async def turn_detection(self, value):
        return await self.update({"audio": {"input": {"turn_detection": value}}})

    async def ask(self, text: str) -> int:
        start = len(self.events)
        await self.send({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}})
        await self.send({"type": "response.create"})
        return start

    async def speak(self, pcm: bytes, trail_s: float = 0.0, until=None) -> str | None:
        """Stream 20 ms frames in real time, then silence; ``until`` (event types) ends the silence early."""
        first, pacer, start = None, Pacer(), len(self.events)
        pcm += bytes(int(trail_s * 50) * CHUNK)
        for o in range(0, len(pcm), CHUNK):
            if until and any(ev.get("type") in until for _, ev in self.events[start:]):
                break
            i = await self.send({"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm[o:o + CHUNK]).decode()})
            first = first or i
            await pacer.wait(0.02)
        return first

    async def talking(self, start: int, seconds: float = 1.5, timeout: float = 30.0) -> str | None:
        """Item id once ``seconds`` of a reply's audio has arrived."""
        end = time.monotonic() + timeout
        while time.monotonic() < end and not self.reader.done():
            for _, ev in self.events[start:]:
                item = ev.get("item_id")
                if ev.get("type") == "response.output_audio.delta" and self.audio.get(item, 0) >= seconds * RATE * 2:
                    return item
            if any(ev.get("type") == "response.done" for _, ev in self.events[start:]):
                return None  # the reply ended too soon to interrupt
            await asyncio.sleep(0.02)
        return None

    async def truncate(self, item_id: str) -> tuple[str, str | None]:
        ms = self.audio.get(item_id, 0) * 1000 // (RATE * 2) // 2
        start = len(self.events)
        await self.send({"type": "conversation.item.truncate", "item_id": item_id, "content_index": 0, "audio_end_ms": ms})
        got = await self.wait(("conversation.item.truncated", "error"), 5, start)
        if got is None:
            return "no reply", None
        return ("acknowledged" if got[2]["type"] == "conversation.item.truncated" else error_code(got[2])), got[1]

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.ws.close()
        if self.reader:
            self.reader.cancel()
        self.p.connected += time.monotonic() - self.opened


def error_code(ev: dict) -> str:
    err = ev.get("error") or {}
    return f"error {err.get('code') or err.get('type')} param={err.get('param')}"


async def tool_and_reply(p: Probe, s: Session) -> None:
    start = await s.ask("What is the nickname on account ACC-001?")
    call = await s.wait(("response.function_call_arguments.done", "response.done"), 30, start)
    if not call or call[2]["type"] == "response.done":
        p.note("tool_arguments_and_results", "the model answered without calling the tool" if call else "no function call within 30 s")
        return
    i, ev_id, ev = call
    await s.wait("response.done", 15, i)  # one response at a time: the calling response must end first
    start = len(s.events)
    await s.send({"type": "conversation.item.create", "item": {
        "type": "function_call_output", "call_id": ev["call_id"],
        "output": json.dumps({"account_id": "ACC-001", "nickname": "Heliotrope", "balance": "412.00", "currency": "GBP"})}})
    ack = await s.wait(("conversation.item.added", "conversation.item.done"), 5, start,
                       lambda e: (e.get("item") or {}).get("call_id") == ev["call_id"])
    await s.send({"type": "response.create"})
    said = await s.wait("response.output_audio_transcript.done", 30, start)
    done = await s.wait("response.done", 45, start)
    used = bool(said and "heliotrope" in said[2].get("transcript", "").lower())
    p.outcomes["tool_result_used"] = used
    if used:  # the round trip counts only when the spoken reply carries a word only the result contained
        p.mark("tool_arguments_and_results", ev_id, f"function call {ev.get('name')} {str(ev.get('arguments'))[:100]}")
        p.mark("tool_arguments_and_results", said[1], "spoken reply used the tool result")
        if ack:
            p.mark("tool_arguments_and_results", ack[1], "function_call_output acknowledged as a conversation item")
    else:
        p.note("tool_arguments_and_results", "the spoken reply did not use the tool result")
    audio = await s.wait("response.output_audio.delta", 1, start)
    if audio:
        p.mark("audio_out", audio[1], "response.output_audio.delta received")
    if said:
        p.mark("transcript_finality", said[1], "assistant transcript: .delta increments then .done")
    if done:
        p.mark("turn_signalling", done[1], f"response.created opens and response.done ({(done[2].get('response') or {}).get('status')}) ends a reply")
        usage = (done[2].get("response") or {}).get("usage")
        if usage and usage.get("total_tokens"):
            p.mark("usage_granularity", done[1], f"response.done usage fields: {sorted(usage)}; input details {sorted(usage.get('input_token_details') or {})}")


async def push_to_talk(p: Probe, s: Session, synth) -> None:
    start = len(s.events)
    first = await s.speak(synth("Hello, what can you help me with today?", trail_ms=200))
    await s.send({"type": "input_audio_buffer.commit"})
    await s.send({"type": "response.create"})
    committed = await s.wait("input_audio_buffer.committed", 5, start)
    heard = await s.wait("conversation.item.input_audio_transcription.completed", 20, start)
    if committed:
        p.mark("turn_signalling", committed[1], "push-to-talk: input_audio_buffer.committed, then response.create")
    if heard and "help me" in heard[2].get("transcript", "").lower():
        p.mark("audio_in", first, "synthetic speech appended as 20 ms frames")
        p.mark("audio_in", heard[1], f"transcribed as {heard[2]['transcript'].strip()[:80]!r}")
        p.mark("transcript_finality", heard[1], f"caller transcript .completed, usage type {(heard[2].get('usage') or {}).get('type')}")
    else:
        p.note("audio_in", "the synthetic speech was not recognisably transcribed within 20 s")
    await s.wait("response.done", 40, start)


async def client_cancel(p: Probe, s: Session) -> None:
    start = await s.ask(LONG_REPLY_PROMPT)
    item = await s.talking(start)
    if not item:
        p.note("cancel_truncate", "the reply was too short to cancel")
        return
    mark = len(s.events)
    await s.send({"type": "response.cancel"})
    done = await s.wait("response.done", 10, mark)
    status = (done[2].get("response") or {}).get("status") if done else None
    p.outcomes["client_cancel"] = status or "no response.done"
    if status == "cancelled":
        p.mark("cancel_truncate", done[1], "client response.cancel ended the reply with status cancelled")
    result, ev_id = await s.truncate(item)
    p.outcomes["truncate_after_client_cancel"] = result
    p.note("cancel_truncate", f"truncate after a client cancel: {result}")
    if result == "acknowledged":
        p.mark("cancel_truncate", ev_id)


async def barge_in(p: Probe, s: Session, synth) -> None:
    """The AC-09 configuration: server turn detection with create_response false, speech over a long reply."""
    await s.turn_detection({"type": "server_vad", "create_response": False})
    start = await s.ask(LONG_REPLY_PROMPT)
    item = await s.talking(start)
    if not item:
        p.note("cancel_truncate", "the reply was too short to barge in on")
        return
    mark = len(s.events)
    await s.speak(synth("Stop. Please stop talking, I have a question.", trail_ms=200), trail_s=4, until=("response.done",))
    started = await s.wait("input_audio_buffer.speech_started", 1, mark)
    done = await s.wait("response.done", 5, mark)
    status = (done[2].get("response") or {}).get("status") if done else None
    p.outcomes["barge_in"] = status or "reply not ended"
    p.note("cancel_truncate", f"caller speech over a reply: speech_started {'seen' if started else 'not seen'}, reply status {status}")
    if started and status == "cancelled":
        p.mark("cancel_truncate", started[1], "server cancelled the reply on caller speech")
        p.mark("cancel_truncate", done[1])
    if status != "cancelled":
        await s.send({"type": "response.cancel"})
        await s.wait("response.done", 5, mark)
    result, ev_id = await s.truncate(item)
    p.outcomes["truncate_after_barge_in"] = result
    p.note("cancel_truncate", f"truncate after the barge-in: {result}")
    if result == "acknowledged":
        p.mark("cancel_truncate", ev_id)
        at = len(s.events)
        await s.send({"type": "conversation.item.retrieve", "item_id": item})
        kept = await s.wait("conversation.item.retrieved", 5, at)
        if kept:
            text = " ".join(c.get("transcript") or c.get("text") or "" for c in (kept[2].get("item") or {}).get("content") or [])
            p.note("cancel_truncate", f"history kept after truncation: {text.strip()[:120]!r}")


async def model_turn(p: Probe, s: Session, synth) -> None:
    await s.turn_detection({"type": "server_vad", "create_response": True})
    start = len(s.events)
    await s.speak(synth("What is the capital of France?", trail_ms=200), trail_s=10, until=("response.created",))
    stopped = await s.wait("input_audio_buffer.speech_stopped", 1, start)
    created = await s.wait("response.created", 1, start)
    p.outcomes["model_decided_turn"] = bool(stopped and created)
    if stopped and created:
        p.mark("turn_signalling", stopped[1], "model-decided turn: speech_started, speech_stopped, then a reply with no commit")
    else:
        p.note("turn_signalling", "no model-decided turn within 10 s of silence")
    await s.wait("response.done", 20, start)


async def refusals(p: Probe, s: Session) -> None:
    for key, session in (("mcp_tool", {"tools": [{"type": "mcp", "server_label": "x", "server_url": "https://example.com/mcp"}]}),
                         ("interrupt_response_false", {"audio": {"input": {"turn_detection": {"type": "server_vad", "interrupt_response": False}}}})):
        got = await s.update(session)
        refused = bool(got and got[2]["type"] == "error")
        p.outcomes[key] = error_code(got[2]) if refused else "accepted" if got else "no reply"
        if key == "mcp_tool":
            p.note("direct_mcp", f"session.update with an MCP tool: {p.outcomes[key]}")
            if refused:
                p.mark("direct_mcp", got[1])
        else:
            p.note("turn_signalling", f"interrupt_response false: {p.outcomes[key]}")


async def run(p: Probe, synth) -> int:
    s = Session(p, "s1")
    sessions = [s]
    try:
        created = await s.open()
        if not created:
            print("no session.created", file=sys.stderr)
            return 1
        session = created[2].get("session") or {}
        p.meta["sessionCreated"] = {k: session.get(k) for k in ("model", "type", "output_modalities", "expires_at")}
        fmt = {"type": "audio/pcm", "rate": RATE}
        updated = await s.update({"instructions": INSTRUCTIONS, "tools": [TOOL], "tool_choice": "auto", "output_modalities": ["audio"],
                                  "audio": {"input": {"format": fmt, "turn_detection": None}, "output": {"format": fmt}}})
        if not updated or updated[2]["type"] == "error":
            print("session.update refused:", error_code(updated[2]) if updated else "no reply", file=sys.stderr)
            return 1
        effective = updated[2].get("session") or {}
        p.meta["sessionUpdated"] = {"model": effective.get("model"), "audio": effective.get("audio")}
        for side in ("input", "output"):
            echoed = ((effective.get("audio") or {}).get(side) or {}).get("format")
            if echoed:
                p.mark(f"{side}_codecs_rates", updated[1], f"session.updated reports {json.dumps(echoed)}")
            else:
                p.note(f"{side}_codecs_rates", "session.updated reports no format")
        await tool_and_reply(p, s)
        if synth:
            await push_to_talk(p, s, synth)
        await client_cancel(p, s)
        if synth:
            await barge_in(p, s, synth)
            await model_turn(p, s, synth)
        await refusals(p, s)
        seen = set().union(*(keys_of(ev) for _, ev in s.events))
        hits = sorted(k for k in seen if any(w in k.lower() for w in ALIGNMENT_WORDS))
        p.note("audio_alignment", f"fields that could carry timing: {hits or 'none'}; none aligns reply words to audio unless listed")
        await s.close()
        s2 = Session(p, "s2")
        sessions.append(s2)
        again = await s2.open()
        if again:
            p.mark("reconnect_resume", again[1], "a fresh connection after close succeeded; it is a new session, not a resumed one")
        return 0
    finally:
        for x in sessions:
            if x.ws is not None and x.reader and not x.reader.cancelled() and x.ws.state.name != "CLOSED":
                await x.close()
        p.meta["eventTypes"] = sorted({ev.get("type") for x in sessions for _, ev in x.events})


async def main(speech: bool, max_seconds: float, out: Path = OUT, synth=None) -> int:
    if not key_from_env():
        print("no PolyAI key set", file=sys.stderr)
        return 2
    if speech and synth is None:
        from voice_harness.adapters.openai_realtime import synth_caller_pcm as synth
    p = Probe(out)
    try:
        code = await asyncio.wait_for(run(p, synth if speech else None), max_seconds)
    except TimeoutError:
        p.meta["stopped"] = f"wall-clock cap of {max_seconds} s reached"
        code = 1
    finally:
        p.write(DEFAULT_MODEL)
    print("observations:", p.obs_path)
    print(json.dumps({"evidenceRows": {k: len(v) for k, v in p.evidence.items()}, "outcomes": p.outcomes,
                      "connectedSeconds": p.meta["connectedSeconds"], "tokens": p.tokens, "estimatedUsd": p.meta["estimatedUsd"],
                      "stopped": p.meta.get("stopped")}, indent=2))
    return code


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-speech", action="store_true")
    ap.add_argument("--max-seconds", type=float, default=240, help="hard cap on the whole probe, which bounds connected-time cost")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(not a.no_speech, a.max_seconds)))
