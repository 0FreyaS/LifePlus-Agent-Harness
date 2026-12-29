"""Paired CPU-path benchmark of a 128-row planner replay, excluding storage and inference."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from math import ceil
import platform
from time import perf_counter_ns

from car_agent.learning.evolution import Episode, EvolvingRepairs
from car_agent.learning.journal import MAX_HISTORY
from .learning_probes import TrialGroup, probes


class Exhaustive(EvolvingRepairs):
    """Control: perform the original scan even for fully covered shapes."""
    def _propose(self, seq, shape):
        self.unresolved.add(shape)
        super()._propose(seq, shape)


def history(mixed: bool):
    source = TrialGroup()
    for phase, sample in probes(0):
        if phase == "fit":
            source.observe(sample, True)
    pool = source.policies["packed"].archive
    if not mixed:
        pool = pool[:1]
    replay, rows = Exhaustive(), []
    for i in range(MAX_HISTORY):
        example = pool[i % len(pool)]
        row = Episode(i + 1, str(i), example.fault, example.edit, replay.ticket(example.fault))
        replay.observe(row)
        rows.append(row)
    return rows


def check(rows: list[Episode]) -> None:
    original, fast = Exhaustive(), EvolvingRepairs()
    for row in rows:
        for engine in (original, fast):
            engine.observe(row)
        if (original.summary() != fast.summary() or original.trials != fast.trials
                or original.anchors != fast.anchors or original.floors != fast.floors):
            raise ValueError("Replay diverged")


def benchmark(repeats: int):
    result = {"scope": "in_memory_policy_rebuild_only", "python": platform.python_version(),
              "platform": platform.system(), "architecture": platform.machine(),
              "rows": MAX_HISTORY, "repeats_per_arm": repeats, "milliseconds": {}}
    for mixed in (False, True):
        cases = history(mixed)
        check(cases)
        frozen = deepcopy(cases)
        arms = [("rescan", Exhaustive), ("skip_covered", EvolvingRepairs)]
        times = {name: [] for name, _ in arms}
        for i in range(repeats + 4):
            for name, factory in arms[::1 if i % 2 else -1]:
                start = perf_counter_ns()
                engine = factory()
                for row in cases:
                    engine.observe(row)
                elapsed = perf_counter_ns() - start
                if i >= 4:
                    times[name].append(elapsed)
        if cases != frozen:
            raise ValueError("Rebuild changed inputs")
        result["milliseconds"]["mixed" if mixed else "repeated"] = {
            name: {f"p{p}": round(sorted(values)[ceil(len(values) * p / 100) - 1] / 1e6, 4)
                   for p in (50, 95)} for name, values in times.items()}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 10000:
        parser.error("Choose 1 to 10000 repeats")
    print(json.dumps(benchmark(args.repeats), indent=2))
