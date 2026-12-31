"""Post-hoc checks on disputed labels. No changed grade enters the frozen learner."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from car_agent.task_planning import GoalPlan
from .clause_grader import assess
from .clause_policy import fit
from .clause_replay import MARKS, WAVES, decode
from .evidence_credit import bank_for, development
from .panel_cases import tasks
from .panel_policy import round_inputs, route
from .panel_report import saved_plan
from .panel_run import protocol, trials


def swaps(case, opposite, plan):
    """Keep the actual graph and all but one query. Independent of the clause parser."""
    def score(p):
        return assess(case, p.model_dump_json()).verdict

    if score(plan) != "pass":
        raise ValueError("Expected a confirmed reclassification")
    copied = plan.model_copy(deep=True)
    ids = {t.id: f"rev{i}" for i, t in enumerate(copied.tasks)}
    copied.tasks.reverse()
    for t in copied.tasks:
        t.id = ids[t.id]
        t.depends_on = [ids[d] for d in t.depends_on]
        t.bind_slots = {k: ids[v.split(".")[0]]+"."+v.split(".", 1)[1] for k, v in t.bind_slots.items()}
    result = {"renamed": score(copied)}
    # Exactly one reference task differs within a contrast. It may be the
    # route in a chain, even when the actual reclassification involves saving.
    (changed, twin), = [(a, b) for a, b in zip(case.gold.tasks, opposite.gold.tasks, strict=True)
                        if a.query != b.query]
    twin_plan = plan.model_copy(deep=True)
    target, = [t for t in twin_plan.tasks if t.domain == changed.domain and set(t.bind_slots) == set(changed.bind_slots)]
    target.query = twin.query
    result["opposite_query"] = score(twin_plan)

    write, = [t for t in copied.tasks if "details" in t.bind_slots]
    source_id = write.bind_slots["details"].split(".")[0]
    source, = [t.domain for t in copied.tasks if t.id == source_id]
    same, different = {"music": ("歌曲", "商家"), "local_life": ("商家", "歌曲"),
                       "navigation": ("路线", "天气"), "weather": ("天气", "路线")}[source]
    original = write.query
    for label, text in (("prohibit_target", original+"，"+same+"不要保存"),
                        ("exclude_other", original+"，"+different+"不要保存"),
                        ("no_affirmative", different+"不要保存")):
        write.query = text
        result[label] = score(copied)
    return result


def verify(path, grades, changes):
    """Read only relevant archived plans by the exact original prompt and ID."""
    banks = {m: bank_for(rows) for m, rows in grades.items()}
    result = {}
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if json.loads(db.execute("SELECT spec FROM panel_protocol").fetchone()[0])["source"] != protocol():
            raise ValueError("Panel protocol mismatch")
        for i in WAVES:
            batch = list(tasks(i))
            opposite = {c.key: batch[j ^ 1] for j, c in enumerate(batch)}
            for trial in trials(i, banks):
                model, case, arm = trial.model, trial.case, trial.arm
                if changes[model].get((case.key, arm)) != "P":
                    continue
                row = db.execute("SELECT fingerprint, answer_digest, mark FROM panel_calls WHERE id=?",
                                 (trial.key,)).fetchone()
                if not row or row[0] != trial.digest or row[2] != grades[model][case.key][arm]:
                    raise ValueError("Missing or changed source")
                raw = saved_plan(path.parent / "panel-plans", trial.digest, row[1])
                if not raw or case.grade(raw) != "semantic":
                    raise ValueError("Reclassification cannot be reproduced")
                outputs = swaps(case, opposite[case.key], GoalPlan.model_validate_json(raw))
                for probe, label in outputs.items():
                    result.setdefault(model, {}).setdefault(probe, Counter())[label] += 1
    for model, delta in changes.items():
        if sum(result[model]["renamed"].values()) != sum(m == "P" for m in delta.values()):
            raise ValueError("Incomplete probe set")
    return result


def explain(rows, changes):
    """Count the nonpass side of each difference, including abstentions."""
    _, history, _ = fit(rows, changes)
    gaps = {}
    for name in ("pair", "joint"):
        counts = Counter()
        for i in range(1, 4):
            for q in round_inputs(i)[1]:
                group = route(q.text)
                arm = history[i]["routes"][group]["parent"]

                def label(a):
                    return changes.get((q.key, a), rows[q.key][a])

                ours, other = label(arm), label(name)
                if (ours == "P") != (other == "P"):
                    effect = "gained" if ours == "P" else "lost"
                    reason = other if ours == "P" else ours
                    counts[effect, group, q.key.split("/")[2], arm, reason] += 1
        gaps[name] = [dict(effect=e, route=g, topic=t, prompt=a, mark=m, count=n)
                      for (e, g, t, a, m), n in sorted(counts.items())]
    return gaps


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path)
    args = parser.parse_args()
    rows = development()
    updates = decode(json.loads(MARKS.read_text()), rows)
    output = dict(differences={m: explain(table, updates[m]) for m, table in rows.items()})
    if args.journal:
        output["checks"] = verify(args.journal, rows, updates)
    print(json.dumps(output, sort_keys=True, indent=2))
