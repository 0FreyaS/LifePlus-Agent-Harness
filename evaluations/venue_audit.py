"""Does independent evidence across different rankings improve blind review after a shift?"""
from collections import Counter
from itertools import product
import json

from .venue_consensus import METHODS, rollout, schedule, score
from .venue_study import LENGTH, METRICS, PREFIX, SCENARIOS, stream

SEEDS = range(900, 1028)


def timeline(seed, scene, target, noise):
    if scene == "offset":
        before = 12 + seed % 12
        new = METRICS[(METRICS.index(target)+1) % 3]
        first, second = (stream(seed, "intermittent", name, noise) for name in (target, new))
        return first[:before] + second[before:], new, before
    cards, final = schedule(seed, scene, target, noise)
    return cards, final, LENGTH//2 if scene == "shift" else PREFIX


def run(seeds=SEEDS):
    seeds = tuple(seeds)
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Unique seeds required")
    rows = []
    for scene, noise, compliance in product((*SCENARIOS, "shift", "offset"), (0, .1), (0, 1)):
        totals = {m: Counter() for m in (*METHODS, "separated_checks")}
        comparisons = {m: {k: Counter(more=0, same=0, fewer=0) for k in ("correct", "conflicting")} for m in METHODS}
        partial = count = 0
        for seed, metric in product(seeds, METRICS):
            cards, final, before = timeline(seed, scene, metric, noise)
            count += len(cards) - before
            log = []
            outputs = {m: rollout(cards, m, compliance) for m in METHODS}
            outputs["separated_checks"] = rollout(cards, "joint", compliance, review_log=log)
            partial += sum(i > before for i in log)
            measured = {m: score(cards, obs, final, before) for m, obs in outputs.items()}
            for m, values in measured.items():
                totals[m].update(values)
                if m == "separated_checks":
                    continue
                for k, counts in comparisons[m].items():
                    delta = measured["separated_checks"][k] - values[k]
                    counts["more" if delta > 0 else "fewer" if delta < 0 else "same"] += 1
        rows.append(dict(scene=scene, noise=noise, compliance=compliance, cards=count,
                         methods=totals, partial=partial, review_vs=comparisons))
    return dict(groups=rows, seeds=list(seeds), users=len(seeds)*3, simulated=True, model_calls=0, tool_calls=0)


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
