"""Bounded synthetic practice with a feedback check after each teacher label.

Compare the same four independent gates as learning_lab. No external models,
tool requests or user journals. Final examples do not exist during practice.
"""
from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
from random import Random

from car_agent.learning.evolution import EvolvingRepairs
from car_agent.learning.replay import curriculum, fit
from .learning_lab import BATCH, ROUNDS, Sample, decision, evaluation, improve, inspect, make, prioritize, teach
from .learning_transfer import forecast

SCHEDULES = ("stop", "reassign", "random_reassign")
Topic = tuple[str, str]
PlanTopics = Callable[[EvolvingRepairs, list[Sample], set[Topic], int], tuple[list[Topic], int]]


@dataclass
class _Pending:
    candidate: EvolvingRepairs
    gate: list[Sample]
    topics: list[Topic]


def practice(initial: EvolvingRepairs, dev: list[Sample], gates: list[list[Sample]], start: int,
             rng: Random, method: str, *, planner: PlanTopics | None = None,
             missing: frozenset[int] = frozenset(),
             recover_on_gap: bool = False, defer_neutral: bool = False) -> tuple[EvolvingRepairs, list[dict]]:
    """The scheduler sees the current error, then one verified answer at a time."""
    if (method not in SCHEDULES or len(gates) > ROUNDS or ((planner or defer_neutral) and method != "reassign")
            or (recover_on_gap and planner is None)):
        raise ValueError("Unknown practice schedule or excessive validation rounds")
    engine = deepcopy(initial)
    pending: _Pending | None = None
    tried, history = set(), []
    for turn, gate in enumerate(gates):
        working = pending.candidate if pending else engine
        # A planner can only choose topics. Discard its hypothetical state.
        plan, simulated = (planner(deepcopy(working), dev, tried.copy(), (len(gates) - turn) * BATCH)
                           if planner else ([], 0))
        queue = iter(plan)
        candidate = deepcopy(working)
        topics, recovered = [], set()
        target, scans, withheld = None, 0, 0
        for slot in range(BATCH):
            if target is None:
                target = next(queue, None)
            if target is None:
                ranked = prioritize(candidate, dev, tried | recovered)
                scans += 1
                if not ranked:
                    break
                choice = rng.choice(ranked) if method == "random_reassign" else ranked[0]
                target = choice["topic"]
            # Slots remain aligned with the fixed schedule even after an early break.
            topics.append(target)
            position = turn * BATCH + slot
            if position + 1 in missing:
                withheld += 1
                # This batch needs a new verified repair to survive. When its
                # optimistic schedule slips, re-rank from the observed state.
                # Never reclaim the slot, predict the next gap or erase evidence.
                if recover_on_gap and not recovered:
                    target, queue = None, iter(())
                continue
            example = make(start + position, *target)
            teach(candidate, [example])
            # A deployed rule would already act on this input. This check does
            # not count as a new win or look at any validation labels.
            if forecast(example.draft, example.request, candidate) is not None:
                recovered.add(target)
                target = None
                if method == "stop":
                    break
        if not topics:
            if history:
                history[-1]["scans"] += scans
                if planner:
                    history[-1]["simulated"] += simulated
            break
        result = decision(inspect(engine, gate), inspect(candidate, gate))
        if defer_neutral:
            # One extra batch, never a chained extension. The previous gate
            # can veto an update but cannot supply labels or justify promotion.
            if pending:
                check = decision(inspect(engine, pending.gate), inspect(candidate, pending.gate))
                if check["lost"] or check["errors"]:
                    result["accepted"] = False
                result["recheck"] = {k: check[k] for k in ("lost", "errors")}
            result["staged"] = bool(
                not pending and gate and turn + 1 < len(gates) and len(topics) > withheld
                and not (result["gained"] or result["lost"] or result["errors"])
                and candidate.programs == engine.programs)
        history.append({"round": turn + 1, "topics": topics, "scans": scans, **result})
        if planner or missing or defer_neutral:
            history[-1].update(simulated=simulated, withheld=withheld)
        if result.get("staged"):
            pending = _Pending(candidate, gate, topics)
            continue
        if result["accepted"]:
            engine = candidate
        elif pending:
            tried.update(pending.topics)
        pending = None
        # When a whole copy is discarded, don't repeat the same failed batch.
        # A partially trained topic in an accepted batch can earn new evidence.
        if method == "stop" or not result["accepted"]:
            tried.update(topics)
    return engine, history


