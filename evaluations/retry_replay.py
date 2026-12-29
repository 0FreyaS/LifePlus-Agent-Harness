"""Counterfactual fallback audit for the paired planner trials, without API access.

Every retry was actually requested. Substituting a precomputed local decision
is a replay, never an observation of saved money or production latency.
"""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .learning_openai import paired_changes, source_digest
from .learning_probes import TrialGroup, probes
from .memory_run import MODELS, ROUNDS, expected_ids

PHASES = ("fit", "test", "clean")
LABELS = ("P", "F", "X")  # passed, contract-valid failure, invalid contract


def replay(panel, records=None):
    methods = {**TrialGroup().policies, "static": None}
    counts = {method: Counter(direct=0, incorrect=0, fallback=0, gained=0, lost=0, passed=0)
              for method in methods}
    phases = {p: Counter(n=0, passed=0, valid_failures=0, invalid=0) for p in PHASES}
    families = {}
    decisions = []
    for index, marks in enumerate(panel):
        if set(marks) != set(PHASES) or [len(marks[s]) for s in PHASES] != [39, 15, 15]:
            raise ValueError("Missing paired phase")
        learner = TrialGroup()
        positions = Counter()
        for split, case in probes(index):
            for phase in (("fit",) if split == "fit" else ("test", "clean")):
                mark = marks[phase][positions[phase]]
                if mark not in LABELS:
                    raise ValueError("Unknown label")
                positions[phase] += 1
                summary = phases[phase]
                summary["n"] += 1
                summary[{"P": "passed", "F": "valid_failures", "X": "invalid"}[mark]] += 1
                passed = mark == "P"
                if phase == "fit":
                    learner.observe(case, passed)
                elif phase == "clean":
                    families.setdefault(case.family, Counter(n=0, passed=0, invalid=0))
                    families[case.family].update(n=1, passed=int(passed), invalid=int(mark == "X"))
                else:
                    outcomes = {}
                    for name, plan in learner.predict(case).items():
                        correct = case.grade(plan)
                        outcomes[name] = "abstained" if plan is None else "correct" if correct else "incorrect"
                        stat = counts[name]
                        if plan is None:
                            stat["fallback"] += 1
                            stat["passed"] += passed
                        else:
                            stat["direct"] += 1
                            stat["incorrect"] += not correct
                            stat["gained"] += correct and not passed
                            stat["lost"] += passed and not correct
                            stat["passed"] += correct
                    decisions.append({"score": {"family": case.family, "methods": outcomes}})
                    if records is not None and outcomes != records[index, case.key]:
                        raise ValueError("Recomputed decisions differ from frozen predictions")
    comparisons = [("fixed", "adaptive"), ("adaptive", "transfer"), ("transfer", "packed"), ("expanded", "packed")]
    changes = {a + "_to_" + b: paired_changes(decisions, a, b) for a, b in comparisons}
    return dict(phases=phases, clean_by_family=families, injected_with_retry=counts, direct_changes=changes)


def export(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        config, = db.execute("SELECT spec FROM run").fetchone()
        if json.loads(config)["source"] != source_digest():
            raise ValueError("Source mismatch")
        rows = db.execute("SELECT id, data FROM calls WHERE id NOT GLOB 'memory/*' ORDER BY rowid").fetchall()
    if [key for key, _ in rows] != list(expected_ids()) or not all(v for _, v in rows):
        raise ValueError("First phase incomplete")
    panels = {model: [dict.fromkeys(PHASES, "") for _ in range(ROUNDS)] for model in MODELS}
    records = {m: {} for m in MODELS}
    for identifier, data in rows:
        model, index, phase, key = identifier.split("/")
        row = json.loads(data)
        score = row["score"]
        if (row["id"] != identifier or score["phase"] != phase
                or type(score["passed"]) != bool or type(score["valid"]) != bool
                or (score["passed"] and not score["valid"])):
            raise ValueError("Inconsistent score")
        panels[model][int(index)][phase] += "P" if score["passed"] else "F" if score["valid"] else "X"
        if phase == "test":
            records[model][int(index), key] = score["methods"]
    for model, panel in panels.items():
        replay(panel, records[model])
    return panels


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--export-journal", type=Path)
    source.add_argument("--marks", type=Path)
    args = parser.parse_args()
    if args.export_journal:
        output = export(args.export_journal)
    else:
        cards = json.loads(args.marks.read_text(encoding="utf-8"))
        output = {m: replay(cards[m]) for m in MODELS}
    print(json.dumps(output, ensure_ascii=False, indent=2))
