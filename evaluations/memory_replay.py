"""Rebuild retrieval, proposal order and paired scores from categorical marks only."""
import argparse
from collections import defaultdict
from contextlib import closing
from copy import copy
import json
from pathlib import Path
import sqlite3

from .memory_policy import FAMILIES, STRATEGIES, Learner, cases
from .memory_report import ARMS, memory
from .memory_run import BLOCKS, MODELS, phase_spec

MARKS = dict(P="pass", X="invalid", N="count", Q="entity", D="dependency", B="binding", V="value")
MARKS["?"] = "unobserved"
CODES = {v: k for k, v in MARKS.items()}
WIDTH = len(FAMILIES) * 2


def encode(rows):
    """Allowlist marks only. Never serialize provider messages, keys, IDs or usage."""
    marks = defaultdict(dict)
    for row in rows:
        _, _, split, n, family, side, _ = row["id"].split("/")
        for arm in row["score"]["arms"]:
            key = (split, int(n), family, side)
            if arm in marks[key]:
                raise ValueError("Duplicate mark")
            marks[key][arm] = CODES[row["score"]["verdict"]]

    def stage(name, index):
        subset = [marks[name, index, family, side] for family in FAMILIES[:6] for side in ("0", "1")]
        return {arm: "".join(item[arm] for item in subset) for arm in subset[0]}

    final = [marks[k] for k in sorted((k for k in marks if k[0] == "final"),
                                      key=lambda k: (k[1], FAMILIES.index(k[2]), k[3]))]
    return dict(teach=[stage("teach", i)["current"] for i in range(3)],
                check=[stage("check", i) for i in range(3)],
                final={arm: "".join(cell.get(arm, "-") for cell in final) for arm in ARMS})


def replay(card, inspect=None, *, visit=None):
    """Read marks in protocol order. Reconstruct message sharing from retrieved keys."""
    if len(card["teach"]) != 3 or len(card["check"]) != 3:
        raise ValueError("Expected three teaching rounds")
    learner = Learner()
    trace, rows, explanation = [], [], None

    def read(split, index, policies, table):
        nonlocal explanation
        items = list(cases(split, index))
        size = len(next(iter(table.values())))
        if set(table) != set(policies) or any(len(v) != size for v in table.values()):
            raise ValueError("Inconsistent policy panel")
        if split != "final" and size != len(items):
            raise ValueError("Missing feedback")
        scores = {name: {} for name in policies}
        for pos, case in enumerate(items[:size]):
            seen = {}
            details = {}
            for arm, policy in policies.items():
                examples = tuple(e.key for e in policy.retrieve(case.request))
                mark = table[arm][pos]
                if mark == "?" and split != "final":
                    raise ValueError("Missing training evidence")
                if mark not in MARKS and not (mark == "-" and split == "final" and pos == size - 1):
                    raise ValueError("Invalid mark or gap")
                if examples in seen:
                    if seen[examples]["verdict"] != MARKS.get(mark):
                        raise ValueError("Conflicting scores for identical prompts")
                    seen[examples]["arms"].append(arm)
                else:
                    seen[examples] = dict(arms=[arm], verdict=MARKS.get(mark))
                scores[arm][case.key] = mark == "P"
                details[arm] = dict(rule=policy.rule, examples=examples, verdict=MARKS.get(mark))
            if not any(v["verdict"] for v in seen.values()):
                raise ValueError("No observation for item")
            if visit:
                visit(case, details)
            if inspect == case.key:
                explanation = dict(key=case.key, request=case.request, arms=details)
            for score in seen.values():
                if score["verdict"] is not None:
                    rows.append(dict(id=f"memory/replay/{case.key}/{score['arms'][0]}", score=score))
        return scores

    for i in range(3):
        taught = read("teach", i, {"current": learner.current}, {"current": card["teach"][i]})["current"]
        # Same incoming snapshot and failures, ablate only priority at this decision.
        blind = copy(learner)
        blind.priority = dict.fromkeys(STRATEGIES, 0)
        blind.teach(taught)
        learner.teach(taught)
        order, reference = list(learner.proposals), list(blind.proposals)
        values = read("check", i, {"current": learner.current, **learner.proposals}, card["check"][i])
        learner.validate(values)
        trace.append(dict(order=order, zero_priority_order=reference,
                          changed_set=set(order) != set(reference), teaching_failures=12 - sum(taught.values())))
    frozen = learner.freeze()
    final = card["final"]
    length = len(final["empty"])
    if not 0 < length <= WIDTH * BLOCKS or any(len(v) != length or "-" in v[:-1] for v in final.values()):
        raise ValueError("Invalid final observation range")
    for offset in range(0, length, WIDTH):
        read("final", offset // WIDTH, frozen, {k: v[offset:offset+WIDTH] for k, v in final.items()})
    if inspect and not explanation:
        raise ValueError("Unknown or unobserved item")
    return rows, trace, explanation


def verify(card, reference=None, inspect=None, *, visit=None):
    rows, trace, explanation = replay(card, inspect, visit=visit)
    if reference is not None:
        expected = {r["id"].split("/", 2)[2]: r["score"] for r in reference}
        if len(reference) != len(rows) or {r["id"].split("/", 2)[2]: r["score"] for r in rows} != expected:
            raise ValueError("Replay differs from journal")
    stats = memory(rows, with_usage=False)
    unknown = sum(r["score"]["verdict"] == "unobserved" for r in rows)
    return dict(observations=len(rows) - unknown, unknown=unknown, proposal_order=trace, **stats, inspect=explanation)


def export(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if db.execute("SELECT spec FROM memory_protocol").fetchall() != [(phase_spec(),)]:
            raise ValueError("Unexpected memory protocol")
        if db.execute("SELECT COUNT(*) FROM calls WHERE data IS NULL").fetchone()[0]:
            raise ValueError("Unsettled request")
        rows = [json.loads(v) for v, in db.execute("SELECT data FROM calls WHERE id GLOB 'memory/*' ORDER BY rowid")]
    result = {}
    for model in MODELS:
        subset = [r for r in rows if r["id"].split("/")[1] == model]
        result[model] = encode(subset)
        verify(result[model], subset)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--export-journal", type=Path)
    source.add_argument("--marks", type=Path)
    parser.add_argument("--case")
    parser.add_argument("--model", choices=MODELS)
    args = parser.parse_args()
    if args.export_journal:
        result = export(args.export_journal)
    else:
        cards = json.loads(args.marks.read_text(encoding="utf-8"))
        result = {}
        for name in ([args.model] if args.model else MODELS):
            report = verify(cards[name], inspect=args.case)
            result[name] = report["inspect"] if args.case else report
    print(json.dumps(result, ensure_ascii=False, indent=2))