def compare(left: list[str], right: list[str]) -> dict:
    pairs = list(zip(left, right, strict=True))
    gained = sum(a != "correct" and b == "correct" for a, b in pairs)
    lost = sum(a == "correct" and b != "correct" for a, b in pairs)
    return {"gained": gained, "lost": lost, "delta": gained - lost}


def run(seed: int) -> dict:
    start = 100_000 + 10_000 * seed
    initial, _ = fit(curriculum(seed + 1))
    dev = evaluation(start)
    gates = [evaluation(start + 100 * (n + 1)) for n in range(ROUNDS)]
    first = start + 1000
    fixed, fixed_history, traces = improve(initial, dev, gates, first, Random(seed), method="diagnosed")
    engines = {"fixed": fixed, "grammar_with_scope": None}
    histories = {"fixed": fixed_history}
    costs = {"fixed": (len(traces), len(fixed_history)), "grammar_with_scope": (0, 0)}
    for method in SCHEDULES:
        engine, history = practice(initial, dev, gates, first, Random(seed), method)
        engines[method], histories[method] = engine, history
        costs[method] = (sum(len(row["topics"]) for row in history), sum(row["scans"] for row in history))

    final = evaluation(start + 2000, final=True)
    previous = {s.probe.key for group in [dev, *gates] for s in group}
    previous.update(str(first + i) for i in range(ROUNDS * BATCH))
    if any(s.probe.key in previous for s in final):
        raise ValueError("Practice or validation tasks leaked into the final test")
    outcomes = {name: inspect(engine, final) for name, engine in engines.items()}
    scores = {name: {"correct": values.count("correct"), "protected": values.count("protected"),
                     "errors": values.count("unsafe") + values.count("incorrect"),
                     "labels": costs[name][0], "diagnostics": costs[name][1]}
              for name, values in outcomes.items()}
    paired = {new + "_vs_" + old: compare(outcomes[old], outcomes[new]) for old, new in (
        ("fixed", "stop"), ("fixed", "reassign"), ("random_reassign", "reassign"))}
    changes = [{"id": sample.probe.key, "topic": sample.topic, "fixed": before, "reassign": after}
               for sample, before, after in zip(final, outcomes["fixed"], outcomes["reassign"], strict=True)
               if (before == "correct") != (after == "correct")]
    return {"seed": seed, "scores": scores, "paired": paired, "changes": changes,
            "held_out": dict(Counter(s.kind for s in final)), "history": histories}


def experiment(start_seed: int, seeds: int) -> dict:
    if not 0 <= start_seed <= 9999 or not 1 <= seeds <= 128:
        raise ValueError("Choose a start seed in 0..9999 and 1..128 orders")
    results = [run(seed) for seed in range(start_seed, start_seed + seeds)]
    first = results[0]
    totals, contrasts = {}, {}
    for method in first["scores"]:
        values = [r["scores"][method] for r in results]
        totals[method] = {key: sum(x[key] for x in values) for key in values[0]}
    for key in first["paired"]:
        values = [r["paired"][key] for r in results]
        contrasts[key] = {"wins": sum(x["delta"] > 0 for x in values),
                          "ties": sum(x["delta"] == 0 for x in values),
                          "losses": sum(x["delta"] < 0 for x in values),
                          "gained": sum(x["gained"] for x in values),
                          "lost": sum(x["lost"] for x in values)}
    return {"scope": "synthetic_practice_budget", "model_calls": 0, "tool_calls": 0,
            "start_seed": start_seed, "seeds": seeds, "max_labels_per_order": ROUNDS * BATCH,
            "totals": totals, "comparisons": contrasts, "first_seed": first,
            "series": {m: {metric: [r["scores"][m][metric] for r in results]
                           for metric in ("correct", "labels")} for m in totals},
            "changes_by_order": {pair: {metric: [r["paired"][pair][metric] for r in results]
                                        for metric in ("gained", "lost")} for pair in contrasts}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-seed", type=int, default=0)
    parser.add_argument("--seeds", type=int, default=8)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    result = json.dumps(experiment(args.start_seed, args.seeds), ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            out.write(result + "\n")
    print(result)


if __name__ == "__main__":
    main()
