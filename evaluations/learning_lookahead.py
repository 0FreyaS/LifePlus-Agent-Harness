"""Compare bounded counterfactual lesson planning with reactive scheduling.

Projections never see teaching, gate or test examples. They assume a future
teacher would endorse one locally grounded edit for a development error.
Only the order of topics can cross from search to independent practice.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
import json
from pathlib import Path
from random import Random

from car_agent.learning.evolution import Episode, EvolvingRepairs, MIN_WINS
from car_agent.learning.repairs import Fault, repair_space
from car_agent.learning.replay import curriculum, fit
from .learning_lab import BATCH, ROUNDS, Sample, evaluation, inspect
from .learning_schedule import Topic, compare, practice

MISSING = frozenset({5, 13})


@dataclass(frozen=True)
class Strategy:
    name: str
    width: int = 0
    recover: bool = False
    defer: bool = False


REACTIVE = Strategy("reactive")
BEAM = Strategy("beam", 8)
ADAPTIVE = Strategy("adaptive", 8, recover=True)
ORIGINAL = (REACTIVE, Strategy("single", 1), BEAM)
RECOVERY = (REACTIVE, BEAM, ADAPTIVE)
DEFERRAL = (REACTIVE, Strategy("staged_reactive", defer=True),
            ADAPTIVE, Strategy("staged_adaptive", 8, recover=True, defer=True))


@dataclass(frozen=True)
class Opportunity:
    topic: Topic
    fault: Fault
    edit: str


def opportunities(dev: list[Sample], tried: set[Topic]) -> dict[Topic, list[Opportunity]]:
    result = defaultdict(list)
    for item in dev:
        if item.kind != "repair" or item.topic in tried:
            continue
        space = repair_space(item.probe.draft)
        if space:
            choices = [edit for edit in space.alternatives
                       if space.supported(edit) and space.grounded(edit, item.probe.request)]
            if len(choices) == 1:
                result[item.topic].append(Opportunity(item.topic, space.fault, choices[0]))
    return dict(result)


@dataclass
class PathState:
    engine: EvolvingRepairs
    topics: tuple[Topic, ...]
    used: int
    covered: int


def _solved(engine: EvolvingRepairs, op: Opportunity) -> bool:
    hit = engine.lookup(op.fault)
    return hit is not None and hit[1].edit == op.edit


def _project(state: PathState, examples: list[Opportunity], budget: int) -> tuple[EvolvingRepairs | None, int]:
    engine = state.engine
    remaining = [op for op in examples if not _solved(engine, op)]
    if not remaining or not engine.can_explore(remaining[0].fault, remaining[0].edit):
        return None, 0
    # Discard these optimistic synthetic episodes, even when their rule passes.
    trial = deepcopy(engine)
    remaining_budget = budget - state.used
    limit = min(remaining_budget, trial.support_required(remaining[0].fault.shape) + MIN_WINS)
    for step in range(1, limit + 1):
        op = remaining[(step - 1) % len(remaining)]
        seq = trial.archive[-1].seq + 1 if trial.archive else 1
        trial.observe(Episode(seq, "projection-" + str(seq), op.fault, op.edit, trial.ticket(op.fault)))
        if _solved(trial, op):
            return trial, step
    return None, limit


def _rank(state: PathState):
    return -state.covered, state.used, len(state.engine.programs), state.topics


def _diverse(states: list[PathState], width: int) -> list[PathState]:
    # Keeping only the cheapest histories can erase delayed opportunities.
    # Reserve paths that spend different numbers of labels, use different
    # amounts of rule capacity, or have different pending transfers.
    ordered = sorted(states, key=_rank)
    buckets, rest = {}, []
    for state in ordered:
        pending = sum(bool(trial.parents) for trial in state.engine.trials.values())
        key = state.used, len(state.engine.programs), pending
        if key in buckets:
            rest.append(state)
        else:
            buckets[key] = state
    return (list(buckets.values()) + rest)[:width]


def plan(engine: EvolvingRepairs, dev: list[Sample], tried: set[Topic], budget: int,
         *, width: int) -> tuple[list[Topic], int]:
    if width not in (1, 8) or not 1 <= budget <= ROUNDS * BATCH:
        raise ValueError("Unbounded search request")
    pool = opportunities(dev, tried)
    objectives = [op for group in pool.values() for op in group]

    def covered(policy):
        return sum(_solved(policy, op) for op in objectives)

    best = PathState(engine, (), 0, covered(engine))
    beam, steps = [best], 0
    for _ in range(min(budget, len(pool))):
        children = {}
        for state in beam:
            if state.used >= budget:
                continue
            for topic, group in pool.items():
                if topic in state.topics:
                    continue
                policy, cost = _project(state, group, budget)
                steps += cost
                if not policy or (not state.topics and cost > BATCH):
                    continue
                child = PathState(policy, state.topics + (topic,), state.used + cost, covered(policy))
                if child.covered <= state.covered:
                    continue
                # Retain diversity of lesson sets instead of filling the beam
                # with permutations of the same topics. This pruning is heuristic.
                key = frozenset(child.topics)
                if key not in children or _rank(child) < _rank(children[key]):
                    children[key] = child
        if not children:
            break
        beam = _diverse(list(children.values()), width)
        best = min(best, beam[0], key=_rank)
    return list(best.topics), steps


def evaluate(seed: int, *, interrupted: bool) -> dict:
    return _evaluate(seed, MISSING if interrupted else frozenset(), ORIGINAL)


def _evaluate(seed: int, missing: frozenset[int], arms: tuple[Strategy, ...]) -> dict:
    start = 100_000 + seed * 10_000
    initial, _ = fit(curriculum(seed + 1))
    dev = evaluation(start)
    gates = [evaluation(start + 100 * (i + 1)) for i in range(ROUNDS)]
    engines, histories = {"grammar_with_scope": None}, {"grammar_with_scope": []}
    for strategy in arms:
        name, width = strategy.name, strategy.width
        agent, history = practice(initial, dev, gates, start + 1000, Random(seed), "reassign",
                                  planner=partial(plan, width=width) if width else None,
                                  missing=missing, recover_on_gap=strategy.recover, defer_neutral=strategy.defer)
        if any(r.session.startswith("projection-") for r in agent.archive):
            raise RuntimeError("A simulated observation entered the measured policy")
        engines[name] = agent
        histories[name] = history
    final = evaluation(start + 2000, final=True)
    ids = [s.probe.key for group in (dev, *gates, final) for s in group]
    ids += [str(start + 1000 + i) for i in range(ROUNDS * BATCH)]
    if len(ids) != len(set(ids)):
        raise ValueError("Split overlap")
    outcomes = {name: inspect(engine, final) for name, engine in engines.items()}
    scores = {}
    for name, values in outcomes.items():
        history = histories[name]
        requested = sum(len(r["topics"]) for r in history)
        scores[name] = {
            "correct": values.count("correct"), "errors": values.count("incorrect") + values.count("unsafe"),
            "protected": values.count("protected"), "requests": requested,
            "labels": requested - sum(r.get("withheld", 0) for r in history),
            "projected_steps": sum(r.get("simulated", 0) for r in history),
            "rejected_batches": sum(not r["accepted"] for r in history),
        }
        if arms != ORIGINAL:
            scores[name]["diagnostics"] = sum(r["scans"] for r in history)
        if arms == DEFERRAL:
            scores[name].update(
                staged=sum(r.get("staged", False) for r in history),
                rechecked=sum("recheck" in r for r in history),
                promoted_after_recheck=sum("recheck" in r and r["accepted"] for r in history),
            )
    if arms == DEFERRAL:
        pairs = (("reactive", "staged_reactive"), ("adaptive", "staged_adaptive"),
                 ("staged_reactive", "staged_adaptive"))
        paired = {new + "_vs_" + old: compare(outcomes[old], outcomes[new]) for old, new in pairs}
        return {"seed": seed, "missing": sorted(missing), "scores": scores,
                "comparisons": paired, "history": histories}
    focus = arms[-1].name
    paired = {arm.name: compare(outcomes[arm.name], outcomes[focus]) for arm in arms[:-1]}
    row = {"seed": seed, "scores": scores, focus + "_against": paired, "history": histories}
    if arms == RECOVERY:
        row["missing"] = sorted(missing)
    return row


def summarize(rows: list[dict], comparison: str = "beam_against") -> dict:
    first = rows[0]
    totals = {name: {k: sum(row["scores"][name][k] for row in rows) for k in metrics}
              for name, metrics in first["scores"].items()}
    comparisons = {}
    for name in first[comparison]:
        values = [row[comparison][name] for row in rows]
        comparisons[name] = {
            "wins": sum(pair["delta"] > 0 for pair in values),
            "ties": sum(pair["delta"] == 0 for pair in values),
            "losses": sum(pair["delta"] < 0 for pair in values),
            "gained": sum(pair["gained"] for pair in values), "lost": sum(pair["lost"] for pair in values),
        }
    return {"totals": totals, comparison: comparisons,
            "correct_by_seed": {name: [row["scores"][name]["correct"] for row in rows] for name in totals},
            "first_order": first}


def experiment(start_seed: int, seeds: int, *, recovery: bool = False, deferral: bool = False) -> dict:
    if not 0 <= start_seed <= 9999 or not 1 <= seeds <= 128:
        raise ValueError("Choose a start seed in 0..9999 and 1..128 orders")
    report = {"scope": "synthetic_practice_lookahead", "model_calls": 0, "tool_calls": 0,
              "start_seed": start_seed, "seeds": seeds}
    orders = range(start_seed, start_seed + seeds)
    if deferral:
        if recovery:
            raise ValueError("Choose a single comparison")
        report["scope"] = "synthetic_deferred_feedback"
        for condition, count in (("complete", 0), ("two_missing", 2), ("four_missing", 4)):
            rows = [_evaluate(n, frozenset(Random(10000 + n).sample(range(1, ROUNDS * BATCH + 1), count)),
                              DEFERRAL) for n in orders]
            report[condition] = summarize(rows, "comparisons")
            report[condition]["slots_by_seed"] = [r["missing"] for r in rows]
        return report
    report["interrupted_slots"] = sorted(MISSING)
    if recovery:
        report["scope"] = "synthetic_feedback_replanning"
        random_gaps = {n: frozenset(Random(10000 + n).sample(range(1, ROUNDS * BATCH + 1), 2))
                       for n in orders}
        report["random_slots_by_seed"] = [sorted(random_gaps[n]) for n in orders]
        for condition, fixed in (("complete", frozenset()), ("interrupted", MISSING), ("random", None)):
            rows = [_evaluate(n, fixed if fixed is not None else random_gaps[n], RECOVERY) for n in orders]
            report[condition] = summarize(rows, "adaptive_against")
        return report
    for interrupted in (False, True):
        rows = [evaluate(n, interrupted=interrupted) for n in range(start_seed, start_seed + seeds)]
        report["interrupted" if interrupted else "complete"] = summarize(rows)
    return report


def snapshot(report: dict) -> dict:
    """Keep only aggregate synthetic metrics for the offline comparison view."""
    if report["scope"] != "synthetic_feedback_replanning":
        raise ValueError("Expected a feedback replanning report")
    final = evaluation(0, final=True)
    repairs = sum(item.kind == "repair" for item in final)
    conditions = {}
    for condition in ("complete", "interrupted", "random"):
        row = report[condition]
        conditions[condition] = {
            "scores": {name: {key: metrics[key] for key in (
                "correct", "errors", "protected", "labels", "requests", "rejected_batches", "projected_steps")}
                       for name, metrics in row["totals"].items()},
            "against": row["adaptive_against"],
        }
    return {"orders": report["seeds"], "repairable": repairs, "controls": len(final) - repairs,
            "slots": ROUNDS * BATCH, "fixed": report["interrupted_slots"], "conditions": conditions}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-seed", type=int, default=0)
    parser.add_argument("--seeds", type=int, default=4)
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--recovery", action="store_true",
                            help="Compare replanning against both baselines with fixed and random gaps")
    comparison.add_argument("--deferral", action="store_true",
                            help="Test a single extra batch of isolated partial progress")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--snapshot", type=Path, help="Write aggregate recovery metrics to a new JSON file")
    args = parser.parse_args(argv)
    if args.snapshot and not args.recovery:
        parser.error("--snapshot requires --recovery")
    report = experiment(args.start_seed, args.seeds, recovery=args.recovery, deferral=args.deferral)
    if args.snapshot:
        with args.snapshot.open("x", encoding="utf-8") as out:
            json.dump(snapshot(report), out, ensure_ascii=False, indent=2)
            out.write("\n")
    result = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            out.write(result + "\n")
    print(result)


if __name__ == "__main__":
    main()
