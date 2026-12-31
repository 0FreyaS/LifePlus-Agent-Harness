"""Identify a venue preference only where the competing metrics can be separated."""
from dataclasses import dataclass, field

from .features import CATEGORIES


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
        if category not in CATEGORIES or signals.get(rule) != picked:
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
