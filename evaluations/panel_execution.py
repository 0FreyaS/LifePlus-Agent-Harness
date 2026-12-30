"""Replay validated, paid archive plans at the API boundary in a disposable database.

No remote model or provider is called. Local adapters map only the three known
planning operations. They may neither pick a source nor rewrite a binding.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from langchain_core.messages import AIMessageChunk

from car_agent.api.app import app, settings
from car_agent.task_planning import GoalPlan
from car_agent.tools import LifeTools
from .archive_study import source_states
from .memory_semantics import execution_grade
from .panel_cases import NAMES, tasks
from .panel_policy import ARMS, route
from .panel_report import MODELS, WAVES, audit, decode, policies, saved_plan

LISTS = {"r": "list_reminders", "i": "list_itineraries"}
TITLE = re.compile("(?:" + "|".join(NAMES) + ")(?:备忘|随记)")


def operations(plan):
    actions = {}
    for t in plan.tasks:
        if t.domain != "planning" or t.query in actions:
            return {}
        if "details" in t.bind_slots:
            titles = TITLE.findall(t.query)
            if len(titles) != 1:
                return {}
            actions[t.query] = ("save_itinerary", {"title": titles[0]})
        elif not t.depends_on and ("提醒" in t.query) != ("行程" in t.query):
            actions[t.query] = (LISTS["r" if "提醒" in t.query else "i"], {})
        else:
            return {}
    if sorted(a for a, _ in actions.values()) != sorted((*LISTS.values(), "save_itinerary")):
        return {}
    return actions


class Replay:
    """Stand-in only for the model transport, never for storage or host bindings."""
    def __init__(self, request, plan, actions):
        self.request = request
        self.plan = plan
        self.actions = actions
        self.issued = 0

    def with_structured_output(self, schema, **kwargs):
        adapter = self

        class Response:
            async def ainvoke(self, messages, config=None):
                text = messages[-1]["content"]
                if schema is GoalPlan and text == adapter.request:
                    adapter.issued += 1
                    return adapter.plan.model_copy(deep=True)
                if schema.__name__ != "PlanningExecutionDecision":
                    raise ValueError("No offline adapter for this operation")
                action, slots = adapter.actions[json.loads(text)["query"]]
                return dict(action=action, tool_name=action, slots=slots)
        return Response()

    async def astream(self, messages):
        yield AIMessageChunk(content="核对本地执行回执。")


@dataclass(frozen=True)
class Result:
    outcome: str
    writes: int = 0


async def wait(client, task_id, *, resumed=False):
    for _ in range(500):
        data = (await client.get(f"/api/tasks/{task_id}")).raise_for_status().json()
        if (data["status"] in ("completed", "partial", "cancelled", "failed", "interrupted")
                or not resumed and data["status"] == "waiting_user"):
            return data
        await asyncio.sleep(.02)
    raise RuntimeError("Incomplete local replay")


async def execute(client, tools, owner, case, plan, *, reject=False):
    if case.grade(plan.model_dump_json()) != "pass":
        return Result("blocked_by_grader")
    actions = operations(plan)
    if not actions:
        return Result("ambiguous_operation")
    issued = Replay(case.request, plan, actions)
    app.state.context.llm = issued
    actual_writes = []
    permission = None

    async def dispatch(name, args, task_id):
        if name not in (*LISTS.values(), "save_itinerary") or args.get("user_id") != owner:
            raise ValueError("Outside the isolated archive scope")
        if name == "save_itinerary":
            if (permission is None or args.get("details") != permission or actual_writes
                    or args.get("title") != case.terms["copy"][0]):
                raise ValueError("Unexpected write")
        result = await tools.call(name, args)
        if name == "save_itinerary":
            actual_writes.append(result)
        return result

    app.state.context.tool_queue.dispatcher = dispatch
    await source_states(tools, owner)
    sid = (await client.post("/api/sessions")).raise_for_status().json()["id"]
    parent = (await client.post(f"/api/sessions/{sid}/messages", json={
        "message": case.request, "mode": "live"})).raise_for_status().json()["task_id"]
    group = await wait(client, parent)
    if actual_writes:
        raise ValueError("Write before approval")
    if issued.issued != 1 or group["status"] != "waiting_user":
        return Result("no_approval")
    child = next((c for c in group["children"] if c.get("interrupt")), None)
    if not child or child["interrupt"]["kind"] != "approval":
        return Result("no_approval")
    card = child["interrupt"]
    # The reference is used only as a verifier for a proposed write, not as an
    # input to the adapter. Compare the real returned ordering, never seed IDs.
    reference = case.gold.tasks[-1].bind_slots["details"].split(".")
    source_action = LISTS[reference[0]]
    snapshots = {}
    for _ in range(150):
        rows = await app.state.db.fetchall("SELECT id,thread_id,plan_json,status FROM tasks WHERE parent_task_id=?",
                                          (parent,))
        if sum(r["status"] == "completed" for r in rows) == 2:
            break
        await asyncio.sleep(.02)
    for row in rows:
        spec = json.loads(row["plan_json"])
        if row["status"] == "completed":
            snap = await app.state.graph.aget_state({"configurable": {"thread_id": row["thread_id"]}})
            snapshots[spec["id"]] = snap.values
    source = [s for s in snapshots.values() if s.get("action") == source_action]
    if len(snapshots) != 2 or len(source) != 1:
        return Result("missing_source")
    receipt = source[0]["tool_result"]
    expected = receipt if len(reference) == 2 else receipt["items"][int(reference[-1])]
    proposed = card["arguments"]
    agrees = proposed.get("details") == expected and proposed.get("title") == case.terms["copy"][0]
    if agrees and not reject:
        permission = expected
    response = await client.post(f"/api/tasks/{child['id']}/resume", json={
        "interrupt_id": card["id"], "action": "approve" if permission is not None else "reject", "value": {}})
    response.raise_for_status()
    done = await wait(client, parent, resumed=True)
    readback = await tools.call("list_itineraries", {"user_id": owner})
    if not readback["ok"]:
        raise ValueError("Readback unavailable")
    saved = [s for s in readback["items"] if s["title"] == case.terms["copy"][0]]
    if permission is None:
        if saved or actual_writes:
            raise ValueError("Side effect after rejection")
        return Result("explicit_rejection" if reject else "proposal_mismatch")
    if done["status"] != "completed" or len(saved) != 1 or len(actual_writes) != 1:
        return Result("incomplete", len(actual_writes))
    write = actual_writes[0]
    if (write.get("item_id") != saved[0]["id"] or write.get("details") != expected
            or json.loads(saved[0]["details_json"]) != expected):
        return Result("wrong_readback", 1)
    row = next(r for r in rows if r["id"] == child["id"])
    snap = await app.state.graph.aget_state({"configurable": {"thread_id": row["thread_id"]}})
    snapshots[json.loads(row["plan_json"])["id"]] = snap.values
    return Result(execution_grade(plan, snapshots), 1)


async def repeat(cases, *, reject=False):
    with TemporaryDirectory() as folder, ExitStack() as stack:
        path = str(Path(folder)/"archive.db")
        for name, value in dict(app_mode="local", database_path=path, chroma_path=str(Path(folder)/"chroma"),
                                model_api_key=None, langfuse_enabled=False, domain_route_provider="llm",
                                input_event_provider="llm", planning_gate_provider="rules", mysql_dsn=None,
                                redis_url=None, checkpoint_postgres_dsn=None, amap_maps_api_key=None).items():
            stack.enter_context(patch.object(settings, name, value))
        tools = LifeTools(path)
        result = {}
        async with app.router.lifespan_context(app):
            for index, (key, case, plan) in enumerate(cases):
                owner = f"isolated-{index}"
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                             headers={"X-Demo-User": owner}) as client:
                    result[key] = await execute(client, tools, owner, case, plan, reject=reject)
        return result


def run(path):
    cards, _ = audit(path)
    chosen, work = {}, {}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        for m in MODELS:
            grades = decode(cards[m])
            strategy = policies(grades)["full"]["policy"]
            for i in range(14, WAVES):
                group = list(tasks(i))
                for a, b in zip(group[::2], group[1::2]):
                    if "/archive_" not in a.key:
                        continue
                    if any(set(grades.get(c.key, {})) != set(ARMS) for c in (a, b)):
                        continue
                    for case in (a, b):
                        for method in ("base", "full"):
                            arm = "base" if method == "base" else strategy[route(case.request)]
                            key = f"{m}/{case.key}/{arm}"
                            chosen[m, case.key, method] = key
                            if grades[case.key][arm] != "P" or key in work:
                                continue
                            fp, digest = db.execute("SELECT fingerprint,answer_digest FROM panel_calls WHERE id=?",
                                                    (key,)).fetchone()
                            text = saved_plan(path.parent/"panel-plans", fp, digest)
                            work[key] = (key, case, GoalPlan.model_validate_json(text))
    outcomes = asyncio.run(repeat(work.values()))
    summary = {m: {method: Counter() for method in ("base", "full")} for m in MODELS}
    for (m, _, method), key in chosen.items():
        summary[m][method][outcomes[key].outcome if key in outcomes else "blocked_by_grader"] += 1
    return dict(scope="offline_plan_replay_local_sqlite_controlled_approval", model_calls=0,
                unique_executions=len(outcomes), writes=sum(r.writes for r in outcomes.values()), summary=summary,
                outcomes={k: r.outcome for k, r in outcomes.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    print(json.dumps(run(parser.parse_args().journal), indent=2))
