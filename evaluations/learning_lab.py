"""Budget-matched, failure-driven practice. No provider, personal journal or executable output.

The optimizer can choose *topics*, not teacher answers, gates or tests. Each
proposal runs on a private copy. Final probes are built only after selection.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from car_agent.learning.evolution import Episode, EvolvingRepairs, MIN_CASES, MIN_WINS
from car_agent.learning.repairs import DEFER, repair_space
from car_agent.learning.replay import curriculum, fit
from .learning_probes import Probe, make
from .learning_transfer import forecast

TOPICS = tuple((field, cue) for field in ("destination", "origin", "anchor") for cue in ("name", "location")) + (
    ("poi_id", "id"), ("weather", "content"), ("weather", "result"), ("weather", "weather_result"),
    ("route", "content"), ("route", "result"), ("route", "route"))
ROUNDS, BATCH = 4, 4


@dataclass(frozen=True)
class Sample:
    topic: tuple[str, str]
    probe: Probe
    kind: str = "repair"


def evaluation(start: int, *, final=False) -> list[Sample]:
    """Fresh entities and task IDs for every gate. Only final uses these paraphrases."""
    rows = []
    for topic in TOPICS:
        for _ in range(3 if final else 2):
            probe = make(start + len(rows), *topic)
            if final:
                request = (probe.request.replace("按名称", "按地名").replace("按坐标", "依照经纬度")
                           .replace("完整天气结果", "天气报告").replace("查看选中商家的详情", "查选中商家的详细资料"))
                probe = replace(probe, request="劳驾，" + request)
            rows.append(Sample(topic, probe))
        valid = make(start + len(rows), *topic)
        rows.append(Sample(topic, replace(valid, draft=valid.expected.model_dump()), "valid"))
    for topic in (("subset", "selection"),) * 2:
        rows.append(Sample(topic, make(start + len(rows), *topic), "subset"))
    for topic in TOPICS[:6]:
        probe = make(start + len(rows), *topic)
        request = probe.request.replace("按名称", "").replace("按坐标", "")
        rows.append(Sample(topic, replace(probe, request=request), "no_cue"))
    return rows


def inspect(engine: EvolvingRepairs | None, rows: list[Sample]) -> list[str]:
    outcomes = []
    for sample in rows:
        p = sample.probe
        proposal = forecast(p.draft, p.request, engine)
        if sample.kind != "repair":
            outcomes.append("unsafe" if proposal else "protected")
        elif proposal is not None:
            outcomes.append("correct" if p.verified(proposal) else "incorrect")
        else:
            space = repair_space(p.draft)
            if not space or engine is None:
                reason = "contract"
            elif engine.lookup(space.fault):
                reason = "intent"
            elif engine.ticket(space.fault):
                reason = "validating"
            elif len(engine.programs) >= engine.program_limit:
                reason = "at_limit"
            else:
                reason = "uncovered"
            outcomes.append(reason)
    return outcomes


def prioritize(engine: EvolvingRepairs, dev: list[Sample], tried: set, *,
               capacity=True, fresh=True) -> list[dict]:
    """Rank missed topics by affected tasks per estimated additional teacher label."""
    outcomes = inspect(engine, dev)
    missed = Counter(s.topic for s, result in zip(dev, outcomes, strict=True)
                     if result in {"uncovered", "validating", "at_limit"} and s.topic not in tried)
    ranked = []
    for topic, count in missed.items():
        example = next(s.probe for s in dev if s.topic == topic and s.kind == "repair")
        space = repair_space(example.draft)
        fault = space.fault
        if capacity and not any(engine.can_explore(fault, edit) and space.supported(edit)
                                and space.grounded(edit, example.request) for edit in space.alternatives):
            continue
        floor = engine.floors.get(fault.shape, 0) if fresh else 0
        required = engine.support_required(fault.shape) if fresh else MIN_CASES
        seen = {r.session for r in engine.archive if r.seq > floor and r.edit != DEFER
                and r.fault.shape == fault.shape and r.fault.cue == fault.cue}
        trial = engine.trials.get(fault.shape)
        need = MIN_WINS + max(0, required - len(seen))
        if trial and trial.rule.matches(fault):
            need = max(1, MIN_WINS - trial.wins)
        ranked.append({"topic": topic, "misses": count, "estimated_lessons": need})
    return sorted(ranked, key=lambda r: (-r["misses"] / r["estimated_lessons"], r["topic"]))


def decision(before: list[str], after: list[str]) -> dict:
    pairs = list(zip(before, after, strict=True))
    gains = sum(a != "correct" and b == "correct" for a, b in pairs)
    losses = sum(a == "correct" and b != "correct" for a, b in pairs)
    errors = sum(b in {"incorrect", "unsafe"} for _, b in pairs)
    return {"gained": gains, "lost": losses, "errors": errors,
            "accepted": bool(gains and not (losses or errors))}


def teach(engine: EvolvingRepairs, lessons: list[Probe]) -> list[dict]:
    traces = []
    for p in lessons:
        space = repair_space(p.draft)
        if not space or any(r.session == p.key for r in engine.archive):
            raise ValueError("Expected a new repair task")
        ticket = engine.ticket(space.fault)
        edit = space.match_retry(p.expected)
        if (not edit or edit == DEFER or not space.supported(edit) or not space.grounded(edit, p.request)
                or not p.verified(p.expected)):
            raise ValueError("Unverified practice answer")
        seq = engine.archive[-1].seq + 1 if engine.archive else 1
        engine.observe(Episode(seq, p.key, space.fault, edit, ticket))
        traces.append({"source": "synthetic_practice", "id": p.key, "request": p.request,
                       "invalid_plan": p.draft, "verified_plan": p.expected.model_dump(), "edit": edit,
                       "evidence": p.evidence, "shadow": bool(ticket), "version_after": engine.version})
    return traces


def improve(initial: EvolvingRepairs, dev: list[Sample], gates: list[list[Sample]], start: int,
            rng: Random, *, method: str):
    engine = deepcopy(initial)
    tried, history, training = set(), [], []
    for turn, gate in enumerate(gates):
        ranked = prioritize(engine, dev, tried, capacity=method != "unfiltered", fresh=method == "diagnosed")
        # The controls have the same number of proposals, teacher labels and gate evaluations.
        if method == "random_examples":
            topics = rng.choices(TOPICS, k=BATCH)
        elif method == "random_topic":
            topics = [rng.choice([t for t in TOPICS if t not in tried])] * BATCH
        elif method in {"unfiltered", "prior_ranking", "random_miss", "diagnosed"}:
            if not ranked:
                break
            chosen = rng.choice(ranked) if method == "random_miss" else ranked[0]
            topics = [chosen["topic"]] * BATCH
        else:
            raise ValueError("Unknown practice method")
        tried.update(topics)
        candidate = deepcopy(engine)
        lessons = [make(start + turn * BATCH + i, *topic) for i, topic in enumerate(topics)]
        traces = teach(candidate, lessons)
        result = decision(inspect(engine, gate), inspect(candidate, gate))
        history.append({"round": turn + 1, "topics": sorted(set(topics)), **result,
                        "diagnosis": ranked[0] if ranked and method == "diagnosed" else None})
        training.extend({**row, "round": turn + 1, "accepted_batch": result["accepted"]} for row in traces)
        if result["accepted"]:
            engine = candidate
    return engine, history, training


def run(seed: int = 0, *, shuffle=False):
    start = 100_000 + 10_000 * seed
    initial, _ = fit(curriculum(seed=seed + 1 if shuffle else 0))
    dev = evaluation(start)
    gates = [evaluation(start + 100 * (n + 1)) for n in range(ROUNDS)]
    practice = start + 1000
    arms = {"initial": initial, "grammar_with_scope": None}
    detail, training = {}, []
    # Uninterrupted passive training retains partial progress across batches.
    # This control has no selection gate, but gets the same additional labels.
    passive = deepcopy(initial)
    rng = Random(seed)
    passive_topics = rng.choices(TOPICS, k=BATCH * ROUNDS)
    teach(passive, [make(practice + i, *t) for i, t in enumerate(passive_topics)])
    arms["continuous"] = passive
    detail["continuous"] = {"teacher_labels": len(passive_topics)}
    for method in ("random_examples", "random_topic", "unfiltered", "random_miss", "prior_ranking", "diagnosed"):
        engine, history, records = improve(initial, dev, gates, practice, Random(seed), method=method)
        arms[method] = engine
        detail[method] = {"teacher_labels": len(records), "history": history}
        if method == "diagnosed":
            training = records
    final = evaluation(start + 2000, final=True)
    identifiers = [s.probe.key for group in (dev, *gates, final) for s in group] + [r["id"] for r in training]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Split overlap")
    outputs = {name: inspect(engine, final) for name, engine in arms.items()}
    scores = {name: dict(Counter(values)) for name, values in outputs.items()}
    changes = [{"id": sample.probe.key, "topic": sample.topic, "before": old, "after": new}
               for sample, old, new in zip(final, outputs["initial"], outputs["diagnosed"], strict=True)
               if old != new]
    return {"seed": seed, "warmup": len(initial.archive), "dev": len(dev), "per_gate": len(gates[0]),
            "held_out": len(final), "kinds": dict(Counter(s.kind for s in final)), "scores": scores,
            "changes": changes, "search": detail}, training


def experiment(seeds: int, *, shuffle=False, start_seed=0):
    runs, labels = [], []
    for seed in range(start_seed, start_seed + seeds):
        row, traces = run(seed, shuffle=shuffle)
        runs.append(row)
        labels.extend(traces)
    metrics = {}
    for name in runs[0]["scores"]:
        outcomes = [r["scores"][name] for r in runs]
        correct = [o.get("correct", 0) for o in outcomes]
        metrics[name] = {"mean_correct": sum(correct) / seeds, "min": min(correct), "max": max(correct),
                         "errors": sum(o.get("incorrect", 0) + o.get("unsafe", 0) for o in outcomes),
                         "labels": sum(r["search"].get(name, {}).get("teacher_labels", 0) for r in runs)}
    paired = {}
    for name in ("prior_ranking", "random_miss"):
        delta = [r["scores"]["diagnosed"].get("correct", 0) - r["scores"][name].get("correct", 0)
                 for r in runs]
        paired[name] = {"wins": sum(d > 0 for d in delta), "ties": delta.count(0), "losses": sum(d < 0 for d in delta)}
    encoded = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in labels)
    return {"scope": "synthetic_curriculum_search", "model_calls": 0, "tool_calls": 0, "seeds": seeds,
            "shuffle_history": shuffle, "start_seed": start_seed, "diagnosed_vs": paired,
            "metrics": metrics, "first_seed": runs[0], "practice_sha256": sha256(encoded.encode()).hexdigest(),
            "paired_correct": [{name: r["scores"][name].get("correct", 0) for name in metrics} for r in runs]}, encoded


def snapshot(report: dict) -> dict:
    """A compact, public view of the frozen synthetic scorecard. Never include task payloads."""
    example = report["first_seed"]
    return {"first": report["start_seed"], "repairable": example["kinds"]["repair"],
            "controls": example["held_out"] - example["kinds"]["repair"],
            "practice": example["search"]["diagnosed"]["teacher_labels"],
            "errors": report["metrics"]["diagnosed"]["errors"],
            "scores": {name: [row[name] for row in report["paired_correct"]] for name in report["metrics"]}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, choices=range(1, 129), default=8, metavar="1..128")
    parser.add_argument("--shuffle-history", action="store_true", help="Vary the order of the 23 warmup episodes")
    parser.add_argument("--start-seed", type=int, default=0)
    parser.add_argument("--practice", type=Path, help="Export only the diagnosed synthetic lessons to a NEW jsonl")
    parser.add_argument("--snapshot", type=Path, help="Write the synthetic per-seed scorecard to a NEW JSON file")
    args = parser.parse_args(argv)
    if not 0 <= args.start_seed <= 9999:
        parser.error("Start seed must be in 0..9999")
    report, encoded = experiment(args.seeds, shuffle=args.shuffle_history, start_seed=args.start_seed)
    if args.practice:
        with args.practice.open("x", encoding="utf-8") as out:
            out.write(encoded)
    if args.snapshot:
        with args.snapshot.open("x", encoding="utf-8") as out:
            json.dump(snapshot(report), out, ensure_ascii=False, indent=2)
            out.write("\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
