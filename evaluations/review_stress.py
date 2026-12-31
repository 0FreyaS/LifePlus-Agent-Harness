"""Controlled availability and drift; no fabricated model responses or calls."""
from collections import Counter
import json
from random import Random

from .review_budget import DEFAULT, METHODS, decision, load, trial

REGIMES = ("stable", "shift", "noise")
CONTEXTS = (("save", "item"), ("save", "list"), ("cancel", "item"))
CONTROLS = (*METHODS, "operation", "recent")


def challenge(cohort, regime, seed):
    if regime not in REGIMES:
        raise ValueError("Unknown stress regime")
    # Pair the environmental draws across regimes, independently of the
    # scheduler's seed. The latter controls common probes and tie-breaking.
    rng = Random(f"environment/{seed}")
    first, second = rng.sample(CONTEXTS, k=2)
    stream = {}
    for t, (wave, records) in enumerate(cohort.items()):
        hot = second if regime == "shift" and t >= 6 else first
        rows = []
        for item, blocked, _, _ in records:
            rate = .30 if (item.action, item.scope) == hot else .02
            if regime == "noise":
                rate = .11
            unknown, draw = rng.random(), rng.random()
            result = "unknown" if unknown < .02 else "evidence_failed" if draw < rate else "verified"
            rows.append((item, blocked, result, 0))
        stream[wave] = rows
    return stream


def compare(group):
    result = {m: Counter() for m in CONTROLS}
    effects = {m: {ref: Counter() for ref in ("random", "equal", "adaptive", "operation") if m != ref}
               for m in ("adaptive", "recent")}
    history = []
    for seed in range(200, 232):
        runs = {name: trial(group[seed], name, seed) for name in CONTROLS}
        labels = Counter(label for rows in group[seed].values() for _, _, label, _ in rows)
        failures = labels["evidence_failed"]
        for name, row in runs.items():
            found = len(row["hits"])
            uncertain = sum(decision(group[seed][i][j][2]) is None for i, j in row["chosen"])
            result[name].update(found=found, missed=failures-found, early=row["early"],
                                late=found-row["early"], unknown=uncertain)
            if name not in effects:
                continue
            for ref, totals in effects[name].items():
                a, b = row["hits"], runs[ref]["hits"]
                change = "wins" if len(a) > len(b) else "losses" if len(a) < len(b) else "ties"
                totals.update({"gained": len(a-b), "lost": len(b-a), change: 1,
                               "late_net": sum(i >= 8 for i, _ in a-b) - sum(i >= 8 for i, _ in b-a)})
        history.append(dict(seed=seed, total=failures, unknown=labels["unknown"],
                            found={n: len(r["hits"]) for n, r in runs.items()}))
    return dict(scores=result, effects=effects, trials=history)


def evaluate():
    records = load(DEFAULT)
    return dict(scope="simulated_issues_over_anonymous_features", model_calls=0, tool_calls=0,
                per_seed=96, common_sentinels=24, seeds=32,
                conditions={r: compare({s: challenge(records, r, s) for s in range(200, 232)}) for r in REGIMES})


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
