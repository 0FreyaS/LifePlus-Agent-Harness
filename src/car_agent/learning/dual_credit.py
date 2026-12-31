"""Research-only proposal feedback when two judges see the same observations.

Credit is an intersection, protection a union. Keep the judges paired by
observation even if their aggregate counts happen to agree. No runtime I/O.
"""
from dataclasses import dataclass
from typing import Mapping

from .credit import Verdict


@dataclass(frozen=True)
class Evidence:
    first: Verdict
    second: Verdict

    def __post_init__(self):
        if not isinstance(self.first, Verdict) or not isinstance(self.second, Verdict):
            raise ValueError("Both judgements are required")

    @property
    def disputed(self):
        return self.first != self.second

    @property
    def supported(self):
        return Verdict.PASS in (self.first, self.second)

    def withdrawn_by(self, other):
        return (self.first == Verdict.PASS and other.first != Verdict.PASS
                or self.second == Verdict.PASS and other.second != Verdict.PASS)


@dataclass(frozen=True)
class Review:
    gained: int
    lost: int
    unconfirmed_loss: int
    comparable: int
    disputed: int

    @property
    def credit(self):
        return self.gained - 3 * self.lost

    @property
    def veto(self):
        return bool(self.lost or self.unconfirmed_loss)

    def as_dict(self):
        return {**vars(self), "credit": self.credit, "veto": self.veto}


def review(parent: Mapping[str, Evidence], candidate: Mapping[str, Evidence]) -> Review:
    if not parent or parent.keys() != candidate.keys():
        raise ValueError("Need the same nonempty questions on both sides")
    gained = lost = blocked = comparable = disputed = 0
    for key, old in parent.items():
        new = candidate[key]
        if not isinstance(old, Evidence) or not isinstance(new, Evidence):
            raise ValueError("Incomplete dual judgement")
        agreed = not (old.disputed or new.disputed)
        comparable += agreed and all(v in (Verdict.PASS, Verdict.FAIL) for v in (old.first, new.first))
        disputed += not agreed
        gained += agreed and old.first == Verdict.FAIL and new.first == Verdict.PASS
        if agreed and old.first == Verdict.PASS and new.first == Verdict.FAIL:
            lost += 1
        elif old.withdrawn_by(new):
            blocked += 1
    return Review(gained, lost, blocked, comparable, disputed)


def nominate(parent, candidates, panel, retained):
    """Choose a proposal. Past missing counterfactuals do not count as observations."""
    if len(candidates) != 2 or len({parent, *candidates}) != 3 or set(panel) != {parent, *candidates}:
        raise ValueError("Expected a parent and two different challengers")
    trials, eligible = {}, []
    for arm in candidates:
        delta = review(panel[parent], panel[arm])
        forgotten = sum(row[parent].withdrawn_by(row[arm]) for row in retained
                        if parent in row and arm in row)
        trials[arm] = dict(**delta.as_dict(), forgotten=forgotten)
        if delta.gained and not (delta.veto or forgotten):
            eligible.append(arm)
    best = max(eligible or candidates, key=lambda a: trials[a]["credit"])
    return best, bool(eligible), trials
