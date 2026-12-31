"""Offline, prequential diagnosis. Past audit rows alone can update the next policy."""
import argparse
from collections import Counter
from itertools import permutations
import json
from pathlib import Path

from .clause_challenge import summarize
from .clause_policy import fit
from .clause_replay import MARKS, decode, development
from .panel_policy import ARMS, round_inputs, route

METHODS = {
    "dual": {},
    "no_meta": dict(meta=False),
    "no_revisit": dict(revisit=False),
    "neither": dict(meta=False, revisit=False),
    "v2_only": dict(judge="v2"),
    "scoped_only": dict(judge="scoped"),
}
VIEWS = ("v2", "scoped")


def _gains(reference, other):
    if not reference or len(reference) != len(other):
        raise ValueError("Expected paired indicators")
    gained = sum(x and not y for x, y in zip(reference, other, strict=True))
    return gained, gained - sum(reference) + sum(other)


def _metrics(marks, arms):
    """Deltas always describe the full dual method relative to the named method."""
    passed = {m: [s == "P" for s in grades] for m, grades in marks.items()}
    pairs = {m: [a and b for a, b in zip(row[::2], row[1::2], strict=True)] for m, row in passed.items()}
    result = {}
    for method, values in passed.items():
        gained, lost = _gains(passed["dual"], values)
        pair_gain, pair_loss = _gains(pairs["dual"], pairs[method])
        result[method] = dict(passed=sum(values), unknown=marks[method].count("U"), pairs=sum(pairs[method]),
                              different=sum(x != y for x, y in zip(arms["dual"], arms[method], strict=True)),
                              gained=gained, lost=lost, pair_gain=pair_gain, pair_loss=pair_loss)
    return result


def evaluate(rows, changes, order, histories):
    # Host-side evaluation after the run. Use the parent frozen before the
    # current wave, never its tentative or post-review choice.
    questions = [q for wave in order[1:] for q in round_inputs(wave)[1]]
    if len(questions) != 60 or len({q.key for q in questions}) != 60:
        raise ValueError("Invalid held-next audit sequence")
    choices = {arm: [arm]*len(questions) for arm in ARMS}
    for name, history in histories.items():
        choices[name] = [h["routes"][route(q.text)]["parent"]
                         for h, w in zip(history[1:], order[1:], strict=True) for q in round_inputs(w)[1]]
    result = {}
    for version in VIEWS:
        labels = {}
        for method, selected in choices.items():
            labels[method] = []
            for q, arm in zip(questions, selected, strict=True):
                original = rows[q.key][arm]
                mark = changes.get((q.key, arm), original) if version == "scoped" else original
                if mark in ("-", "?"):
                    raise ValueError("No comparison without both labels")
                labels[method].append(mark)
        result[version] = _metrics(labels, choices)
    return result


def experiment(rows, changes, order):
    histories, stats = {}, {}
    for method, options in METHODS.items():
        frozen, history, seen = fit(rows, changes, order=order, **options)
        histories[method] = history
        decisions = [d for h in history for d in h["routes"].values()]
        stats[method] = dict(selected=frozen, observed=len(seen), changed_labels=len(seen & changes.keys()),
                             promoted=sum(d["parent"] != d["selected"] for d in decisions),
                             rollback=sum(d["rollback"] for d in decisions),
                             disputes=sum(d["disputes"] for d in history[-1]["routes"].values()))
    reference = set(k for h in histories["dual"] for k in h["used"] if k.startswith("choose/"))
    for method, history in histories.items():
        selected = {k for h in history for k in h["used"] if k.startswith("choose/")}
        stats[method]["different_pairs"] = len(reference - selected) // 2
    return dict(metrics=evaluate(rows, changes, order, histories), behavior=stats), histories


def sensitivity(results, version):
    table = {}
    for m in (*METHODS, *ARMS):
        values = [r["metrics"][version][m] for r in results]
        stats = {}
        for metric, x, y in (("questions", "gained", "lost"), ("pairs", "pair_gain", "pair_loss")):
            diffs = [v[x]-v[y] for v in values]
            stats[metric] = dict(wins=sum(n > 0 for n in diffs), ties=diffs.count(0),
                                 losses=sum(n < 0 for n in diffs), min=min(diffs), max=max(diffs))
        table[m] = dict(**stats, changed_orders=sum(bool(v["different"]) for v in values))
    return table


def study(data, trace=None):
    grades = development()
    changes = decode(data, grades)
    output, records = {}, {}
    for model, rows in grades.items():
        deltas = changes[model]
        by_topic = {}
        for (key, arm), new in deltas.items():
            by_topic.setdefault(key.split("/")[2], Counter())[rows[key][arm]+new] += 1
        runs = []
        for order in permutations(range(4)):
            result, history = experiment(rows, deltas, order)
            runs.append(result)
            if order == (0, 1, 2, 3):
                records[model] = history
        output[model] = dict(transitions=by_topic, primary=runs[0],
                             orders={v: sensitivity(runs, v) for v in VIEWS})
    if trace is not None:
        with trace.open("x", encoding="utf-8") as f:
            json.dump(records, f, sort_keys=True, indent=2)
    return dict(challenge=summarize(), models=output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--marks", type=Path, default=MARKS)
    parser.add_argument("--trace", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(json.loads(args.marks.read_text()), args.trace), sort_keys=True, indent=2))
