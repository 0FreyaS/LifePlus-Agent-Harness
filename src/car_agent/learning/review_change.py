"""Online mixture over diagnostic contexts and the age of their evidence.

Only rank the next offline review batch. A reset branch starts a fresh Beta
estimate; it cannot edit, erase or authorize any runtime policy.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from math import fsum

from .review import Features, ReviewBatch, VIEWS

HAZARDS = (0., 1/12, 1/3)
GROUPS = (*VIEWS, "all")


@dataclass
class Branch:
    view: int
    hazard: float
    mass: float
    counts: dict = field(default_factory=dict)

    def probability(self, key):
        issues, known = self.counts.get(key, (0, 0))
        return (issues + 1) / (known + 4)

    def update(self, key, outcome, score):
        if score:
            p = self.probability(key)
            self.mass *= p if outcome else 1-p
        issues, known = self.counts.get(key, (0, 0))
        self.counts[key] = (issues + int(outcome), known + 1)


class ChangeReviewer(ReviewBatch):
    """Exact, finite-horizon run-length filter for the twelve-batch study."""
    def __init__(self, hazards=HAZARDS, *, probes_only=False, budget=8, sentinels=2):
        super().__init__("mixture", budget=budget, sentinels=sentinels)
        if (not hazards or len(set(hazards)) != len(hazards)
                or not all(0 <= rate <= 1 for rate in hazards) or budget > 8):
            raise ValueError("Invalid hazard grid or observation budget")
        self.probes_only = probes_only
        self.branches = [Branch(view, h, 1 / (len(GROUPS)*len(hazards)))
                         for view in range(len(GROUPS)) for h in hazards]

    def weights(self):
        return tuple(b.mass for b in self.branches)

    def predict(self, item: Features):
        keys = (*item.contexts(), ())
        return tuple(b.probability(keys[b.view]) for b in self.branches)

    def choose(self, *args, **kwargs):
        if self.batches >= 12:
            raise ValueError("Study horizon exhausted")
        return super().choose(*args, **kwargs)

    def distribution(self):
        return {group: fsum(b.mass for b in self.branches if b.view == view)
                for view, group in enumerate(GROUPS)}

    def _learn(self, results):
        # The joint likelihood is built sequentially, but no choice in this
        # batch can change after the first result is seen.
        for idx, (item, _, sentinel) in self.pending.items():
            if results[idx] is None:
                continue
            keys = (*item.contexts(), ())
            for b in self.branches:
                b.update(keys[b.view], results[idx], sentinel or not self.probes_only)
        total = fsum(self.weights())
        reset = defaultdict(float)
        keep = []
        for b in self.branches:
            posterior = b.mass / total
            reset[b.view, b.hazard] += posterior * b.hazard
            b.mass = posterior * (1 - b.hazard)
            if b.mass:
                keep.append(b)
        # All fresh branches of the same model have the same empty history.
        self.branches = keep + [Branch(v, h, p) for (v, h), p in reset.items() if p]
