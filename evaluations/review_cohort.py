"""Private, single-machine collection of fresh local execution outcomes.

Only the three planning-only development families are eligible. All jobs
run serially under separate temporary owners. Never publish a query or ID.
"""
import argparse
import asyncio
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import re
import sqlite3

from car_agent.learning.review import Features
from car_agent.task_planning import GoalPlan
from .panel_cases import tasks
from .panel_execution import operations, repeat
from .panel_report import audit, saved_plan
from .slice_execution import run_local

TOPICS = ("archive_extent", "archive_source", "ordinal")


def features(model, arm, plan):
    write, = [t for t in plan.tasks if t.bind_slots]
    reads = [t.query for t in plan.tasks if not t.bind_slots]
    field, = write.bind_slots
    action = "cancel" if field == "reminder_id" else "save"
    scope = "item" if ".items." in write.bind_slots[field] else "list"
    size = sum(len(t.query) for t in plan.tasks)
    length = 0 if size <= 40 else 1 if size <= 70 else 2
    return Features(model, arm, action, scope, length,
                    any("提醒" in q and "行程" in q for q in reads),
                    any(re.search("不|别|勿|无须|无需|排除", t.query) for t in plan.tasks),
                    len(reads) > 1)


def preflight(plan):
    if "reminder_id" in plan.tasks[-1].bind_slots:
        first, last = plan.tasks
        return first.query == last.query or "提醒" not in first.query
    return not operations(plan)


def load(path):
    # Validate the archived protocol and prompt fingerprints without disclosing text.
    audit(path)
    catalog = {t.key: t for i in range(2, 14) for t in tasks(i) if t.key.split("/")[2] in TOPICS}
    jobs = {i: [] for i in range(2, 14)}
    eligible = 0
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        for key, fp, mark, digest in db.execute(
                "SELECT id,fingerprint,mark,answer_digest FROM panel_calls ORDER BY rowid"):
            model, middle = key.split("/", 1)
            request, arm = middle.rsplit("/", 1)
            if request not in catalog:
                continue
            eligible += 1
            if mark != "P":
                continue
            case = catalog[request]
            body = saved_plan(path.parent/"panel-plans", fp, digest)
            if not body or case.grade(body) != "pass":
                raise ValueError("Cannot reproduce planning evidence")
            plan = GoalPlan.model_validate_json(body)
            item = features(model, arm, plan)
            jobs[int(request.split("/")[1])].append((item, preflight(plan), case, plan))
    if eligible != 720 or sum(map(len, jobs.values())) != 487:
        raise ValueError("Different population")
    return jobs


async def collect(path, out):
    batches = load(path)
    with out.open("x", encoding="utf-8") as stream:
        for wave, batch in batches.items():
            archive = [(i, case, plan) for i, (f, _, case, plan) in enumerate(batch) if f.action == "save"]
            cancel = [(i, case, plan) for i, (f, _, case, plan) in enumerate(batch) if f.action == "cancel"]
            summaries = await repeat(archive)
            cancellations = await run_local(cancel)
            if set(summaries) & set(cancellations) or len(summaries) + len(cancellations) != len(batch):
                raise ValueError("Unmatched local jobs")
            for i, (f, blocked, _, _) in enumerate(batch):
                outcome = summaries[i].outcome if i in summaries else cancellations[i]
                writes = summaries[i].writes if i in summaries else int(outcome == "verified")
                stream.write(json.dumps(dict(wave=wave, features=asdict(f), blocked=blocked, outcome=outcome,
                                             writes=writes), separators=(",", ":")) + "\n")
            stream.flush()
            print(f"Completed group {wave-1}/12 ({len(batch)} records)", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    asyncio.run(collect(args.journal, args.output))
