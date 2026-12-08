"""Audio must leave the harness in real time: a slow or doubled stream moves a provider's end-of-speech decision.

Each sender is driven against a transport whose sends cost 5 ms. Sleeping a whole 20 ms frame after each send then
takes at least 25% too long. The Nova input pump has its own check in test_nova_sonic.NovaInputPacing.
"""
import ast
import asyncio
import contextlib
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from voice_harness import interactive_caller
from voice_harness.adapters import openai_live
from voice_harness.adapters.elevenlabs_voice import ElevenLabsVoiceAdapter
from voice_harness.telephony_demo import DelegateDemo

FRAMES, FRAME_S, SEND_COST_S = 50, 0.02, 0.005
SOURCE = Path(__file__).resolve().parents[1] / "src" / "voice_harness"


class SlowSends:
    def __init__(self):
        self.at = []

    async def __call__(self, *args, **kwargs):
        await asyncio.sleep(SEND_COST_S)
        self.at.append(time.monotonic())


class RealTimeCase(unittest.IsolatedAsyncioTestCase):
    def assert_real_time(self, at):
        """First to last frame spans the audio between them, within 10%."""
        audio = (len(at) - 1) * FRAME_S
        self.assertGreater(at[-1] - at[0], audio * 0.9)
        self.assertLess(at[-1] - at[0], audio * 1.1)


class TelephoneSenders(RealTimeCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        control = AsyncMock()
        control.account, control.auth_token = "ACtest", "secret"
        self.demo = DelegateDemo({}, Path(temp.name) / "run", destination="01614960002", caller_id="01632960000",
                                 route_id="990022", task="Check a demo balance", control=control,
                                 adapter=AsyncMock(), asr=AsyncMock())
        self.sends = SlowSends()
        self.demo.socket, self.demo.stream_sid, self.demo.active = AsyncMock(), "MZtest", True
        self.demo.socket.send_json = self.sends

    async def test_native_audio_leaves_in_real_time(self):
        for _ in range(FRAMES):
            self.demo.native_queue.put_nowait((self.demo.epoch, self.demo.generation, self.demo.socket, b"\xff" * 160))
        task = asyncio.create_task(self.demo.native_sender())
        async with asyncio.timeout(10):
            while len(self.sends.at) < FRAMES:
                await asyncio.sleep(0.01)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self.assert_real_time(self.sends.at)

    async def test_fixed_phrase_leaves_in_real_time(self):
        phrase = next(iter(self.demo.phrases))
        self.demo.phrase_audio[phrase] = bytes(FRAMES * 960)  # 24 kHz PCM16
        self.demo.stream_ready.set()
        task = asyncio.create_task(self.demo.play_phrase(phrase))
        async with asyncio.timeout(10):
            while len(self.sends.at) < FRAMES + 1:  # the frames, then the mark
                await asyncio.sleep(0.01)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self.assert_real_time(self.sends.at[:FRAMES])


class CallerAndAdapterSenders(RealTimeCase):
    async def test_ai_caller_hears_the_reply_in_real_time(self):
        class Adapter:
            send_audio = SlowSends()

            async def request_turn(self):
                raise StopAsyncIteration

        caller = interactive_caller.RealtimeCaller(Adapter(), {}, None)
        with self.assertRaises((StopAsyncIteration, RuntimeError)):
            await caller.next_turn([("unit", bytes(FRAMES * 960))])
        self.assert_real_time(Adapter.send_audio.at)

    async def test_gpt_live_silence_leaves_in_real_time(self):
        adapter = openai_live.OpenAILiveAdapter(api_key="test")
        adapter._send = sends = SlowSends()
        task = asyncio.create_task(adapter._audio_clock())
        await asyncio.sleep(1)
        adapter._closing = True
        await task
        self.assert_real_time(sends.at)

    def elevenlabs(self):
        adapter = ElevenLabsVoiceAdapter(api_key="test", agent="agent")
        adapter._send = SlowSends()
        return adapter

    async def feed(self, adapter, seconds):
        await adapter.request_turn()
        await asyncio.sleep(seconds)
        adapter.closed = True
        await adapter._silence

    async def test_elevenlabs_silence_leaves_in_real_time(self):
        adapter = self.elevenlabs()
        await self.feed(adapter, 1)
        self.assert_real_time(adapter._send.at)

    async def test_elevenlabs_adds_no_silence_while_the_caller_is_still_streaming(self):
        # The scripted runner ends the turn as speech ends, then streams the clip's trailing silence itself.
        adapter, frame = self.elevenlabs(), bytes(960)  # 20 ms at 24 kHz

        async def caller(started):
            for i in range(FRAMES):
                await asyncio.sleep(max(0, started + i * FRAME_S - time.monotonic()))
                await adapter.send_audio(frame, {"sample_count": 480, "sample_rate": 24000})

        stream = asyncio.create_task(caller(time.monotonic()))
        await asyncio.sleep(0.01)
        await adapter.request_turn()
        await stream
        during = len(adapter._send.at)
        await asyncio.sleep(0.5)
        adapter.closed = True
        await adapter._silence
        self.assertEqual(during, FRAMES)  # only the caller's frames while they were arriving
        self.assert_real_time(adapter._send.at)  # then silence, with no time lost at the handover


def sleeps_after_sending(source):
    """Lines in loops that send and then sleep a fixed duration, which drifts by the cost of each iteration."""
    found = set()
    for loop in ast.walk(ast.parse(source)):
        if not isinstance(loop, (ast.For, ast.AsyncFor, ast.While)):
            continue
        calls = [node for node in ast.walk(loop) if isinstance(node, ast.Call)]
        if not any("send" in ast.unparse(call.func).lower() for call in calls):
            continue
        for call in calls:
            if ast.unparse(call.func) not in ("asyncio.sleep", "time.sleep") or not call.args:
                continue
            arg = call.args[0]
            fixed = (isinstance(arg, ast.Constant) and 0.01 <= arg.value <= 0.1  # shorter: polling
                     or isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Div)
                     and not any(isinstance(node, ast.Sub) for node in ast.walk(arg))
                     or "interval" in ast.unparse(arg))
            if fixed:
                found.add(call.lineno)
    return sorted(found)


class NoNewFixedSleepSenders(unittest.TestCase):
    def test_the_check_catches_each_shape_this_repository_has_had(self):
        for sleep in ("0.02", "CHUNK_MS / 1000", "len(raw) / 8000", "self.pump_interval_s"):
            planted = textwrap.dedent(f"""
                async def pump(self):
                    while True:
                        await self._send(frame)
                        await asyncio.sleep({sleep})
                """)
            self.assertEqual(sleeps_after_sending(planted), [5], sleep)

    def test_no_sender_sleeps_a_fixed_frame_after_sending(self):
        found = [f"{path.relative_to(SOURCE)}:{line}" for path in sorted(SOURCE.rglob("*.py"))
                 for line in sleeps_after_sending(path.read_text())]
        self.assertEqual(found, [], "pace audio with voice_harness.pacing.Pacer")
