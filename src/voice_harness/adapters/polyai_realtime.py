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
* Billing is connected time ($0.02 a minute, metered per second) plus text tokens. The harness records the
  token usage on ``response.done``; connected time is not yet priced.

No capability report exists yet, so runs are labelled ``diagnostic_unverified``. Audio and the key are never logged.
"""

from __future__ import annotations

import os
from typing import Any

from .openai_realtime import SAMPLE_RATE, OpenAIRealtimeAdapter

KEY_ENV = "POLYAI_API_KEY"
KEY_ALIASES = ("POLYAI_API_KEY", "POLY_API_KEY", "polyai")  # the docs use POLY_API_KEY; a bare lowercase name also works
URL_ENV = "POLYAI_REALTIME_URL"
DEFAULT_URL = "wss://api.studio.poly.ai/v1/realtime"
DEFAULT_MODEL = "dialog-rsn-1.1"


def key_from_env(environ=None) -> str | None:
    environ = os.environ if environ is None else environ
    return next((environ[name] for name in KEY_ALIASES if environ.get(name)), None)


class PolyAIRealtimeAdapter(OpenAIRealtimeAdapter):
    NATIVE_NAME = "polyai_realtime"

    def __init__(self, *, api_key: str | None = None, url: str | None = None, model: str = DEFAULT_MODEL,
                 ack_timeout: float = 5.0):
        super().__init__(api_key=api_key if api_key is not None else key_from_env(),
                         url=url or os.environ.get(URL_ENV) or DEFAULT_URL, model=model, ack_timeout=ack_timeout)

    def capabilities(self) -> dict[str, Any]:
        return {
            **super().capabilities(),
            "provider": "polyai",
            "interrupt_truncate": "unknown",
            "interrupt_truncate_note": "documented for replies the server spoke; not yet probed",
            "turn_timing": "model_decides; turn_detection timing fields are ignored",
            "capability_report_id": None,
        }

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
