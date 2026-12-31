"""Offline selection of archived plans for *diagnostic* replay only.

This module has no authority to approve, run or repair a user task. A high
score means an inspection may be informative, not that the model was wrong.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import exp
from random import Random


@dataclass(frozen=True)
class Features:
    model: str
    arm: str
    action: str
    scope: str
    length: int
    cross_list: bool
    negated: bool
    multi: bool

    def contexts(self):
        return ((self.model, self.arm), (self.action, self.scope),
                (self.length, self.cross_list, self.negated, self.multi))


METHODS = ("random", "ordered", "rule", "preflight", "equal", "adaptive")
VIEWS = ("prompt", "operation", "language")


class ReviewBatch:
    """Issue a fixed batch once, then accept exactly that batch's outcomes."""

    def __init__(self, method, *, budget=8, sentinels=2):
        if not 0 < sentinels < budget:
            raise ValueError("Invalid review budget")
        self.method, self.budget, self.sentinels = method, budget, sentinels
        self.pending = {}
        self.batches = 0

    def weights(self):
        raise NotImplementedError

    def predict(self, item):
        raise NotImplementedError

    def _learn(self, results):
        raise NotImplementedError

    def choose(self, items: tuple[Features, ...], rng: Random, *, blocked=None):
        if self.pending or len(items) < self.budget or any(not isinstance(q, Features) for q in items):
            raise ValueError("Need a fresh batch of unlabeled feature records")
        if self.method == "preflight":
            if blocked is None or len(blocked) != len(items) or any(type(b) is not bool for b in blocked):
                raise ValueError("Preflight needs a boolean for every operation")
        elif blocked is not None:
            raise ValueError("Only preflight may inspect the adapter")
        order = list(range(len(items)))
        rng.shuffle(order)
        probe = order[:self.sentinels]
        weights = self.weights()
        guesses = [self.predict(item) for item in items]

        def rank(index):
            item = items[index]
            if self.method == "random":
                return 0
            if self.method == "ordered":
                return -index
            if self.method == "rule":
                return 2 * item.cross_list + item.negated
            if self.method == "preflight":
                return int(blocked[index])
            return sum(w * p for w, p in zip(weights, guesses[index], strict=True))

        tail = sorted(order[self.sentinels:], key=rank, reverse=True)
        chosen = probe + tail[:self.budget - self.sentinels]
        self.pending = {i: (items[i], guesses[i], i in probe) for i in chosen}
        return tuple(chosen)

    def observe(self, results: dict[int, bool | None]):
        """Accept one complete batch. None is an unjudgeable execution, never a label."""
        if (not self.pending or results.keys() != self.pending.keys()
                or any(type(v) is not bool and v is not None for v in results.values())):
            raise ValueError("Mismatched or unissued observations")
        self._learn(results)
        self.pending.clear()
        self.batches += 1


class Reviewer(ReviewBatch):
    """Costed sentinel sampling separates expert selection from active exposure."""

    def __init__(self, method: str, *, budget=8, sentinels=2):
        if method not in (*METHODS, "operation", "recent"):
            raise ValueError("Invalid review design")
        super().__init__(method, budget=budget, sentinels=sentinels)
        self.observations = [defaultdict(lambda: [0, 0]) for _ in VIEWS]
        self.loss = [0.] * len(VIEWS)

    def weights(self):
        if self.method == "operation":
            return (0., 1., 0.)
        if self.method not in ("adaptive", "recent"):
            return tuple(1 / len(VIEWS) for _ in VIEWS)
        # Subtract the minimum to keep exponentials bounded for long replays.
        shift = min(self.loss)
        raw = [exp(-2 * (x - shift)) for x in self.loss]
        return tuple(x / sum(raw) for x in raw)

    def predict(self, item: Features):
        values = []
        for table, key in zip(self.observations, item.contexts(), strict=True):
            problems, known = table.get(key, (0, 0))
            values.append((problems + 1) / (known + 4))  # Beta(1, 3)
        return tuple(values)

    def _learn(self, results):
        if self.method == "recent":
            # Apply the same half-life to every context, even ones not chosen
            # this round. Forgetting in this lab never alters a live safeguard.
            self.loss = [v * .5 for v in self.loss]
            for table in self.observations:
                for counts in table.values():
                    counts[0] *= .5
                    counts[1] *= .5
        for index, (item, forecasts, probe) in self.pending.items():
            outcome = results[index]
            if outcome is None:
                continue
            for view, key in enumerate(item.contexts()):
                if probe:
                    self.loss[view] += (forecasts[view] - int(outcome))**2
                counts = self.observations[view][key]
                counts[0] += int(outcome)
                counts[1] += 1
