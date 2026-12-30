"""Pairwise credit with a separate safety decision. No model or database access."""
from dataclasses import dataclass
from enum import Enum


class Verdict(Enum):
    PASS = "pass"
    FAIL = "fail"
    UNCERTAIN = "uncertain"
    EXECUTION = "execution"


@dataclass(frozen=True)
class Delta:
    gained: int = 0
    lost: int = 0
    unresolved_success: int = 0
    newly_confirmed: int = 0
    comparable: int = 0
    uncertain: int = 0
    execution: int = 0

    @property
    def credit(self):
        return self.gained - 3 * self.lost

    @property
    def veto(self):
        return bool(self.lost or self.unresolved_success)

    def as_dict(self):
        return {**vars(self), "credit": self.credit, "veto": self.veto}


def compare(parent, candidate):
    """Use matched decisions. Unknown is neither a win nor an established loss.

    Losing evidence for a prior success blocks promotion even without assigning
    blame. Execution errors take precedence over semantic uncertainty in counts.
    """
    if not parent or parent.keys() != candidate.keys():
        raise ValueError("Expected nonempty paired evidence")
    gained = lost = gap = recovered = comparable = ambiguous = execution = 0
    for key, old in parent.items():
        new = candidate[key]
        if not isinstance(old, Verdict) or not isinstance(new, Verdict):
            raise ValueError("Missing or invalid feedback cannot be imputed")
        if Verdict.EXECUTION in (old, new):
            execution += 1
        elif Verdict.UNCERTAIN in (old, new):
            ambiguous += 1
        else:
            comparable += 1
            gained += old is Verdict.FAIL and new is Verdict.PASS
            lost += old is Verdict.PASS and new is Verdict.FAIL
            continue
        gap += old is Verdict.PASS
        recovered += new is Verdict.PASS
    return Delta(gained, lost, gap, recovered, comparable, ambiguous, execution)
