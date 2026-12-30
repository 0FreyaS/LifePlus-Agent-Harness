"""Offline paired attribution, identical-exposure diagnostics and order sensitivity."""
from collections import Counter
from itertools import permutations
import json

from car_agent.learning.credit import compare
from .evidence_credit import certificates, classify, development, fit
from .panel_cases import tasks
from .panel_policy import GROUPS, route

VARIANTS = {
    "binary": ("binary", {}), "neutral": ("neutral", {}), "corroborated": ("corroborated", {}),
    "fixed": ("corroborated", {"meta": False}), "passive": ("corroborated", {"active": False}),
    "no_review": ("corroborated", {"review": False}),
}


def same_exposure(rows, verified, history):
    """Change the interpretation only; never substitute a different historical prompt."""
    questions = {q.key: route(q.request) for i in range(2, 14) for q in tasks(i)}
    totals = {mode: Counter() for mode in ("binary", "neutral", "corroborated")}
    for entry in history:
        for group, trial in entry["routes"].items():
            for split in ("choose", "audit"):
                keys = [k for k in entry["used"] if k.startswith(split+"/") and questions[k] == group]
                for candidate in (trial["order"] if split == "choose" else [trial["tentative"]]):
                    original = None
                    for mode, stats in totals.items():
                        left, right = ({k: classify(rows[k][a], mode, k+"/"+a in verified) for k in keys}
                                       for a in (trial["parent"], candidate))
                        delta = compare(left, right)
                        if original is None:
                            original = delta
                        stats.update(vars(delta))
                        stats.update(comparisons=1, changed=int(original.credit != delta.credit),
                                     credit=delta.credit, items=len(keys))
    return totals


def analyze_model(rows, verified):
    methods = {}
    for name, (mode, options) in VARIANTS.items():
        current, history, seen = fit(rows, verified, mode, **options)
        methods[name] = dict(routes=current, observations=len(seen), history=history)
    matched = same_exposure(rows, verified, methods["binary"]["history"])
    variations = []
    for order in permutations(range(4)):
        decisions = {}
        for name, (mode, options) in VARIANTS.items():
            current, history, _ = fit(rows, verified, mode, order, **options)
            decisions[name] = dict(routes=current, rollbacks=sum(
                d["rollback"] for h in history for d in h["routes"].values()))
        variations.append(dict(order=order, decisions=decisions))
    different = {}
    for name in VARIANTS:
        different[name] = {group: sum(
            row["decisions"][name]["routes"][group] != row["decisions"]["corroborated"]["routes"][group]
            for row in variations) for group in GROUPS}
    return dict(matched=matched, methods=methods, order_changes=different, variations=variations)


def report():
    supported = certificates()
    return {m: analyze_model(rows, supported[m]) for m, rows in development().items()}


if __name__ == "__main__":
    print(json.dumps(report(), ensure_ascii=False, indent=2))
