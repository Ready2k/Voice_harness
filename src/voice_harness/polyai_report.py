"""Build a CapabilityReport from scripts/probe/polyai_probe.py observations (Phase 0).

``verified`` needs both PolyAI's own documentation and probe evidence; a row with no evidence stays ``unknown``. Nothing is
inherited from the OpenAI Realtime report, although the wire format is the same.
"""

import json
from datetime import UTC, datetime

from .capability_report import (
    DEFAULT_EXPIRY,
    REQUIRED_ROWS,
    CapabilityReport,
    CapabilityRow,
    Evidence,
)

REFERENCE = "https://docs.poly.ai/api-reference/dialog-rsn-1/reference"
LIMITS = "https://docs.poly.ai/api-reference/dialog-rsn-1/limits"
RETRIEVED = "2026-12-13"

# row -> (status when probe evidence exists, doc url, note)
_RULES = {
    "input_codecs_rates": ("verified", LIMITS, "audio/pcm 24 kHz probed; 16 kHz, other rates and G.711 are documented but untested"),
    "output_codecs_rates": ("verified", REFERENCE, "audio/pcm 24 kHz mono only; the rate of the received bytes was not measured independently"),
    "audio_in": ("verified", REFERENCE, "synthetic speech only"),
    "audio_out": ("verified", REFERENCE, "deployment default voice; other Cartesia voices untested"),
    "tool_arguments_and_results": ("verified", REFERENCE, "function tools only, one call per turn; a mismatched call_id is documented as accepted silently, so the harness must correlate"),
    "transcript_finality": ("verified", REFERENCE, "a caller transcript can arrive after the reply has started"),
    "turn_signalling": ("verified", REFERENCE, "turn timing is the model's; turn_detection timing fields are ignored"),
    "usage_granularity": ("verified", REFERENCE, "tokens per response; connected time, which is also billed, is reported in no event"),
    "cancel_truncate": ("verified", REFERENCE, "one synthetic barge-in phrase; barge-in does not exist in push-to-talk"),
    "reconnect_resume": ("unsupported", REFERENCE, "documented: no session resumption; reconnect and resend context"),
    "audio_alignment": ("unknown", None, "no word or audio alignment event is documented or was observed"),
    "direct_mcp": ("unsupported", REFERENCE, "MCP tools are refused; tools are bridged by the harness gateway"),
}


def build_report(obs: dict, report_id: str, attestation: str | None = None) -> CapabilityReport:
    now = datetime.now(UTC)
    ev, notes, outcomes = obs["evidence"], obs.get("notes", {}), obs.get("outcomes", {})
    rows = []
    for name in REQUIRED_ROWS:
        status, doc, rule_note = _RULES[name]
        ids = tuple(dict.fromkeys(ev.get(name, ())))[:20]
        if not ids:
            status = "unknown"  # fail closed: a row without probe evidence is never claimed
        elif name == "cancel_truncate" and not (
                outcomes.get("barge_in") == "cancelled" and outcomes.get("truncate_after_barge_in") == "acknowledged"):
            status = "observed"  # only part of what the documentation describes was seen
        rows.append(
            CapabilityRow(
                name=name,
                status=status,
                evidence=Evidence(doc_url=doc, doc_retrieved_at=RETRIEVED if doc else None, probe_event_ids=ids),
                limitations=(rule_note, *notes.get(name, [])[:6]),
                tool_mode="gateway_bridge" if name == "tool_arguments_and_results" else "none" if name == "direct_mcp" and ids else None,
            )
        )
    meta = obs["meta"]
    returned = (meta.get("sessionUpdated") or {}).get("model") or (meta.get("sessionCreated") or {}).get("model")
    return CapabilityReport(
        report_id=report_id,
        provider_family="polyai_dialog_rsn",
        api_surface="realtime websocket wss://api.studio.poly.ai/v1/realtime",
        region=None,
        requested_model_id=obs["flags"]["model"],
        returned_model_id=returned,
        version_unresolved=returned is None,
        checked_at=now.isoformat(),
        expires_at=(now + DEFAULT_EXPIRY).isoformat(),
        adapter_version="polyai_probe.py/0",
        sdk_version=obs["flags"]["sdk"],
        effective_session_config={
            "raw_event_log": obs.get("log_file"),
            "audio": "audio/pcm 24000 in and out, deployment default voice",
            "turn_detection": "null (push-to-talk), then server_vad with create_response false and true",
            "outcomes": outcomes,
        },
        operator_terms_attestation=attestation,
        rows=tuple(rows),
        limitations=(
            "The requested model is ignored by the service; the returned model is the one the session reported",
            "The wire format matches OpenAI Realtime but no row is inferred from that: each rests on PolyAI events",
            "Caller audio was synthetic; one phrase per stage",
            *((f"The probe stopped early: {meta['stopped']}",) if meta.get("stopped") else ()),
            *(() if attestation else ("Terms, retention, quotas and pricing need operator attestation; none is recorded here",)),
        ),
    )


def load(path: str, report_id: str, attestation: str | None = None) -> CapabilityReport:
    with open(path) as f:
        return build_report(json.load(f), report_id, attestation)
