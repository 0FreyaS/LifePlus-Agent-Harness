"""Prospective planner rechecks: a review can only cover gaps known at issuance."""
from dataclasses import dataclass, field

from .repairs import Fault


@dataclass
class AuditBook:
    # Private, replayed within one owner's bounded planner journal. Neither the
    # requests nor the associated user or business resource IDs are required.
    open: dict[int, dict[int, Fault]] = field(default_factory=dict)

    def require(self, version: int, seq: int, fault: Fault) -> None:
        self.open.setdefault(version, {})[seq] = fault

    def issue(self, version: int, fault: Fault) -> tuple[int, ...]:
        """Coalesce all known gaps from the exact same context."""
        return tuple(k for k, f in self.open.get(version, {}).items() if f == fault)

    def settle(self, version: int, fault: Fault, issued) -> int:
        """The caller checks the actual version, edit, proof and fresh session."""
        if not isinstance(issued, (tuple, list)) or any(type(i) is not int for i in issued):
            return 0
        active = self.open.get(version, {})
        covered = {seq for seq in issued if active.get(seq) == fault}
        for seq in covered:
            del active[seq]
        if not active:
            self.open.pop(version, None)
        return len(covered)

    def summary(self, versions):
        return [{"version": v, "unresolved": len(self.open[v]), "contexts": len(set(self.open[v].values()))}
                for v in versions if v in self.open]
