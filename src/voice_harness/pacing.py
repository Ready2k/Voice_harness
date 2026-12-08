"""Real-time pacing for audio senders."""
from __future__ import annotations

import asyncio
import time


class Pacer:
    """Await ``wait(frame_seconds)`` after sending each frame.

    Frames are paced against one monotonic schedule, so time spent sending and recording never accumulates into a
    stream slower than real time (sleeping a whole frame after each send does). A gap longer than ``max_catch_up_s``
    (an idle queue, a stall) restarts the schedule rather than releasing the missed time as a burst.
    """

    def __init__(self, max_catch_up_s: float = 0.1):
        self.max_catch_up_s, self.due = max_catch_up_s, None

    async def wait(self, seconds: float) -> None:
        now = time.monotonic()
        if self.due is None or now - self.due > self.max_catch_up_s:
            self.due = now
        self.due += seconds
        await asyncio.sleep(max(0.0, self.due - now))
