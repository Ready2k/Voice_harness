"""Which output answers which caller turn, when a provider hears a continuous noise bed.

On a clean line a provider only speaks when spoken to, so output can be read as it is asked for. With noise between the
turns it may speak at any time, so ``ReplyLog`` reads the adapter for the whole call and places every reply when it
*arrives*, not when something happens to read it:

* a reply that begins after a caller turn's speech has started, and before the harness has finished with that turn,
  answers it (plus the replies that follow its tool calls);
* every other reply is unprompted: counted one by one (a tool call and its follow-up are one reply), never a caller turn's
  first audio, and never handed to a turn that already has its answer, so it cannot change that turn's verdict;
* late audio that names an item of an interrupted reply belongs to that reply and is dropped; late audio that names no
  item cannot be placed, so it is dropped and the run flagged;
* a provider with no per-reply ``turn_start`` (Nova) gives no boundary for a new reply while one is unfinished, so the
  two merge; that only happens to a reply still open when the caller speaks, which flags the run anyway;
* output that began before a turn's speech is withheld from that turn (tool calls and errors excepted) and the run is
  flagged, because what the provider does next can no longer be attributed reliably.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import deque

from .events import PROCESS_CLOCK_DOMAIN

OUTPUT = {"audio_out", "transcript_delta", "transcript_final"}
ALWAYS_DELIVERED = {"tool_call", "error"}  # a withheld tool call would leave the provider waiting for ever
_END = object()


class _Reply:
    def __init__(self, window, after_turn, started_ms, after_answer):
        self.window, self.after_turn, self.started_ms = window, after_turn, started_ms
        self.after_answer = after_answer  # its turn already had an answer when it began
        self.items: set[str] = set()
        self.pcm: list[tuple[int, bytes]] = []  # its audio, kept in case the reply is discarded before it is assessed
        self.ended = self.audio = self.tool = self.stale = self.output = self.cut = False
        self.unread = self.withheld = 0

    @property
    def unprompted(self):
        return self.window is None or self.after_answer


class ReplyLog:
    def __init__(self, adapter, on_event=None):
        self.adapter, self.on_event = adapter, on_event
        self.follow_ups = getattr(adapter, "TOOL_CALL_ENDS_RESPONSE", True)
        self.queue: asyncio.Queue = asyncio.Queue()
        self.open: _Reply | None = None
        self.unprompted: list[_Reply] = []
        self.answered: set[int] = set()  # windows that have had their answer, spoken or deliberately empty
        self.spoke: set[int] = set()  # windows that were answered with audio
        self.ambiguous = self.boundary = False
        self._cut_items: set[str] = set()
        self._tool_tail: _Reply | None = None  # an unprompted tool call whose follow-up is still to come
        self._dangling: _Reply | None = None  # given up on by the harness, but the provider has not ended it
        self._back: deque = deque()  # read by the harness and not used
        self._read_last = None
        self._replies: list[_Reply] = []
        self._last: _Reply | None = None
        self._window, self._turn, self._task, self._error = None, 0, None, None

    def start(self):
        self._task = asyncio.create_task(self._read())

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task

    async def _read(self):
        try:
            async for event in self.adapter.receive():
                if self.on_event is not None:
                    self.on_event(event)
                reply = self._place(event)
                if reply is _END:  # late output of an interrupted reply: nobody is to hear it
                    continue
                if reply is not None:
                    reply.unread += 1
                self.queue.put_nowait((reply, event))
        except Exception as error:  # noqa: BLE001  # raised again to whoever reads next
            self._error = error
        finally:
            self.queue.put_nowait((None, _END))

    def _place(self, event):
        """The reply this event is part of (None: none; ``_END``: drop it)."""
        kind, item = event.type, getattr(event, "item_id", None)
        output = kind in OUTPUT and getattr(event, "role", "assistant") == "assistant"
        if output and item in self._cut_items:
            return _END
        if output and item is None and self.open is None and self._last is not None and self._last.cut:
            self.ambiguous = True  # no turn_start and no item: the cut reply's, or a new one?
            return _END
        starts = kind in ("turn_start", "audio_out", "tool_call") or (kind == "transcript_delta" and output)
        if self._dangling is not None:
            if kind == "turn_start":
                self._dangling = None
            elif starts:  # more of the reply that was given up on
                self.open, self._dangling = self._dangling, None
            elif kind in ("turn_end", "interrupted"):
                reply, self._dangling = self._dangling, None
                if kind == "interrupted":
                    self._cut_items |= reply.items | ({item} if item else set())
                return reply
        if starts and self.open is None:
            after_answer = self._window in self.answered
            if self._tool_tail is not None and (self._window is None or after_answer):
                self.open, self._tool_tail = self._tool_tail, None
                self.open.tool = self.open.ended = False
            else:
                self.open = _Reply(self._window, self._turn, int(time.monotonic() * 1000), after_answer)
                self._replies.append(self.open)
            self._last = None
        reply = self.open
        if reply is None:
            if kind == "interrupted" and item:
                self._cut_items.add(item)
            # A provider that reports the cut and then ends the reply: the end belongs to the reply that was cut.
            return self._last if kind == "turn_end" and self._last is not None and self._last.cut else None
        if item and output:
            reply.items.add(item)
        reply.output = reply.output or starts and kind != "turn_start"
        reply.audio = reply.audio or kind == "audio_out"
        if kind == "audio_out":
            reply.pcm.append((event.sample_rate, event.pcm))
        reply.tool = reply.tool or kind == "tool_call"
        if kind in ("turn_end", "interrupted"):
            reply.cut = kind == "interrupted"
            if reply.cut:
                self._cut_items |= reply.items | ({item} if item else set())
            self._close(ended=True)
        return reply

    def _close(self, *, ended):
        reply, self.open = self.open, None
        if reply is None:
            return
        reply.ended, self._last = ended, reply
        if not reply.unprompted:
            if reply.audio:
                self.spoke.add(reply.window)  # anything it said, a filler before a tool call included
            if not (reply.audio or reply.tool):
                if ended and not reply.cut:
                    self.answered.add(reply.window)  # the provider finished answering with nothing: what follows is new
            elif not (reply.tool and self.follow_ups):
                self.answered.add(reply.window)
            return
        if not (reply.audio or reply.tool):
            return  # an empty response is not a reply to noise
        if reply not in self.unprompted:
            self.unprompted.append(reply)
        self._tool_tail = reply if reply.tool and self.follow_ups and ended and not reply.cut else None

    def abandon(self):
        """The harness gave up waiting: whatever is still open counts as unfinished from here."""
        if self.open is not None:
            self._dangling = self.open
        self._close(ended=False)

    def speech_begins(self, turn, *, expect_quiet):
        """The caller has started speaking. With ``expect_quiet`` (every turn but a deliberate barge-in) anything still
        unread or open began too early: it is withheld. Returns (began_early, partly_read)."""
        early = partly_read = False
        self._tool_tail = None
        if expect_quiet:
            if self._dangling is not None and self._dangling.output:
                early = self._dangling.stale = True
            for reply in self._replies:
                if reply.stale or not (reply.unread or reply is self.open):
                    continue
                reply.stale = True
                if reply.output:
                    early, partly_read = True, partly_read or reply is self.open
                if reply is self.open and reply.window is not None:
                    reply.window = None
        self._window = self._turn = turn
        self.answered.discard(turn)  # a repeated line opens its turn again
        return early, partly_read

    def reopen(self, turn):
        """The caller is still waiting on ``turn``: what has begun unread, or begins now, is that turn's answer."""
        self._window = turn
        self.answered.discard(turn)
        for reply in self._replies:
            if not reply.stale and (reply.unread or reply is self.open):
                reply.window, reply.after_answer = turn, False
                if reply in self.unprompted:
                    self.unprompted.remove(reply)

    def turn_done(self):
        self._window = None

    def pending(self):
        """Has the provider said or started something that nobody has read?"""
        return any(r.output and not r.stale and (r.unread or r is self.open) for r in self._replies)

    def started_unprompted(self):
        """Unprompted replies so far, the one in progress included."""
        reply = self.open
        early = reply is not None and (reply.audio or reply.tool) and reply.unprompted and reply not in self.unprompted
        return len(self.unprompted) + bool(early)

    def put_back(self):
        """The last event handed out was not used: it is the first to be read again."""
        if self._read_last is not None:
            reply, event = self._read_last
            self._read_last = None
            if reply is not None:
                reply.unread += 1
            self._back.appendleft((reply, event))

    async def receive(self):
        """Events in arrival order. A turn's read stops (``boundary``) at a reply that came after the turn's answer: that
        is left for the read between turns."""
        self.boundary = False
        while True:
            reply, event = self._back.popleft() if self._back else await self.queue.get()
            if event is _END:
                self.queue.put_nowait((None, _END))
                if self._error is not None:
                    raise self._error
                return
            if reply is not None:
                if self._window is not None and reply.after_answer and reply.window == self._window:
                    self.boundary = True
                    self._back.appendleft((reply, event))
                    return
                reply.unread -= 1
                if reply.stale and event.type not in ALWAYS_DELIVERED:
                    reply.withheld += 1
                    continue
            self._read_last = reply, event
            yield event

    def records(self):
        """One ``noise.unprompted_reply`` content per unprompted reply; ends the one still open."""
        self.abandon()
        return [{"after_turn": r.after_turn, "started_ms": r.started_ms, "ended": r.ended, "has_audio": r.audio,
                 "turn_answered": r.after_turn in self.spoke, "cut": r.cut,
                 "assessed": r.ended and not r.unread and not r.withheld, "clock_domain_id": PROCESS_CLOCK_DOMAIN}
                for r in self.unprompted]

    def unchecked_audio(self, assessed_chunks):
        """(record index, [(rate, pcm)]) for each unprompted reply with audio that no assessment saw, whatever the
        reason. ``assessed_chunks``: keyed by ``id()``; it must hold the chunks themselves."""
        return [(n, r.pcm) for n, r in enumerate(self.unprompted)
                if any(id(pcm) not in assessed_chunks for _, pcm in r.pcm)]
