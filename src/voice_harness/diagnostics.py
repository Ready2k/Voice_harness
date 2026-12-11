"""Restricted diagnostics: values the ledger redacts (MC-03), for troubleshooting failed runs.

The ledger stores verify_identity answers as ``[REDACTED]``; its ``argument_hash`` commits to the raw arguments with an
HMAC keyed by the run's never-exported isolation key (``engine.tool_request_hash``), so the export cannot be used to test
guesses, while each value read back here can still be checked against the ledger. Operator-only; never exported.
"""

from __future__ import annotations

from .engine import digest, tool_request_hash

ACCESS_CLASSIFICATION = "restricted_operator_diagnostic"


def restricted_diagnostics(database, run_id):
    """Redacted values for a run, each with whether it matches the ledger's argument hash."""
    state = database.get(run_id)
    requested = {
        e["content"]["call_id"]: e
        for e in database.events(run_id)
        if e["type"] == "tool.requested" and isinstance(e.get("content"), dict) and "call_id" in e["content"]
    }
    with database.connection() as db:
        rows = db.execute(
            "SELECT call_id, field, value_text, event_id, created_at FROM harness_restricted_diagnostics "
            "WHERE run_id=? ORDER BY created_at, call_id",
            (run_id,),
        ).fetchall()
    items = []
    for row in rows:
        event = requested.get(row["call_id"])
        content = (event or {}).get("content") or {}
        arguments = content.get("arguments")
        matches = None
        if isinstance(arguments, dict) and row["field"].startswith("arguments."):
            key = row["field"].removeprefix("arguments.")
            raw = {**arguments, key: row["value_text"]}
            # Runs recorded before the keyed hash (11 Dec 2026) committed with plain SHA-256.
            matches = content.get("argument_hash") in {
                tool_request_hash(state, content.get("tool"), raw), digest({"name": content.get("tool"), "arguments": raw})}
        items.append({
            "call_id": row["call_id"],
            "tool": content.get("tool"),
            "field": row["field"],
            "value": row["value_text"],
            "event_id": row["event_id"],
            "matches_ledger_hash": matches,
        })
    return {"run_id": run_id, "access_classification": ACCESS_CLASSIFICATION, "items": items}
