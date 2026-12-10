"""Restricted diagnostics: values the ledger redacts (MC-03), for troubleshooting failed runs.

The ledger stores verify_identity answers as ``[REDACTED]`` but its ``argument_hash`` commits to the raw
arguments, so each value read back here is checked against the ledger. Operator-only; never exported.
"""

from __future__ import annotations

from .engine import digest

ACCESS_CLASSIFICATION = "restricted_operator_diagnostic"


def restricted_diagnostics(database, run_id):
    """Redacted values for a run, each with whether it matches the ledger's argument hash."""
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
            matches = digest({"name": content.get("tool"), "arguments": raw}) == content.get("argument_hash")
        items.append({
            "call_id": row["call_id"],
            "tool": content.get("tool"),
            "field": row["field"],
            "value": row["value_text"],
            "event_id": row["event_id"],
            "matches_ledger_hash": matches,
        })
    return {"run_id": run_id, "access_classification": ACCESS_CLASSIFICATION, "items": items}
