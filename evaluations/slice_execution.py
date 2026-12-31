"""Execute the recorded ordinal plans against isolated, user-scoped reminder rows."""
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from car_agent.api.app import app, settings
from car_agent.tools import LifeTools
from .panel_execution import Replay, wait


async def cancel(client, owner, tools, case, plan, *, reject=False):
    raw = plan.model_dump_json()
    if case.grade(raw) != "pass":
        return "blocked_by_grader"
    first, last = plan.tasks
    if first.query == last.query or "提醒" not in first.query:
        return "unclear_operation"
    actions = {first.query: ("list_reminders", {}), last.query: ("cancel_reminder", {})}
    transport = Replay(case.request, plan, actions)
    app.state.context.llm = transport
    ids = set()
    for n in range(9):
        result = await tools.call("create_reminder", dict(
            user_id=owner, title=f"提醒样例{n}", idempotency_key=f"seed-{n}",
            remind_at=(datetime.now(timezone.utc)+timedelta(days=n+1)).isoformat()))
        if not result.get("ok") or result.get("simulated"):
            raise RuntimeError("Cannot prepare test data")
        ids.add(result["reminder_id"])
    if len(ids) != 9:
        raise RuntimeError("Unexpected reminders")
    approved = None
    receipts = []

    async def dispatch(name, args, task_id):
        if name not in ("list_reminders", "cancel_reminder") or args.get("user_id") != owner:
            raise RuntimeError("Outside local scope")
        if name == "cancel_reminder" and (not approved or args.get("reminder_id") != approved or receipts):
            raise RuntimeError("Unexpected cancellation")
        result = await tools.call(name, args)
        if name == "cancel_reminder":
            receipts.append(result)
        return result

    app.state.context.tool_queue.dispatcher = dispatch
    session = (await client.post("/api/sessions")).raise_for_status().json()["id"]
    parent = (await client.post(f"/api/sessions/{session}/messages",
                                json=dict(mode="live", message=case.request))).raise_for_status().json()["task_id"]
    current = await wait(client, parent)
    child = next((v for v in current.get("children", []) if v.get("interrupt")), None)
    if not child or child["interrupt"]["kind"] != "approval" or transport.issued != 1:
        return "no_approval"
    rows = await app.state.db.fetchall("SELECT thread_id,plan_json FROM tasks WHERE parent_task_id=?", (parent,))
    threads = {json.loads(row["plan_json"])["id"]: row["thread_id"] for row in rows}

    async def read(task):
        return (await app.state.graph.aget_state({"configurable": {"thread_id": threads[task.id]}})).values
    before = await read(first)
    items = before["tool_result"]["items"]
    if ({r["id"] for r in items} != ids or any(r["status"] != "scheduled" for r in items) or receipts):
        raise RuntimeError("Changed state before approval")
    # Independently index the actual returned list using the annotated ordinal,
    # not the model's suggested ID or its binding.
    index = int(case.gold.tasks[-1].bind_slots["reminder_id"].split(".")[-2])
    expected = items[index]["id"]
    card = child["interrupt"]
    if card["arguments"].get("reminder_id") == expected and not reject:
        approved = expected
    (await client.post(f"/api/tasks/{child['id']}/resume", json=dict(
        interrupt_id=card["id"], action="approve" if approved else "reject", value={}))).raise_for_status()
    done = await wait(client, parent, resumed=True)
    after = (await tools.call("list_reminders", {"user_id": owner}))["items"]
    expected_status = {k: "cancelled" if k == approved else "scheduled" for k in ids}
    if {r["id"]: r["status"] for r in after} != expected_status or len(receipts) != int(bool(approved)):
        raise RuntimeError("A cancellation did not match its approval")
    if not approved:
        return "rejected" if reject else "wrong_proposal"
    if (done["status"] != "completed" or receipts[0].get("reminder_id") != approved
            or not receipts[0].get("ok") or receipts[0].get("simulated")):
        return "receipt_failed"
    # Reference IDs and model IDs can differ. Bind fixture evidence under
    # the former, and check the host snapshots under the latter.
    original, cancelled = case.gold.tasks
    grounded = replace(case, states={original.id: before}, values={(cancelled.id, "reminder_id"): expected})
    assessed = grounded.assess(raw, snapshots={first.id: before, last.id: await read(last)})
    return "verified" if assessed.end_to_end == "pass" else "evidence_failed"


async def run_local(jobs, *, reject=False):
    with TemporaryDirectory() as root, ExitStack() as stack:
        file = str(Path(root)/"local.db")
        for name, value in dict(app_mode="local", database_path=file, chroma_path=str(Path(root)/"chroma"),
                                model_api_key=None, langfuse_enabled=False, domain_route_provider="llm",
                                input_event_provider="llm", planning_gate_provider="rules", mysql_dsn=None,
                                redis_url=None, checkpoint_postgres_dsn=None, amap_maps_api_key=None).items():
            stack.enter_context(patch.object(settings, name, value))
        tools = LifeTools(file)
        results = {}
        async with app.router.lifespan_context(app):
            for i, (key, case, plan) in enumerate(jobs):
                owner = f"isolated-order-{i}"
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                             headers={"X-Demo-User": owner}) as client:
                    results[key] = await cancel(client, owner, tools, case, plan, reject=reject)
        return results
