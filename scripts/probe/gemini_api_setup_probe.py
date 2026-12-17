"""Setup-only live check for Gemini Live on the Gemini API (``gemini-4-live``): one session, no audio, no turn.

Drives the harness adapter itself (``GeminiLiveAdapter(route="gemini_api")``) with the harness's real setup (voice,
transcription, system instruction, tools), waits for ``setupComplete`` and closes. Nothing is generated, so no
response tokens are billed. The key comes from ``GEMINI_API_KEY`` (else ``GOOGLE_API_KEY``), or from those names in
``--env-file``; it is never printed, logged or written.

    PYTHONPATH=src .venv/bin/python scripts/probe/gemini_api_setup_probe.py [--env-file .env] [--model gemini-4-live]

Prints one JSON line: ok, endpoint host, model path, provider session id present, or the error code.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

from voice_harness.adapters import ProviderError
from voice_harness.adapters.google_gemini_live import (
    API_KEY_ENVS,
    GEMINI_API_MODEL,
    ROUTE_GEMINI_API,
    GeminiLiveAdapter,
)


def env_file_keys(path: str) -> dict[str, str]:
    """Only the Gemini key names from a dotenv file; other lines are not read into the process."""
    out = {}
    with open(path) as fh:
        for line in fh:
            line = line.strip().removeprefix("export ")
            name, sep, value = line.partition("=")
            if sep and name.strip() in API_KEY_ENVS:
                out[name.strip()] = value.strip().strip("'\"")
    return out


async def probe(model: str) -> dict:
    from voice_harness.live_providers import TOOLS

    adapter = GeminiLiveAdapter(route=ROUTE_GEMINI_API, model=model)
    result = {"route": ROUTE_GEMINI_API, "endpoint_host": adapter.connection_info()["endpoint_host"],
              "model": f"models/{model}"}
    try:
        receipt = await adapter.open_session({"session_id": "probe", "model_id": model, "turn_detection": "manual",
                                              "instructions": "Setup probe. Do not speak.", "tools": TOOLS})
        result.update(ok=True, setup_complete=True, provider_session_id_present=bool(receipt.get("provider_session_id")))
    except ValueError as e:  # adapter codes only: never the key
        result.update(ok=False, error=str(e))
    except asyncio.CancelledError:  # the socket closed before setupComplete
        result.update(ok=False, error="CLOSED_BEFORE_SETUP_COMPLETE")
    finally:
        await adapter.close("probe done")
    if not result["ok"]:  # the close reason Google sent (provider text, carries no credentials)
        async for ev in adapter.receive():
            if isinstance(ev, ProviderError):
                result["provider_error"] = {"code": ev.code, "message": ev.message}
                break
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", help="dotenv file to read GEMINI_API_KEY / GOOGLE_API_KEY from")
    parser.add_argument("--model", default=GEMINI_API_MODEL)
    args = parser.parse_args()
    if args.env_file:
        for name, value in env_file_keys(args.env_file).items():
            os.environ.setdefault(name, value)
    if not any(os.environ.get(n) for n in API_KEY_ENVS):
        print(json.dumps({"ok": False, "error": "NO_GEMINI_API_KEY"}))
        return 2
    result = asyncio.run(probe(args.model))
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
