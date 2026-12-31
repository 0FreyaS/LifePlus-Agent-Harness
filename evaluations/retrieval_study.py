"""Which changes come from a stronger starting prompt, and which from learning?"""
import argparse
from collections import Counter
from itertools import permutations
import json
from pathlib import Path

from car_agent.learning.retrieval import context
from .clause_policy import fit
from .clause_replay import MARKS, decode, development
from .clause_study import VIEWS, _gains
from .panel_policy import ARMS, route, round_inputs
from .retrieval_policy import LocalController

STARTS = ("base", "pair", "joint")
VARIANTS = {
    "broad": {},
    "broad_fixed": {"meta": False},
    "local": {"controller": LocalController},
    "local_fixed": {"controller": LocalController, "meta": False},
    "local_known": {"controller": LocalController, "coverage": False},
}


def summarize(marks):
    passed = [m == "P" for m in marks]
    pairs = [a and b for a, b in zip(passed[::2], passed[1::2], strict=True)]
    return dict(passed=sum(passed), unknown=marks.count("U"), pairs=sum(pairs))


def relative(left, right):
    if len(left) != len(right) or not left or len(left) % 2:
        raise ValueError("Expected paired outcomes")
    a, b = ([m == "P" for m in marks] for marks in (left, right))
    gained, lost = _gains(a, b)
    pg, pl = _gains([x and y for x, y in zip(a[::2], a[1::2], strict=True)],
                    [x and y for x, y in zip(b[::2], b[1::2], strict=True)])
    return dict(gained=gained, lost=lost, pair_gain=pg, pair_loss=pl,
                confirmed_gain=sum(x == "P" and y not in ("P", "U") for x, y in zip(left, right)),
                confirmed_loss=sum(y == "P" and x not in ("P", "U") for x, y in zip(left, right)))


def measure(rows, changes, order, *, traces=None):
    if sorted(order) != [0, 1, 2, 3]:
        raise ValueError("Each development round must appear once")
    # Do all learning before letting the observer reveal the unselected audit cells.
    batches = [round_inputs(i)[1] for i in order[1:]]
    questions = [q for batch in batches for q in batch]
    if len({q.key for q in questions}) != 60 or not all(q.key.startswith("audit/") for q in questions):
        raise ValueError("Invalid prequential split")
    forecasts = {a: [a]*60 for a in ARMS}
    behavior = {}
    for origin in STARTS:
        for variant, options in VARIANTS.items():
            method = origin + "/" + variant
            frozen, history, seen = fit(rows, changes, initial=origin, order=order, **options)
            if traces is not None:
                traces[method] = dict(final=frozen, steps=history)
            identify = context if variant.startswith("local") else route
            forecasts[method] = [h["routes"][identify(q.text)]["parent"]
                                 for batch, h in zip(batches, history[1:], strict=True) for q in batch]
            decisions = [r for h in history for r in h["routes"].values()]
            behavior[method] = dict(observed=len(seen), switched=sum(r["selected"] != r["parent"] for r in decisions),
                                    causes=dict(Counter(r["cause"] for r in decisions if "cause" in r)),
                                    different=sum(a != origin for a in forecasts[method]))
    measurements = {}
    for view in VIEWS:
        labels = {}
        for method, prompts in forecasts.items():
            marks = []
            for q, a in zip(questions, prompts, strict=True):
                old = rows[q.key][a]
                mark = changes.get((q.key, a), old) if view == "scoped" else old
                if mark in ("-", "?"):
                    raise ValueError("Missing audit result")
                marks.append(mark)
            labels[method] = marks
        fixed = {a: summarize(labels[a]) for a in ARMS}
        comparisons = {}
        for method in behavior:
            origin, variant = method.split("/")
            score = labels[method]
            baseline = labels[origin]
            entry = dict(**summarize(score), vs_start=relative(score, baseline),
                         start_over_base=fixed[origin]["passed"]-fixed["base"]["passed"])
            if variant in ("local", "broad"):
                control = method + "_fixed"
                entry["vs_fixed_order"] = relative(score, labels[control])
                entry["reordered_choices"] = sum(a != b for a, b in zip(forecasts[method], forecasts[control]))
            if variant == "local":
                entry["vs_known_only"] = relative(score, labels[method + "_known"])
            comparisons[method] = entry
        measurements[view] = dict(fixed=fixed, policies=comparisons)
    return dict(behavior=behavior, metrics=measurements)


def distribution(entries):
    def stats(values):
        return dict(wins=sum(v > 0 for v in values), ties=values.count(0), losses=sum(v < 0 for v in values),
                    minimum=min(values), maximum=max(values))
    return dict(questions=stats([e["gained"]-e["lost"] for e in entries]),
                pairs=stats([e["pair_gain"]-e["pair_loss"] for e in entries]))


def study(trace=None):
    rows = development()
    changes = decode(json.loads(MARKS.read_text()), rows)
    output, traces = {}, {}
    for model, table in rows.items():
        traces[model] = {}
        results = [measure(table, changes[model], order, traces=traces[model] if i == 0 else None)
                   for i, order in enumerate(permutations(range(4)))]
        primary = results[0]
        orders = {}
        for view in VIEWS:
            per_method = {}
            for method, reference in primary["metrics"][view]["policies"].items():
                items = [r["metrics"][view]["policies"][method] for r in results]
                per_method[method] = {k: distribution([v[k] for v in items]) for k in reference if k.startswith("vs_")}
                per_method[method]["changed"] = sum(bool(r["behavior"][method]["different"]) for r in results)
            orders[view] = per_method
        output[model] = dict(primary=primary, orders=orders)
    if trace:
        with trace.open("x", encoding="utf-8") as f:
            json.dump(traces, f, sort_keys=True, indent=2)
    return dict(new_model_calls=0, evaluations_per_policy=400, questions=60, pairs=30, permutations=24, models=output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", type=Path)
    print(json.dumps(study(parser.parse_args().trace), sort_keys=True, indent=2))
