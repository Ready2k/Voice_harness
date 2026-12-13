"""PolyAI Dialog-RSN-1 adapter (``polyai-live``).

Dialog-RSN-1 is wire-compatible with OpenAI Realtime (docs.poly.ai, "Build a voice agent using the OpenAI Realtime
API" and the Dialog-RSN-1 API reference, read 9 December 2026), so this reuses ``OpenAIRealtimeAdapter`` and changes
only what the reference says differs:

* ``wss://api.studio.poly.ai/v1/realtime`` with ``X-API-KEY``. A key only works on the host of the Studio that
  issued it (a regional workspace uses e.g. ``wss://api.us.poly.ai/v1/realtime``: set ``POLYAI_REALTIME_URL``).
  The ``model`` is ignored; sessions report the current model, ``dialog-rsn-1.1``.
* The session sends no ``model``, ``audio.input.transcription`` or OpenAI voice name: all are accepted and ignored,
  and caller transcripts arrive anyway. Unset, the deployment's default (Cartesia) voice speaks.
* Turn timing comes from the model. Only ``create_response`` is read from ``turn_detection``; ``null`` is
  push-to-talk (commit, then ``response.create``), which is how the harness's scripted caller hands over a turn.
* A confirmed barge-in cancels the reply (``response.done`` status ``cancelled``); truncation cuts history on
  replies the server spoke. Function tools only, one call per turn, ``tool_choice`` ``auto`` only.
* Billing is connected time ($0.02 a minute, billed per second from WebSocket open to close) plus text tokens (limits
  and pricing page, read 13 December 2026). Tokens are provider-reported on ``response.done``. No event reports
  connected time, so the harness times the open socket itself and hands it over at close as ``connected_seconds``.

Runs are verified only while the capability report is current (7 days) with a passing AC-09 bound to it; otherwise they are
labelled ``diagnostic_unverified``. Audio and the key are never logged.
"""

from __future__ import annotations

import os
import time
from typing import Any

from . import SUPPORTED, Usage
from .openai_realtime import SAMPLE_RATE, OpenAIRealtimeAdapter
from .openai_realtime import conformance_factory as openai_conformance_factory

KEY_ENV = "POLYAI_API_KEY"
KEY_ALIASES = ("POLYAI_API_KEY", "POLY_API_KEY", "polyai")  # the docs use POLY_API_KEY; a bare lowercase name also works
URL_ENV = "POLYAI_REALTIME_URL"
DEFAULT_URL = "wss://api.studio.poly.ai/v1/realtime"
DEFAULT_MODEL = "dialog-rsn-1.1"
# For the probe and AC-09: a reply long enough to interrupt. Asked to count to thirty, the model declines or says "One."
LONG_REPLY_PROMPT = "Explain in detail, in at least eight sentences, how a current account differs from a savings account."


def key_from_env(environ=None) -> str | None:
    environ = os.environ if environ is None else environ
    return next((environ[name] for name in KEY_ALIASES if environ.get(name)), None)


class PolyAIRealtimeAdapter(OpenAIRealtimeAdapter):
    NATIVE_NAME = "polyai_realtime"

    def __init__(self, *, api_key: str | None = None, url: str | None = None, model: str = DEFAULT_MODEL,
                 ack_timeout: float = 5.0):
        super().__init__(api_key=api_key if api_key is not None else key_from_env(),
                         url=url or os.environ.get(URL_ENV) or DEFAULT_URL, model=model, ack_timeout=ack_timeout)
        self.usage_sink = None  # optional Usage -> None, called directly so close-time usage is not lost with the queue
        self._opened_at: float | None = None  # monotonic time the WebSocket opened
        self._ended_at: float | None = None  # set when the socket ends, whichever side ends it

    def capabilities(self) -> dict[str, Any]:
        return {
            **super().capabilities(),
            "provider": "polyai",
            "interrupt_truncate": SUPPORTED,
            "interrupt_truncate_note": "truncate acknowledged after a server barge-in and after a client cancel, and history was cut "
                                       "(probe of 13 December 2026); replies the server spoke only",
            "turn_timing": "model_decides; turn_detection timing fields are ignored",
            "capability_report_id": "cap_polyai_dialog_rsn_1_1_20261213",
        }

    async def _read_loop(self) -> None:
        self._opened_at = time.monotonic()  # first step after the handshake, before session.update
        try:
            await super()._read_loop()
        finally:
            self._ended_at = time.monotonic()

    def _disconnected(self) -> None:
        if self._opened_at is None:
            return
        ended = self._ended_at if self._ended_at is not None else time.monotonic()
        raw = {"connected_seconds": round(ended - self._opened_at, 3)}
        if self.usage_sink is not None:
            self.usage_sink(Usage(session_id=self.session_id, raw=raw))
        else:
            self._emit(Usage, raw=raw)

    def _connect_url(self, model: str) -> str:
        return self._url

    def _auth_headers(self) -> dict[str, str]:
        return {"X-API-KEY": self._api_key}

    def _provider_session_id(self, session: dict[str, Any]) -> str | None:
        return session.get("poly_session_id")  # observed live 9 Dec 2026: sessions carry no "id"

    def _session(self, config: dict[str, Any], td: dict[str, Any] | None, model: str) -> dict[str, Any]:
        if td is not None:  # timing fields are ignored and interrupt_response false is refused: send only what is read
            td = {"type": "server_vad", "create_response": td.get("create_response", True)}
        output: dict[str, Any] = {"format": {"type": "audio/pcm", "rate": SAMPLE_RATE}}
        if config.get("voice"):  # a Cartesia voice id
            output["voice"] = config["voice"]
        return {"type": "realtime", "output_modalities": ["audio"],
                "audio": {"input": {"format": {"type": "audio/pcm", "rate": SAMPLE_RATE}, "turn_detection": td},
                          "output": output}}


def conformance_factory():
    """AC-09 driver: the same dimensions and barge-in as OpenAI Realtime, with a long-reply request PolyAI answers."""
    return openai_conformance_factory(PolyAIRealtimeAdapter, long_reply=LONG_REPLY_PROMPT, unless="asked for more detail")
