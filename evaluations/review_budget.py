"""Budgeted, prequential review. Public categories are outside the selection interface."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from car_agent.learning.review import Features, METHODS, Reviewer

ISSUES = frozenset(("ambiguous_operation", "unclear_operation", "no_approval", "proposal_mismatch",
                    "wrong_proposal", "wrong_readback", "evidence_failed", "fail"))
UNRESOLVED = frozenset(("missing_source", "incomplete", "receipt_failed", "unknown", "simulated"))
DEFAULT = Path(__file__).parent / "learning/34-local-review.jsonl"


def decision(label):
    if label in ISSUES:
        return True
    if label == "verified":
        return False
    if label in UNRESOLVED:
        return None
    raise ValueError("Unregistered outcome")


def load(path):
    batches = {i: [] for i in range(2, 14)}
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if (set(row) != {"wave", "features", "blocked", "outcome", "writes"}
                or row["wave"] not in batches or row["writes"] not in (0, 1)
                or type(row["blocked"]) is not bool):
            raise ValueError("Invalid study row")
        features = Features(**row["features"])
        decision(row["outcome"])
        batches[row["wave"]].append((features, row["blocked"], row["outcome"], row["writes"]))
    if sum(map(len, batches.values())) != 487 or min(map(len, batches.values())) < 8:
        raise ValueError("Incomplete cohort")
    return batches


def trial(batches, method, seed, *, learner=None):
    if learner is None:
        learner = Reviewer(method)
    chosen = []
    hits = set()
    weights = []
    selections = {}
    for i, rows in batches.items():
        visible = tuple(x[0] for x in rows)
        allowed = [x[1] for x in rows] if method == "preflight" else None
        weights.append([round(x, 6) for x in learner.weights()])
        picked = learner.choose(visible, Random(1000*seed + i), blocked=allowed)
        selections[i] = picked
        # No rank update before all eight selections are frozen.
        answers = {j: decision(rows[j][2]) for j in picked}
        learner.observe(answers)
        chosen.extend((i, j) for j in picked)
        hits.update((i, j) for j in picked if answers[j])
    if len(set(chosen)) != 96:
        raise ValueError("Unequal budget")
    return dict(chosen=chosen, selections=selections, hits=hits, weights=weights,
                causes=Counter(batches[i][j][2] for i, j in hits),
                early=sum(i < 8 for i, _ in hits), nontrivial=sum(not batches[i][j][1] for i, j in hits))


def experiment(path=DEFAULT):
    batches = load(path)
    population = Counter()
    actions, failures = Counter(), Counter()
    for records in batches.values():
        for item, blocked, label, writes in records:
            population[label] += 1
            actions[item.action] += writes
            if decision(label):
                failures["blocked" if blocked else "beyond_preflight"] += 1
    total = sum(failures.values())
    aggregate = {k: Counter() for k in METHODS}
    comparisons = {k: Counter() for k in METHODS if k != "adaptive"}
    runs = []
    for seed in range(32):
        data = {name: trial(batches, name, seed) for name in METHODS}
        reference = data["adaptive"]
        for name, result in data.items():
            assert all(result["selections"][i][:2] == reference["selections"][i][:2] for i in batches)
            count = len(result["hits"])
            aggregate[name].update(inspected=96, found=count, missed=total-count,
                                   early=result["early"], late=count-result["early"],
                                   beyond_preflight=result["nontrivial"], **result["causes"])
            if name != "adaptive":
                gained = len(reference["hits"] - result["hits"])
                lost = len(result["hits"] - reference["hits"])
                outcome = "wins" if gained > lost else "losses" if gained < lost else "ties"
                comparisons[name].update({"gained": gained, "lost": lost, outcome: 1})
        runs.append(dict(seed=seed, found={name: len(d["hits"]) for name,d in data.items()},
                         selected=reference["chosen"], weights=reference["weights"]))
    return dict(source=sha256(path.read_bytes()).hexdigest(), unique=487, waves=12, trials=32, per_wave=8,
                population=population, verified_local_operations=actions, needs_review=failures,
                aggregate=aggregate, adaptive_versus=comparisons, runs=runs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cohort", type=Path, nargs="?", default=DEFAULT)
    print(json.dumps(experiment(parser.parse_args().cohort), ensure_ascii=False, indent=2))
