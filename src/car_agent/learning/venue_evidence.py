"""Identify a venue preference only where the competing metrics can be separated."""
from dataclasses import dataclass, field

from .features import CATEGORIES


def competing_metrics(rule, archive):
    """Limit an independent check to alternatives actually seen with this metric."""
    category, _, key = rule.partition("/")
    if category not in CATEGORIES or key == "together":
        return set()
    possible = {f"{category}/{name}" for name in ("cost", "distance", "rating") if name != key}
    return {other for other in possible if any(rule in c.signals and other in c.signals for c in archive)}


def with_consensus(values: dict[str, int]) -> dict[str, int]:
    """Enrich only complete, host-computed metric triples. Never guess a missing metric."""
    if len(values) != 3:
        return values
    category = next(iter(values)).partition("/")[0]
    if category not in CATEGORIES:
        return values
    indices = [values.get(category + "/" + m) for m in ("distance", "rating", "cost")]
    if not all(type(i) is int and i > 0 for i in indices) or len(set(indices)) != 1:
        return values
    return {**values, category + "/together": indices[0]}


@dataclass
class VenueEvidence:
    """One phase's observed co-winners and explicit separating choices.

    A missing key (including a tie) is never a vote against that metric.
    The client and the model never see the internal feature names.
    """
    together: set[str] = field(default_factory=set)
    separated: set[str] = field(default_factory=set)

    @property
    def unresolved(self):
        return self.together - self.separated

    def observe(self, rule, signals, picked):
        category, _, metric = rule.partition("/")
        if category not in CATEGORIES or metric == "together" or signals.get(rule) != picked:
            return
        for other in ("distance", "rating", "cost"):
            key = f"{category}/{other}"
            if other == metric or key not in signals:
                continue
            if signals[key] == picked:
                self.together.add(key)
            else:
                self.separated.add(key)

    def validation(self):
        """Keep the rival set, never the training witnesses."""
        return VenueEvidence(together=self.together.copy())
