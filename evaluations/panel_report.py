"""Read-only audit, export of categorical marks, and offline V2 replication."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
from itertools import chain
import json
from pathlib import Path
import sqlite3

from .memory_replay import CODES, MARKS
from .memory_report import usage
from .panel_cases import TOPICS, stage, tasks
from .panel_policy import ARMS, GROUPS, Portfolio, develop, route
from .panel_run import MODELS, NANO, WAVES, prior, protocol, trials


def seed_bank(grades):
    return Portfolio.from_seed(chain(tasks(0), tasks(1)), {k: v["base"] for k, v in grades.items()
                                                           if k.startswith("seed/")})


def encode(grades):
    return [{a: "".join(grades.get(c.key, {}).get(a, "-") for c in tasks(i))
             for a in (ARMS if i >= 2 else ["base"])} for i in range(WAVES)]


def decode(card):
    if len(card) != WAVES:
        raise ValueError("Wrong number of waves")
    grades = {}
    for i, panel in enumerate(card):
        if (set(panel) != (set(ARMS) if i >= 2 else {"base"})
                or any(len(line) != 2*len(TOPICS) for line in panel.values())):
            raise ValueError("Incomplete panel")
        for pos, q in enumerate(tasks(i)):
            values = {k: v[pos] for k, v in panel.items() if v[pos] != "-"}
            if any(v not in MARKS for v in values.values()):
                raise ValueError("Unknown mark")
            if stage(i) != "test" and (len(values) != len(panel) or "?" in values.values()):
                raise ValueError("Missing development observation")
            if values:
                grades[q.key] = values
    return grades


def policies(grades):
    # Test outcomes are never passed to the proposal controller.
    training = {k: v for k, v in grades.items() if not k.startswith("test/")}
    return develop(seed_bank(training), training)


def paired(items, frozen):
    if len(items) % 2:
        raise ValueError("Unmatched tasks")
    routes = {a: dict.fromkeys(GROUPS, a) for a in ARMS}
    routes.update({name: row["policy"] for name, row in frozen.items()})
    choices = {name: [rules[route(q.request)] for q, _ in items] for name, rules in routes.items()}
    labels = {name: [marks[arm] for (_, marks), arm in zip(items, arms, strict=True)]
              for name, arms in choices.items()}
    result = {}
    for name, marks in labels.items():
        same = sum(a == b for a, b in zip(choices[name], choices["full"], strict=True))
        won = sum(a == "P" and b != "P" for a, b in zip(labels["full"], marks, strict=True))
        lost = sum(a != "P" and b == "P" for a, b in zip(labels["full"], marks, strict=True))
        known = [(a, b) for a, b in zip(labels["full"], marks, strict=True) if "U" not in (a, b)]
        both = [marks[i:i+2] == ["P", "P"] for i in range(0, len(marks), 2)]
        full = [labels["full"][i:i+2] == ["P", "P"] for i in range(0, len(marks), 2)]
        result[name] = dict(passed=marks.count("P"), unknown=marks.count("U"), both_passed=sum(both),
                            by_mark=dict(Counter(marks)), same_prompt=same, distinct=len(items)-same,
                            gained=won, lost=lost,
                            jointly_known=len(known), known_gains=sum(a == "P" and b != "P" for a, b in known),
                            known_losses=sum(a != "P" and b == "P" for a, b in known),
                            gained_pairs=sum(a and not b for a, b in zip(full, both)),
                            lost_pairs=sum(b and not a for a, b in zip(full, both)))
    return dict(items=len(items), pairs=len(items)//2, methods=result)


def summarize(card):
    grades = decode(card)
    frozen = policies(grades)
    groups = {k: [] for k in TOPICS}
    skipped = 0
    for index in range(14, WAVES):
        batch = list(tasks(index))
        for a, b in zip(batch[::2], batch[1::2]):
            pair = [(q, grades.get(q.key, {})) for q in (a, b)]
            if not all(set(row) == set(ARMS) and "?" not in row.values() for _, row in pair):
                skipped += 1
                continue
            groups[a.key.split("/")[2]].extend(pair)
    combined = [item for family in groups.values() for item in family]
    return dict(policies=frozen, skipped_pairs=skipped, total=paired(combined, frozen),
                families={k: paired(v, frozen) for k, v in groups.items()})


def saved_plan(folder, digest, answer_digest):
    if not answer_digest:
        return None
    path = folder / (digest + ".json")
    body = path.read_bytes()
    if sha256(body).hexdigest() != answer_digest:
        raise ValueError("Changed private plan")
    return body.decode("utf-8")


def audit(path):
    """Validate fingerprints and every replayable plan. No model text in outputs."""
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        spec = json.loads(db.execute("SELECT spec FROM panel_protocol").fetchone()[0])
        if spec["source"] != protocol() or list(prior(db)) != spec["prior"]:
            raise ValueError("Ledger or source mismatch")
        rows = list(db.execute("SELECT id,fingerprint,low,high,mark,usage,assessment,answer_digest "
                               "FROM panel_calls WHERE id NOT GLOB '*/slice/*' ORDER BY rowid"))
        if any(row[4] is None for row in rows):
            raise ValueError("New requests still in flight")
        snapshots = {k: json.loads(v) for k, v in db.execute("SELECT model,routes FROM panel_freeze")}
    folder = path.parent / "panel-plans"
    by_model = {m: {} for m in MODELS}
    counts = {m: Counter() for m in MODELS}
    costs = {m: {s: [] for s in ("seed", "choose", "audit", "test")} for m in MODELS}
    banks = {m: Portfolio(()) for m in MODELS}
    pos = 0
    for i in range(WAVES):
        if i == 2:
            banks = {m: seed_bank(by_model[m]) for m in MODELS}
        if i == 14:
            for m in MODELS:
                if policies(by_model[m]) != snapshots.get(m):
                    raise ValueError("Unfrozen or changed policy")
        for trial in trials(i, banks):
            if pos >= len(rows):
                break
            key, fingerprint, low, high, mark, raw_usage, raw_result, digest = rows[pos]
            pos += 1
            if (key, fingerprint) != (trial.key, trial.digest):
                raise ValueError("Changed prompt or unexpected sequence")
            observed = json.loads(raw_usage)
            if [low, high] != [observed["low"], observed["high"]]:
                raise ValueError("Cost discrepancy")
            model = trial.model
            costs[model][stage(i)].append({"usage": observed})
            by_model[model].setdefault(trial.case.key, {})[trial.arm] = mark
            answer = saved_plan(folder, fingerprint, digest)
            if answer is None:
                if mark != "X":
                    raise ValueError("Missing plan for a structured output")
                counts[model]["no_validated_plan"] += 1
                continue
            result = trial.case.assess(answer)
            if asdict(result) != json.loads(raw_result) or CODES[result.verdict] != mark:
                raise ValueError("Reassessment differs from the recorded plan")
            counts[model]["replayed"] += 1
            if i >= 14:
                old = trial.case.grade_v1(answer)
                counts[model]["v1_pass"] += old == "pass"
                counts[model]["v1_accept_v2_semantic"] += old == "pass" and mark == "S"
                counts[model]["v1_accept_v2_unknown"] += old == "pass" and mark == "U"
                counts[model]["v1_reject_v2_pass"] += old != "pass" and mark == "P"
    if pos != len(rows):
        raise ValueError("Trailing entries")
    cards = {m: encode(panel) for m, panel in by_model.items()}
    if any(decode(cards[m]) != by_model[m] for m in MODELS):
        raise ValueError("Categorical export failed to round-trip")
    statistics = {m: {s: usage(part) for s, part in totals.items()} for m, totals in costs.items()}
    cumulative = [(spec["prior"][col-1] + sum(r[col] for r in rows))/NANO for col in (2, 3)]
    return cards, dict(calls=len(rows), cumulative_usd=cumulative, observations=counts, usage=statistics)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--marks", type=Path)
    src.add_argument("--journal", type=Path)
    args = parser.parse_args()
    if args.journal:
        cards, stats = audit(args.journal)
        print(json.dumps(dict(cards=cards, accounting=stats), ensure_ascii=False, indent=2))
    else:
        cards = json.loads(args.marks.read_text(encoding="utf-8"))
        print(json.dumps({m: summarize(cards[m]) for m in MODELS}, indent=2))
