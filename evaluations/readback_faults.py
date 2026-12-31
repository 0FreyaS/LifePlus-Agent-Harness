"""Paired receipt checks on actual local writes, with reversible controlled faults."""
import asyncio
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from car_agent.execution_verification import verify_execution
from car_agent.learning.readback import readback
from car_agent.persistence import Database
from car_agent.tool_queue import ToolQueue
from car_agent.tools import LifeTools

CLEAN = ("normal", "id_only")
FAULTS = ("returned_details", "returned_id", "changed_arguments", "unbound", "stored_content",
          "missing_row", "missing_receipt", "other_owner", "boolean_as_number", "simulated")


async def write(queue, kind):
    item = {"name": "松桥", "open": True}
    data = item if kind == "item" else {"items": [item, {"name": "渡口", "open": False}]}
    task_id = "fixture-" + kind
    spec = dict(bind_slots={"details": "input.selected" if kind == "item" else "input.result"},
                prepared_decision=dict(bound_slots=dict(details=data)))
    task = dict(id=task_id, user_id="fixture", session_id="session", plan_json=json.dumps(spec))
    args = dict(title="备份", user_id=task["user_id"], details=data)
    key = sha256(json.dumps([task_id, "planning", "save_itinerary", args], sort_keys=True).encode()).hexdigest()
    result = await queue.execute(task_id=task_id, tool_name="save_itinerary",
                                 arguments={**args, "idempotency_key": key}, idempotency_key=key)
    if not result.get("ok") or result.get("simulated") or result["details"] != data:
        raise ValueError("Did not create local fixture")
    state = dict(mode="live", task_id=task_id, user_id=task["user_id"], session_id=task["session_id"],
                 status="completed", domain="planning", action="save_itinerary", tool_name="save_itinerary",
                 tool_args=deepcopy(args), slots={"details": data}, slot_sources={"details": "predecessor_receipt"},
                 operation_key=key, operation_result=result)
    return task, state


async def inject(conn, state, fault):
    reply = state["operation_result"]
    item = (reply["item_id"],)
    if fault == "id_only":
        state["operation_result"] = dict(ok=True, status="saved", item_id=item[0])
    elif fault == "returned_details":
        reply["details"] = {"incorrect": True}
    elif fault == "returned_id":
        reply["item_id"] = "a-different-record"
    elif fault == "changed_arguments":
        state["tool_args"]["title"] = "未被批准的标题"
    elif fault == "unbound":
        state["slot_sources"]["details"] = "domain_understanding"
    elif fault == "stored_content":
        await conn.execute("UPDATE itinerary_items SET details_json='{}' WHERE id=?", item)
    elif fault == "missing_row":
        await conn.execute("DELETE FROM itinerary_items WHERE id=?", item)
    elif fault == "missing_receipt":
        await conn.execute("DELETE FROM tool_receipts WHERE idempotency_key=?", (state["operation_key"],))
    elif fault == "other_owner":
        await conn.execute("UPDATE itinerary_items SET user_id='second' WHERE id=?", item)
    elif fault == "boolean_as_number":
        modified = deepcopy(reply["details"])
        (modified["items"][0] if "items" in modified else modified)["open"] = 1
        await conn.execute("UPDATE itinerary_items SET details_json=? WHERE id=?",
                           (json.dumps(modified), *item))
    elif fault == "simulated":
        reply["simulated"] = True
    elif fault != "normal":
        raise ValueError("Unknown fault")


async def evaluate():
    async def publish(*_):
        return {}

    with TemporaryDirectory() as folder:
        path = str(Path(folder)/"observations.sqlite3")
        tools = LifeTools(path)
        db = Database(path)
        await db.open()
        queue = ToolQueue(db, lambda name, args, _: tools.call(name, args), publish, workers=1)
        rows = []
        try:
            await queue.start()
            for kind in ("list", "item"):
                task, state = await write(queue, kind)
                async with db.transaction(write=True) as conn:
                    for fault in CLEAN + FAULTS:
                        modified = deepcopy(state)
                        await conn.execute("SAVEPOINT challenge")
                        try:
                            await inject(conn, modified, fault)
                            proof = verify_execution(modified)
                            legacy = proof["contract_valid"] and proof["positive_result"]
                            returned = modified["operation_result"]
                            args = modified["tool_args"]
                            echo = (legacy and returned.get("details") == args["details"]
                                    and returned.get("title") == args["title"])
                            result = await readback(conn, task, modified)
                            rows.append(dict(kind=kind, condition=fault, legacy=legacy, echo=echo,
                                             proof=result, accepted=legacy and result == "matched"))
                        finally:
                            await conn.execute("ROLLBACK TO challenge")
                            await conn.execute("RELEASE challenge")
                        if await readback(conn, task, state) != "matched":
                            raise ValueError("Injected failure survived rollback")
            if (await db.fetchone("SELECT count(*) AS n FROM itinerary_items"))["n"] != 2:
                raise ValueError("Unexpected side effects")
        finally:
            await queue.close()
            await db.close()

    def totals(group):
        subset = [row for row in rows if row["condition"] in group]
        return dict(n=len(subset), accepted={k: sum(r[k] for r in subset) for k in ("legacy", "echo", "accepted")},
                    proof=Counter(r["proof"] for r in subset))
    return dict(scope="two_real_temporary_writes_with_rollback_injections", model_calls=0, writes=2,
                clean=totals(CLEAN), faults=totals(FAULTS), rows=rows)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(evaluate()), indent=2))
