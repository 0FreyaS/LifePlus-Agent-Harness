"""Reconcile the small independent confirmation with the original two cost tables."""
import argparse
import asyncio
from collections import Counter
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3

from car_agent.task_planning import GoalPlan
from .memory_replay import CODES
from .memory_report import usage
from .panel_report import saved_plan
from .panel_scope import reconsider
from .slice_execution import run_local
from .slice_run import LIMIT, NANO, PANELS, main, schedule, spec, verify


def paired(left, right):
    if len(left) != len(right) or len(left) % 2 or set(left+right) - set(CODES.values()):
        raise ValueError("Incomplete pair")
    def summary(row):
        return dict(marks=dict(Counter(row)), passed=row.count("P"), unknown=row.count("U"),
                    structural=sum(c in "PSUV" for c in row),
                    both_passed=sum(row[i:i+2] == "PP" for i in range(0, len(row), 2)))
    known = [(a, b) for a, b in zip(left, right) if "U" not in (a, b)]
    sides = [(left[i:i+2], right[i:i+2]) for i in range(0, len(left), 2)]
    return dict(parent=summary(left), candidate=summary(right),
                gained=sum(a != "P" and b == "P" for a, b in zip(left, right)),
                lost=sum(a == "P" and b != "P" for a, b in zip(left, right)),
                known=len(known), known_gains=sum(a != "P" and b == "P" for a, b in known),
                known_losses=sum(a == "P" and b != "P" for a, b in known),
                gained_pairs=sum(a != "PP" and b == "PP" for a, b in sides),
                lost_pairs=sum(a == "PP" and b != "PP" for a, b in sides))


def collect(path):
    expected = ((15508, 16351191360, 16408466360), (4398694140, 4398694140))
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        learned = verify(db, expected)
        if db.execute("SELECT spec FROM slice_protocol").fetchall() != [(spec(learned, expected),)]:
            raise ValueError("Confirmation protocol changed")
        rows = db.execute("SELECT id,fingerprint,low,high,mark,usage,assessment,answer_digest FROM panel_calls "
                          "WHERE id GLOB '*/slice/*' ORDER BY rowid").fetchall()
        count, pending, low, high = main.totals(db)
        if (pending or len(rows) > 144 or count != 3680 + len(rows) or high > main.MAX_INCREMENT
                or high + expected[0][2] > main.MAX_TOTAL or high - expected[1][1] > LIMIT):
            raise ValueError("Pending call or exceeded limit")
    by_id = {}
    local = []
    for trial, row in zip(schedule(learned), rows):
        key, fp, lower, upper, mark, details, assessment, digest = row
        if (key, fp) != (trial.key, trial.digest):
            raise ValueError("Changed inputs")
        u = json.loads(details)
        if u["low"] != lower or u["high"] != upper:
            raise ValueError("Changed usage")
        answer = saved_plan(path.parent/"panel-plans", fp, digest)
        explain = trial.case.assess(answer or "")
        if asdict(explain) != json.loads(assessment) or mark != CODES[explain.verdict]:
            raise ValueError("Changed grade")
        sensitivity = mark
        if answer:
            plan = GoalPlan.model_validate_json(answer)
            if mark == "S" and reconsider(trial.case, plan):
                sensitivity = "P"
            if "/ordinal/" in key and mark == "P":
                local.append((key, trial.case, plan))
        by_id[key] = dict(mark=mark, sensitivity=sensitivity, usage=u)
    actual = asyncio.run(run_local(local))
    summaries = {}
    for topic, model in PANELS:
        policy = learned[model][1][topic]
        left, right = policy["parent"], policy["candidate"]
        panel, adjusted = {left: "", right: ""}, {left: "", right: ""}
        executed = {left: Counter(), right: Counter()}
        for i in range(12):
            keys = [(a, f"{model}/slice/{i}/{topic}/{side}/{a}") for side in range(2) for a in panel]
            if any(k not in by_id for _, k in keys):
                continue
            for a, k in keys:
                panel[a] += by_id[k]["mark"]
                adjusted[a] += by_id[k]["sensitivity"]
                if topic == "ordinal":
                    executed[a][actual.get(k, "blocked_by_grader")] += 1
        summaries[topic] = dict(model=model, proposal=policy, panel=panel, adjusted=adjusted,
                                actual=executed if topic == "ordinal" else None,
                                comparison=paired(panel[left], panel[right]),
                                sensitivity=paired(adjusted[left], adjusted[right]))
    return dict(slices=summaries, usage=usage(list(by_id.values())),
                cumulative_usd=[(expected[0][1]+low)/NANO, (expected[0][2]+high)/NANO])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    print(json.dumps(collect(parser.parse_args().journal), indent=2))
