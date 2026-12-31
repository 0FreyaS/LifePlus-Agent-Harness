"""Frozen, synthetic change-point stress test of *review selection*, not planning."""
from __future__ import annotations

from collections import Counter
import json
from random import Random

from car_agent.learning.review import VIEWS
from car_agent.learning.review_change import ChangeReviewer
from .review_budget import DEFAULT, load, trial

SEEDS = range(320, 384)
ENVIRONMENTS = ("steady", "abrupt", "gradual", "switch", "noise")
CANDIDATES = {
    "mixture": {}, "sentinels": {"probes_only": True}, "static": {"hazards": (0.,)},
    "infrequent": {"hazards": (1/12,)}, "frequent": {"hazards": (1/3,)},
}
METHODS = ("random", "equal", "adaptive", "recent", *CANDIDATES)


def hidden(cohort, mode, seed):
    if mode not in ENVIRONMENTS:
        raise ValueError("Unknown environment")
    rng = Random(f"held-out-review/{seed}")
    change = rng.randint(3, 9)
    first, other = rng.sample(range(len(VIEWS)), 2)

    def contexts(view):
        keys = sorted({q.contexts()[view] for batch in cohort.values() for q, *_ in batch})
        rng.shuffle(keys)
        n = max(1, round(len(keys)/3))
        if 2*n > len(keys):
            raise ValueError("Not enough disjoint contexts")
        return set(keys[:n]), set(keys[n:2*n])

    early, late = contexts(first)
    replacement, _ = contexts(other)
    stream = {}
    for time, (wave, rows) in enumerate(cohort.items()):
        current = []
        for q, blocked, _, _ in rows:
            keys = q.contexts()
            a = .30 if keys[first] in early else .02
            b = .30 if keys[first] in late else .02
            c = .30 if keys[other] in replacement else .02
            rates = {"steady": a, "abrupt": a if time < change else b, "gradual": a + (b-a)*time/11,
                     "switch": a if time < change else c, "noise": .11}
            missing, draw = rng.random(), rng.random()
            result = "unknown" if missing < .02 else "evidence_failed" if draw < rates[mode] else "verified"
            current.append((q, blocked, result, 0))
        stream[wave] = current
    return stream, change, first, other


def run_one(cohort, mode, seed):
    stream, change, first, other = hidden(cohort, mode, seed)
    runs = {}
    for name in METHODS:
        algorithm = ChangeReviewer(**CANDIDATES[name]) if name in CANDIDATES else None
        runs[name] = trial(stream, name, seed, learner=algorithm)
    reference = runs["mixture"]
    if any(row["selections"][i][:2] != reference["selections"][i][:2]
           for i in stream for row in runs.values()):
        raise ValueError("Unmatched sentinel budget")
    after = set(list(stream)[change:])
    hits = reference["hits"]
    outcomes = {}
    for name, row in runs.items():
        found = row["hits"]
        outcomes[name] = dict(found=len(found), late=len(found)-row["early"],
                              after=sum(i in after for i, _ in found),
                              gained=len(hits-found), lost=len(found-hits))
    issues = sum(v == "evidence_failed" for batch in stream.values() for _, _, v, _ in batch)
    return dict(seed=seed, change=change, first=VIEWS[first], alternate=VIEWS[other], issues=issues, scores=outcomes)


def summarize(trials):
    scores = {name: Counter() for name in METHODS}
    for row in trials:
        for name, values in row["scores"].items():
            scores[name].update(values)
            scores[name]["missed"] += row["issues"] - values["found"]
            scores[name]["wins" if values["gained"] > values["lost"] else
                         "losses" if values["gained"] < values["lost"] else "ties"] += 1
    return dict(scores=scores, by_seed=[[x["seed"], x["change"], x["first"], x["alternate"], x["issues"],
                                         *[x["scores"][name]["found"] for name in METHODS]] for x in trials])


def experiment():
    cohort = load(DEFAULT)
    return dict(scope="synthetic_review_priority_only", model_calls=0, tool_calls=0, rows=487,
                seeds=len(SEEDS), budget=96, sentinels=24,
                columns=["seed", "change_after_batch", "first_axis", "alternate_axis", "issues", *METHODS],
                environments={mode: summarize([run_one(cohort, mode, seed) for seed in SEEDS])
                              for mode in ENVIRONMENTS})


if __name__ == "__main__":
    print(json.dumps(experiment(), indent=1))
