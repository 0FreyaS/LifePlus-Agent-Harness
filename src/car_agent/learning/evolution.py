"""Verifier-grounded, two-level evolution of planner repairs.

The executor accumulates guarded binding edits. The optimizer learns *how
broadly* to propose the next edit from the shadow performance of competing
guards. The grammar, admission criteria and execution verifier never evolve.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256

from .repairs import DEFER, EDITS, Fault

GUARDS = ("shape", "cue", "source", "source_cue")
MIN_CASES = 2
MIN_WINS = 2
MAX_PROBES = 12
MAX_SKILLS = 8


@dataclass(frozen=True)
class Rule:
    shape: str
    edit: str
    guard: str
    source: str = ""
    cue: str = ""

    @classmethod
    def induce(cls, fault: Fault, edit: str, guard: str) -> Rule:
        return cls(fault.shape, edit, guard, fault.source if "source" in guard else "",
                   fault.cue if "cue" in guard else "")

    def matches(self, fault: Fault) -> bool:
        return (self.shape == fault.shape and (not self.source or self.source == fault.source)
                and (not self.cue or self.cue == fault.cue))

    def describe(self) -> dict:
        return {"shape": self.shape, "edit": self.edit, "effect": EDITS[self.edit],
                "guard": self.guard, "source": self.source, "cue": self.cue}


@dataclass(frozen=True)
class Episode:
    seq: int
    session: str
    fault: Fault
    edit: str
    ticket: str = ""


@dataclass
class Trial:
    rule: Rule
    alternatives: tuple[Rule, ...]
    ticket: str
    support: int
    excluded: set[str]
    wins: int = 0
    probes: int = 0


@dataclass
class EvolvingRepairs:
    """Reproducible fold over evidence. Only independent model retries supply positive labels."""
    adaptive: bool = True
    skills: list[tuple[int, Rule]] = field(default_factory=list)
    archive: list[Episode] = field(default_factory=list)
    trials: dict[str, Trial] = field(default_factory=dict)
    credit: dict[str, int] = field(default_factory=lambda: dict.fromkeys(GUARDS, 0))
    changes: list[dict] = field(default_factory=list)
    # After retirement only independent new support can reintroduce that shape.
    floors: dict[str, int] = field(default_factory=dict)

    @property
    def version(self) -> int:
        return self.skills[-1][0] if self.skills else 0

    def lookup(self, fault: Fault) -> tuple[int, Rule] | None:
        return next((item for item in self.skills if item[1].matches(fault)), None)

    def ticket(self, fault: Fault) -> str:
        trial = self.trials.get(fault.shape)
        return trial.ticket if trial else ""

    def _score(self, rule: Rule, delta: int):
        if self.adaptive:
            self.credit[rule.guard] = min(12, max(-12, self.credit[rule.guard] + delta))

    def _log(self, seq: int, event: str, rule: Rule, **info):
        self.changes.append({"seq": seq, "event": event, "version": self.version,
                             **rule.describe(), **info})

    def retire(self, seq: int, skill: int, reason: str) -> bool:
        """Remove a version and any descendants evaluated against it."""
        if not skill or not any(identifier == skill for identifier, _ in self.skills):
            return False
        self.trials.clear()
        while self.skills:
            previous, rule = self.skills.pop()
            self.floors[rule.shape] = seq
            if previous == skill:
                self._score(rule, -3)
            self._log(seq, "retired", rule, previous=previous,
                      reason=reason if previous == skill else "dependent_version")
            if previous == skill:
                return True
        return False

    def observe(self, row: Episode) -> None:
        if ((row.edit not in EDITS and row.edit != DEFER) or not row.session
                or (self.archive and row.seq <= self.archive[-1].seq)):
            raise ValueError("Expected ordered, independently verified recovery episodes")
        self.archive.append(row)
        existing = self.lookup(row.fault)
        if existing and existing[1].edit != row.edit:
            self.retire(row.seq, existing[0], "counterexample")
            return
        # Different fault shapes cannot edit the same binding. Each has its own
        # frozen comparison so a rare fault never monopolizes the next probes.
        trial = self.trials.get(row.fault.shape)
        if trial:
            eligible = row.ticket == trial.ticket and row.session not in trial.excluded
            # Contradictions always veto a proposed generalization. In-flight
            # cards, duplicate sessions and training cases earn no credit.
            contradicts = trial.rule.matches(row.fault) and trial.rule.edit != row.edit
            if eligible:
                trial.probes += 1
                if not existing and any(draft.matches(row.fault) for draft in trial.alternatives):
                    trial.excluded.add(row.session)
                    for draft in trial.alternatives:
                        if draft.matches(row.fault):
                            self._score(draft, 1 if draft.edit == row.edit else -3)
                    if trial.rule.matches(row.fault) and not contradicts:
                        trial.wins += 1
            if contradicts or (trial.probes >= MAX_PROBES and trial.wins < MIN_WINS):
                self._log(row.seq, "rejected", trial.rule, wins=trial.wins,
                          reason="counterexample" if contradicts else "insufficient_transfer")
                if not contradicts:
                    self._score(trial.rule, -1)
                    self.floors[trial.rule.shape] = row.seq
                del self.trials[row.fault.shape]
            elif trial.wins >= MIN_WINS:
                # Do not accept a mutation which contradicts any verified
                # example, including those observed with a stale ticket.
                if any(trial.rule.matches(r.fault) and trial.rule.edit != r.edit for r in self.archive):
                    self._log(row.seq, "rejected", trial.rule, wins=trial.wins, reason="regression")
                else:
                    parent = self.version
                    self.skills.append((row.seq, trial.rule))
                    self._log(row.seq, "promoted", trial.rule, parent=parent, wins=trial.wins,
                              support=trial.support)
                del self.trials[row.fault.shape]
                if len(self.skills) == MAX_SKILLS:
                    self.trials.clear()
            else:
                return
        self._propose(row.seq, row.fault.shape)

    def _propose(self, seq: int, shape: str):
        if len(self.skills) >= MAX_SKILLS or len(self.trials) >= MAX_SKILLS:
            return
        # Synthesize guards from failure/correction pairs. A counterexample
        # becomes training evidence for a more specific child, never its test.
        candidates: dict[Rule, list[Episode]] = {}
        uncovered = [row for row in self.archive
                     if row.edit != DEFER and row.fault.shape == shape and row.seq > self.floors.get(shape, 0)
                     and not self.lookup(row.fault)]
        for row in uncovered:
            for guard in GUARDS:
                rule = Rule.induce(row.fault, row.edit, guard)
                candidates.setdefault(rule, []).append(row)
        safe = {}
        for rule, support in candidates.items():
            needed = MIN_CASES + int(rule.shape in self.floors)
            if len({row.session for row in support}) < needed:
                continue
            if any(rule.matches(r.fault) and rule.edit != r.edit for r in self.archive):
                continue
            safe[rule] = support
        if not safe:
            return

        def rank(rule: Rule):
            return (len({r.session for r in safe[rule]}), self.credit[rule.guard], -GUARDS.index(rule.guard))

        winner = max(safe, key=rank)
        rivals = tuple(rule for rule in safe if rule.shape == winner.shape and rule.edit == winner.edit
                       and rule.matches(safe[winner][-1].fault))
        identity = (self.version, winner, tuple(e.seq for e in self.archive), tuple(self.credit.values()))
        ticket = sha256(repr(identity).encode()).hexdigest()[:24]
        support = len({r.session for r in safe[winner]})
        self.trials[shape] = Trial(winner, rivals, ticket, support, {r.session for r in self.archive})
        self._log(seq, "proposed", winner, support=support, alternatives=len(rivals),
                  credit=self.credit.copy())

    def summary(self) -> dict:
        vetoes = sum(row.edit == DEFER for row in self.archive)
        return {"version": self.version, "verified_pairs": len(self.archive) - vetoes, "counterexamples": vetoes,
                "skills": [{"version": v, **rule.describe()} for v, rule in self.skills],
                "credit": self.credit.copy(), "changes": self.changes[-16:][::-1],
                "trials": [{**trial.rule.describe(), "wins": trial.wins, "required": MIN_WINS,
                            "support": trial.support, "probes": trial.probes, "limit": MAX_PROBES}
                           for trial in self.trials.values()]}
