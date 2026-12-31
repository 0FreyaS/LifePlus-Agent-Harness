"""Secondary tests on one frozen response matrix. No model transport."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from itertools import permutations
import json
from pathlib import Path
import sqlite3

from car_agent.task_planning import GoalPlan
from .panel_cases import TOPICS, tasks
from .panel_policy import ARMS, Controller, round_inputs
from .panel_report import MODELS, WAVES, audit, decode, paired, saved_plan, seed_bank


def sensitivity(card):
    grades = decode(card)
    bank = seed_bank(grades)
    development = {k: v for k, v in grades.items() if k.startswith(("audit/", "choose/"))}
    rounds = [round_inputs(i) for i in range(4)]
    conditions = dict(full={}, fixed_order=dict(meta=False), passive=dict(active=False),
                      no_audit=dict(review=False))
    held = []
    for i in range(14, WAVES):
        batch = list(tasks(i))
        for a, b in zip(batch[::2], batch[1::2]):
            if all(set(grades.get(q.key, {})) == set(ARMS) and "?" not in grades[q.key].values() for q in (a, b)):
                held.extend((q, grades[q.key]) for q in (a, b))
    orderings = []
    for order in permutations(range(4)):
        policies, traces = {}, {}
        for method, flags in conditions.items():
            agent = Controller(bank, **flags)
            for r in order:
                agent.update(*rounds[r], lambda k, a: development[k][a])
            policies[method] = dict(policy=agent.freeze())
            traces[method] = agent.history
        results = paired(held, policies)["methods"]
        orderings.append(dict(order=order, routes={m: p["policy"] for m, p in policies.items()},
                              rollback=sum(v["rollback"] for h in traces["full"] for v in h["routes"].values()),
                              changed_order=sum(x["routes"][g]["order"] != y["routes"][g]["order"]
                                                for x, y in zip(traces["full"], traces["fixed_order"])
                                                for g in x["routes"]),
                              scores={m: {k: results[m][k] for k in
                                      ("passed", "both_passed", "distinct", "gained", "lost")} for m in conditions}))
    stats = {}
    for name in conditions:
        deltas = [d["scores"][name] for d in orderings]
        values = [d["passed"] for d in deltas]
        stats[name] = dict(min=min(values), max=max(values),
                           choices_differ=sum(d["distinct"] > 0 for d in deltas),
                           wins=sum(d["gained"] > d["lost"] for d in deltas),
                           ties=sum(d["gained"] == d["lost"] for d in deltas),
                           losses=sum(d["gained"] < d["lost"] for d in deltas),
                           gained=sum(d["gained"] for d in deltas), lost=sum(d["lost"] for d in deltas))
    return dict(items=len(held), stats=stats, orders=orderings)


def rename(plan):
    names = {t.id: f"node{i}" for i, t in enumerate(plan.tasks)}
    copy = plan.model_copy(deep=True)
    for task in copy.tasks:
        task.id = names[task.id]
        task.depends_on = [names[d] for d in task.depends_on]
        task.bind_slots = {k: names[path.split(".")[0]] + "." + path.split(".", 1)[1]
                           for k, path in task.bind_slots.items()}
    copy.tasks.reverse()
    return copy


def swap_query(plan, case, other):
    """Change only the target text, never any graph edge or evidence path."""
    target, = [b for a, b in zip(case.gold.tasks, other.gold.tasks, strict=True) if a.query != b.query]
    copy = plan.model_copy(deep=True)
    match, = [t for t in copy.tasks if t.domain == target.domain and set(t.bind_slots) == set(target.bind_slots)]
    match.query = target.query
    return copy


def mutations(path):
    counts = {m: {family: Counter() for family in TOPICS} for m in MODELS}
    folder = path.parent / "panel-plans"
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for index in range(14, WAVES):
            batch = list(tasks(index))
            for i, case in enumerate(batch):
                for model in MODELS:
                    family = case.key.split("/")[2]
                    stats = counts[model][family]
                    for fp, digest in db.execute("SELECT fingerprint, answer_digest FROM panel_calls "
                                                 "WHERE id GLOB ? AND answer_digest IS NOT NULL",
                                                 (f"{model}/{case.key}/*",)):
                        raw = saved_plan(folder, fp, digest)
                        plan = GoalPlan.model_validate_json(raw)
                        label = case.grade(raw)
                        stats["replayed"] += 1
                        stats["renamed_changed"] += case.grade(rename(plan).model_dump_json()) != label
                        if label == "pass":
                            swapped = swap_query(plan, case, batch[i ^ 1])
                            stats["contradictions"] += 1
                            stats["swap_" + case.grade(swapped.model_dump_json())] += 1
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--marks", type=Path)
    source.add_argument("--journal", type=Path)
    args = parser.parse_args()
    if args.marks:
        source = json.loads(args.marks.read_text(encoding="utf-8"))
        print(json.dumps({m: sensitivity(source[m]) for m in MODELS}, indent=2))
    else:
        audit(args.journal)
        print(json.dumps(mutations(args.journal), indent=2))
