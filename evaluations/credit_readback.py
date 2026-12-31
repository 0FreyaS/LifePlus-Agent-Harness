"""Regrade a local confirmation and verify both choices in disposable storage.

Candidate lists and the approval decision are fixtures. Persistence, list
readback and idempotency are the actual LifeTools implementations.
"""
import argparse
import asyncio
from collections import Counter
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from car_agent.bindings import resolve_binding
from car_agent.task_planning import GoalPlan
from car_agent.tools import LifeTools
from .credit_confirm import CAP, CUMULATIVE, PREVIOUS, check_previous, schedule, spec
from .memory_replay import CODES
from .memory_report import usage
from .openai_meter import NANO
from .panel_report import saved_plan
from .panel_scope import reconsider
from .slice_report import paired


def bound_value(case, plan, choice):
    # Match the real plan by ID references, not array position or reference IDs.
    writer, = [t for t in plan.tasks if t.domain == "planning"]
    path = writer.bind_slots["details"]
    source, = [t for t in plan.tasks if t.id == path.split(".")[0]]
    target, = [t for t in case.gold.tasks if t.domain == source.domain]
    state = deepcopy(case.states[target.id])
    state["slots"]["selection"] = choice
    value = resolve_binding(state, "details", path)
    # The independent target follows the requested scope even when selection changes.
    reference = case.gold.tasks[-1].bind_slots["details"]
    expected = case.states[reference.split(".")[0]]["tool_result"]
    if reference.endswith(".selected"):
        expected = expected["items"][choice-1]
    return value, expected


async def replay(tools, case, plan, owner, *, approve=True):
    if case.grade(plan.model_dump_json()) != "pass":
        return "blocked"
    prepared = [bound_value(case, plan, choice) for choice in (1, 2)]
    if any(value != expected for value, expected in prepared):
        return "wrong_target"
    if not approve:
        return "declined"
    keys = []
    for i, (value, _) in enumerate(prepared, 1):
        args = dict(user_id=owner, title=f"核验第{i}项", details=value, idempotency_key=f"selection-{i}")
        receipt = await tools.call("save_itinerary", args)
        if not receipt["ok"] or receipt.get("simulated") or receipt.get("details") != value:
            return "write_failed"
        repeated = await tools.call("save_itinerary", args)
        if repeated.get("item_id") != receipt["item_id"]:
            return "duplicate_write"
        keys.append(receipt["item_id"])
    stored = await tools.call("list_itineraries", {"user_id": owner})
    actual = {r["id"]: json.loads(r["details_json"]) for r in stored["items"]}
    if len(actual) != 2 or any(actual.get(key) != item[1] for key, item in zip(keys, prepared, strict=True)):
        return "wrong_readback"
    return "verified"


async def report(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        check_previous(db)
        if db.execute("SELECT spec FROM credit_protocol").fetchall() != [(spec(),)]:
            raise ValueError("Protocol changed")
        records = list(db.execute("SELECT id,fingerprint,low,high,mark,usage,answer_digest "
                                  "FROM credit_calls ORDER BY rowid"))
    if len(records) != 32 or any(r[4] is None for r in records):
        raise ValueError("Incomplete confirmation")
    high = sum(r[3] for r in records)
    bounds = [(PREVIOUS[0][-2+i]+PREVIOUS[1][-2+i]+sum(r[2+i] for r in records))/NANO for i in range(2)]
    if high > CAP or bounds[1] > CUMULATIVE/NANO:
        raise ValueError("Outside limits")
    arms = ("joint", "base")
    results = {a: dict(marks="", sensitivity="", execution=Counter()) for a in arms}
    costs = []
    with TemporaryDirectory() as directory:
        tools = LifeTools(str(Path(directory)/"receipts.db"))
        for index, (row, trial) in enumerate(zip(records, schedule(), strict=True)):
            key, fp, low, ceiling, mark, raw_usage, digest = row
            metrics = json.loads(raw_usage)
            if (key, fp, low, ceiling) != (trial.key, trial.digest, metrics["low"], metrics["high"]):
                raise ValueError("Unexpected request or cost")
            costs.append({"usage": metrics})
            text = saved_plan(path.parent/"credit-plans", fp, digest)
            if CODES[trial.case.grade(text or "")] != mark:
                raise ValueError("Changed verdict")
            outcome = "blocked"
            sensitivity = mark
            if text:
                plan = GoalPlan.model_validate_json(text)
                if mark == "S" and reconsider(trial.case, plan):
                    sensitivity = "P"
                outcome = await replay(tools, trial.case, plan, f"trial-{index}")
            target = results[trial.arm]
            target["marks"] += mark
            target["sensitivity"] += sensitivity
            target["execution"][outcome] += 1
    return dict(scope="synthetic_lists_test_approval_real_temporary_sqlite", records=results,
                primary=paired(*(results[a]["marks"] for a in arms)),
                sensitivity=paired(*(results[a]["sensitivity"] for a in arms)),
                usage=usage(costs), cumulative_usd=bounds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    print(json.dumps(asyncio.run(report(parser.parse_args().journal)), indent=2))
