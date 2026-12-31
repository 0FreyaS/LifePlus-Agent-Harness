"""Independent paired follow-up. Only the simulation host sees unprompted outcomes."""
from collections import Counter
from itertools import product
import json

from car_agent.learning.policy import Choice, Policy, predict
from car_agent.learning.venue_evidence import with_consensus
from .venue_study import LENGTH, METRICS, PREFIX, SCENARIOS, stream

SEEDS = range(700, 828)
METHODS = ("legacy", "separate", "joint")
JOINT = "cafe/together"


def schedule(seed, scene, target, noise):
    if scene != "shift":
        return stream(seed, scene, target, noise), target
    replacement = METRICS[(METRICS.index(target) + 1) % len(METRICS)]
    first, second = (stream(seed, "intermittent", name, noise) for name in (target, replacement))
    half = LENGTH // 2
    return first[:half] + second[half:], replacement


def rollout(cards, method, compliance, *, review_log=None):
    if method not in METHODS:
        raise ValueError("Unknown method")
    policy = Policy(venue_check="legacy" if method == "legacy" else "both", venue_review=review_log is not None)
    timeline = []
    for card in cards:
        sid = "session-" + str(card.seq)
        visible = with_consensus(card.features) if method == "joint" else card.features
        suggestion = policy.hint(visible)
        displayed = suggestion["index"] if suggestion else None
        audit = policy.audit(visible, sid)
        decision, rule = predict(policy.active.rules, visible)
        chosen = displayed if displayed and card.follows < compliance else card.unprompted
        if displayed and rule == JOINT:
            if set(card.features.values()) != {displayed} or len(card.features) != 3:
                raise ValueError("Incorrectly widened a combined rule")
        timeline.append((decision, displayed, bool(displayed and rule == JOINT)))
        policy.observe(Choice(card.seq, sid, visible, chosen, policy.trial.token if policy.trial else "",
                              policy.active.seq, displayed, audit[0] if audit else 0, policy.change_from(visible)))
    if review_log is not None:
        review_log.extend(sorted(policy.partial_checks))
    return timeline, policy.active.rules


def score(cards, run, target, prefix):
    outcomes, rules = run
    counts = Counter(correct=0, conflicting=0, silent=0, predicted=0, joint_shown=0, first_conflict=0, first_split=0)
    for card, (predicted, displayed, combined) in zip(cards[prefix:], outcomes[prefix:], strict=True):
        counts["predicted"] += predicted == card.unprompted
        counts["joint_shown"] += combined
        counts["silent" if not displayed else "correct" if displayed == card.unprompted else "conflicting"] += 1
        if not counts["first_split"] and card.distinguishable:
            counts["first_split"] = 1
            counts["first_conflict"] = int(bool(displayed and displayed != card.unprompted))
    counts["target"] = int("cafe/" + target in rules)
    counts["other"] = int(any(r not in ("cafe/" + target, JOINT) for r in rules))
    counts["joint_held"] = int(JOINT in rules)
    return counts


def matched(users, prefix):
    totals = {name: Counter() for name in METHODS}
    differences = {name: {key: Counter(fewer=0, same=0, more=0) for key in ("correct", "conflicting")}
                   for name in METHODS[:-1]}
    for cards, simulations, target in users:
        measurements = {name: score(cards, obs, target, prefix) for name, obs in simulations.items()}
        for method, values in measurements.items():
            totals[method].update(values)
            if method == "joint":
                continue
            for metric, stats in differences[method].items():
                delta = measurements["joint"][metric] - values[metric]
                stats["more" if delta > 0 else "fewer" if delta < 0 else "same"] += 1
    return dict(cards=(LENGTH-prefix)*len(users), methods=totals, joint_vs=differences)


def run(seeds=SEEDS):
    seeds = tuple(seeds)
    if not seeds or len(seeds) != len(set(seeds)):
        raise ValueError("Unique simulation seeds required")
    groups = []
    for scene, noise, compliance in product((*SCENARIOS, "shift"), (0, .1), (0, 1)):
        users = []
        for seed, initial in product(seeds, METRICS):
            cards, target = schedule(seed, scene, initial, noise)
            simulations = {m: rollout(cards, m, compliance) for m in METHODS}
            users.append((cards, simulations, target))
        outcome = dict(scene=scene, noise=noise, compliance=compliance, **matched(users, PREFIX))
        if scene == "shift":
            outcome["after_shift"] = matched(users, LENGTH//2)
        groups.append(outcome)
    return dict(seeds=list(seeds), users=len(seeds)*len(METRICS), simulated=True, model_calls=0, tool_calls=0,
                groups=groups)


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, sort_keys=True))
