"""Local read-only evidence for a planning lesson, never a new tool invocation."""
from __future__ import annotations

from hashlib import sha256
import json


def _json(value):
    # Dict equality alone treats True and 1 as the same tool argument.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


async def readback(conn, task, state):
    """Return a disposition only. No payload, resource identifier or hash is retained.

    Match the host-prepared value, approved operation, completed queue job,
    idempotency receipt and the owner's stored itinerary in one transaction.
    """
    owner = task["user_id"]
    if (state.get("mode") != "live" or state.get("user_id") != owner
            or state.get("task_id") != task["id"] or state.get("session_id") != task["session_id"]
            or state.get("domain") != "planning" or state.get("action") != "save_itinerary"
            or state.get("status") != "completed"):
        return "missing"
    spec = json.loads(task["plan_json"])
    bound = spec.get("prepared_decision", {}).get("bound_slots", {}).get("details")
    arguments = state.get("tool_args", {})
    operation = state.get("operation_result", {})
    key = state.get("operation_key")
    if (not key or not isinstance(bound, dict) or not bound or not operation.get("item_id")
            or not spec.get("bind_slots", {}).get("details")
            or state.get("slot_sources", {}).get("details") != "predecessor_receipt"):
        return "missing"
    authorized = sha256(json.dumps([task["id"], "planning", "save_itinerary", arguments],
                                   sort_keys=True).encode()).hexdigest()
    if (key != authorized or arguments.get("user_id") != owner
            or operation.get("status") != "saved" or operation.get("simulated")
            or operation.get("ok") is False or operation.get("error")):
        return "mismatch"
    cursor = await conn.execute(
        """SELECT j.args_json,j.result_json AS returned,r.result_json AS receipt,r.payload_hash,
                  i.title,i.details_json
           FROM tool_jobs j
           LEFT JOIN tool_receipts r ON r.tool_name=j.tool_name AND r.idempotency_key=j.idempotency_key
                                      AND r.user_id=?
           LEFT JOIN itinerary_items i ON i.id=? AND i.user_id=?
           WHERE j.task_id=? AND j.tool_name='save_itinerary' AND j.idempotency_key=?
             AND j.status='completed'""", (owner, operation["item_id"], owner, task["id"], key))
    row = await cursor.fetchone()
    if not row or not row["receipt"] or not row["returned"]:
        return "missing"
    receipt = json.loads(row["receipt"])
    queued = json.loads(row["returned"])
    title = arguments.get("title")
    if not title or not isinstance(title, str):
        return "missing"
    payload = _json(dict(title=title, details=bound, remind_at=""))
    if (row["payload_hash"] != sha256(payload.encode()).hexdigest()
            or _json(json.loads(row["args_json"])) != _json({**arguments, "idempotency_key": key})):
        return "mismatch"
    expected = _json(bound)
    if any(_json(data.get("details")) != expected for data in (arguments, state.get("slots", {}), receipt)):
        return "mismatch"
    for result in (operation, queued, receipt):
        if (result.get("status") != "saved" or result.get("item_id") != operation["item_id"]
                or result.get("simulated") or result.get("error") or result.get("ok") is False
                or result.get("title", title) != title or _json(result.get("details", bound)) != expected):
            return "mismatch"
    if row["details_json"] is None:
        return "missing"
    if row["title"] != title or _json(json.loads(row["details_json"])) != expected:
        return "mismatch"
    return "matched"
