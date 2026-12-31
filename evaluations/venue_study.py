"""Paired simulated users and controlled merchant lists. No labels from real people."""
from collections import Counter
from dataclasses import dataclass
from itertools import product
import json
from random import Random

from car_agent.learning.features import signals
from car_agent.learning.policy import Choice, Policy, predict

SEEDS = range(400, 464)
METRICS = ("cost", "distance", "rating")
SCENARIOS = ("split", "intermittent", "missing", "aligned", "independent")
METHODS = ("first", "legacy", "training", "both")
PREFIX = 8
LENGTH = 36


@dataclass(frozen=True)
class Card:
    seq: int
    features: dict[str, int]
    unprompted: int
    distinguishable: bool
    follows: float


def stream(seed, scenario, target, noise):
    """Generate alternatives first. Only the host can see the latent target."""
    if scenario not in SCENARIOS or target not in METRICS or not 0 <= noise <= 1:
        raise ValueError("Invalid environment")
    # Separate layout draws so all scenarios reuse the same order and behavior draws.
    rng, layout = Random(seed), Random(10_000 + seed)
    cards = []
    for pos in range(LENGTH):
        indices = [0, 1, 2]
        rng.shuffle(indices)
        noisy, jump, follows = rng.random(), rng.choice((1, 2)), rng.random()
        isolated, missing = layout.randrange(3), layout.choice(METRICS)
        winners = indices.copy()
        if (pos < PREFIX and scenario != "independent" or scenario == "aligned"
                or scenario == "intermittent" and pos % 4 == 0):
            winners = [indices[0]] * 3
        elif scenario == "intermittent" and pos % 2:
            winners = [indices[0]] * 3
            winners[isolated] = indices[1]
        items = [dict(id=f"mock-{i}", name=f"示例咖啡店{i}", cost=18 if i == winners[0] else 42+i,
                      distance_m=120 if i == winners[1] else 420+i, rating=4.9 if i == winners[2] else 4.2)
                 for i in range(3)]
        if scenario == "missing" and pos >= PREFIX and pos % 2 == 0:
            for item in items:
                del item["distance_m" if missing == "distance" else missing]
        features = signals("local_life", items, {"category": "cafe"}, "找附近的咖啡店", b"")
        top = features.get("cafe/"+target, 1)
        picked = 1 + (top-1+jump) % 3 if noisy < noise else top
        split = "cafe/"+target in features and len(set(features.values())) > 1
        cards.append(Card(pos+1, features, picked, split, follows))
    return cards


def play(cards, method, target, compliance):
    if method not in METHODS or compliance not in (0, 1):
        raise ValueError("Unsupported observer")
    policy = None if method == "first" else Policy(venue_check=method)
    # Trial selection uses only features and past observations. Actual choices
    # include the effect of a visible hint. The counterfactual stays with the host.
    score = dict(predicted=0, correct=0, conflicting=0, silent=0, followed=0, first_split=0, first_conflict=0,
                 active=0, target=0, wrong=0, retired=0, pending=0, indistinguishable=0)
    for card in cards:
        session = f"session-{card.seq}"
        features = card.features
        guess = predict(policy.active.rules if policy else (), features)[0]
        hint = policy.hint(features) if policy else None
        displayed = hint["index"] if hint else None
        audit = policy.audit(features, session) if policy else None
        picked = displayed if displayed and card.follows < compliance else card.unprompted
        if card.seq > PREFIX:
            score["predicted"] += guess == card.unprompted
            if card.distinguishable and not score["first_split"]:
                score["first_split"] = 1
                score["first_conflict"] = int(displayed is not None and displayed != card.unprompted)
            if displayed is None:
                score["silent"] += 1
            else:
                score["correct" if displayed == card.unprompted else "conflicting"] += 1
                score["followed"] += displayed == picked
        if policy:
            policy.observe(Choice(card.seq, session, features, picked,
                                  policy.trial.token if policy.trial else "", policy.active.seq,
                                  displayed, audit[0] if audit else 0, policy.change_from(features)))
    if policy:
        score["active"] = int(bool(policy.active.rules))
        score["target"] = int("cafe/" + target in policy.active.rules)
        score["wrong"] = int(any(rule != "cafe/" + target for rule in policy.active.rules))
        score["retired"] = sum(v["event"] == "reverted" for v in policy.history)
        score["pending"] = int(policy.trial is not None)
        score["indistinguishable"] = int(bool(policy.indistinguishable or (
            policy.trial and policy.trial.contrasts and policy.trial.contrasts.unresolved)))
    return score


def run(seeds=SEEDS):
    seeds = tuple(seeds)
    if not seeds or len(set(seeds)) != len(seeds):
        raise ValueError("Unique simulation seeds required")
    groups = []
    for scenario, noise, compliance in product(SCENARIOS, (0, .1), (0, 1)):
        totals = {method: Counter() for method in METHODS}
        pairs = {method: Counter(fewer=0, same=0, more=0) for method in METHODS[:-1]}
        by_target = {}
        for metric in METRICS:
            local = {method: Counter() for method in METHODS}
            for seed in seeds:
                cards = stream(seed, scenario, metric, noise)
                outcomes = {m: play(cards, m, metric, compliance) for m in METHODS}
                for method, score in outcomes.items():
                    local[method].update(score)
                    totals[method].update(score)
                    if method != "both":
                        diff = outcomes["both"]["conflicting"] - score["conflicting"]
                        pairs[method]["fewer" if diff < 0 else "more" if diff > 0 else "same"] += 1
            by_target[metric] = {m: [out["correct"], out["conflicting"], out["target"], out["wrong"]]
                                 for m, out in local.items()}
        groups.append(dict(scenario=scenario, noise=noise, compliance=compliance, methods=totals,
                           conflicts_vs=pairs, by_target=by_target))
    return dict(simulated=True, model_calls=0, tool_calls=0, seeds=list(seeds), users=len(seeds)*len(METRICS),
                scored_per_user=LENGTH-PREFIX, by_target_columns=["correct", "conflicting", "target", "wrong"],
                groups=groups)


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
