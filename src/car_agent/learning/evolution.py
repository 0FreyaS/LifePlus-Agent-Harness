"""Verifier-grounded, two-level evolution of planner repairs.

The executor accumulates guarded binding edits. The optimizer learns *how
broadly* to propose the next edit from the shadow performance of competing
guards. The grammar, admission criteria and execution verifier never evolve.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from hashlib import sha256

from .repairs import DEFER, EDITS, Fault, receipt_fields

GUARDS = ("shape", "cue", "source", "source_cue")
MIN_CASES = 2
MIN_WINS = 2
MAX_PROBES = 12
MAX_PROGRAMS = 8
MAX_TRIALS = 8
MAX_RECEIVERS = 3
# Each path has a fixed vocabulary. The source and user cue, when required,
# remain part of the condition. Membership still requires an exact shape.
RECEIPT_FAMILIES = {
    Fault("planning", field_name, path, source, "").shape: "receipt/" + path
    for source, path in (("weather", "result"), ("navigation", "route"))
    for field_name in receipt_fields(source, path)
}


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
    wins: int = 0
    probes: int = 0
    anchor: Fault | None = None
    parents: tuple[int, ...] = ()


@dataclass
class EvolvingRepairs:
    """Reproducible fold over evidence. Only independent model retries supply positive labels."""
    adaptive: bool = True
    transfer: bool = True
    pack: bool = True
    program_limit: int = MAX_PROGRAMS
    # Index by shared condition, then by *exactly* the validated receiver.
    # A program may have up to three verified aliases, never a wildcard.
    programs: dict[tuple[str, ...], dict[str, tuple[int, Rule]]] = field(default_factory=dict)
    archive: list[Episode] = field(default_factory=list)
    # Hold out whole conversations, including episodes observed by a different
    # trial or with a stale ticket. Never expose these identifiers in summaries.
    _sessions: set[str] = field(init=False, repr=False)
    trials: dict[str, Trial] = field(default_factory=dict)
    credit: dict[str, int] = field(default_factory=lambda: dict.fromkeys(GUARDS, 0))
    changes: list[dict] = field(default_factory=list)
    # After retirement only independent new support can reintroduce that shape.
    floors: dict[str, int] = field(default_factory=dict)
    # Only direct, homogeneous evidence can seed another proposal.
    anchors: dict[int, Fault] = field(default_factory=dict)
    # A shape becomes dirty only when a new uncovered positive example arrives.
    # Retirement advances its floor, so it cannot uncover earlier examples.
    unresolved: set[str] = field(default_factory=set, repr=False)

    def __post_init__(self):
        self._sessions = {row.session for row in self.archive}

    @property
    def skills(self) -> list[tuple[int, Rule]]:
        return sorted(item for program in self.programs.values() for item in program.values())

    @property
    def version(self) -> int:
        return max((version for version, _ in self.skills), default=0)

    def lookup(self, fault: Fault) -> tuple[int, Rule] | None:
        hits = (program[fault.shape] for program in self.programs.values() if fault.shape in program)
        return min((item for item in hits if item[1].matches(fault)), key=lambda item: item[0], default=None)

    def _condition(self, rule: Rule) -> tuple[str, ...]:
        family = rule.shape
        if self.pack and rule.edit == "details":
            family = RECEIPT_FAMILIES.get(rule.shape, family)
        return family, rule.edit, rule.guard, rule.source, rule.cue

    def _fits(self, rule: Rule) -> bool:
        members = self.programs.get(self._condition(rule))
        if members is None:
            return len(self.programs) < self.program_limit
        return rule.shape not in members and len(members) < MAX_RECEIVERS

    def can_explore(self, fault: Fault, edit: str) -> bool:
        """Cost-free capacity check for offline practice. Does not authorize a repair."""
        trial = self.trials.get(fault.shape)
        if trial:
            return trial.rule.matches(fault) and trial.rule.edit == edit and self._fits(trial.rule)
        return (edit in EDITS and len(self.trials) < MAX_TRIALS and
                any(self._fits(Rule.induce(fault, edit, guard)) for guard in GUARDS))

    def support_required(self, shape: str) -> int:
        return MIN_CASES + int(shape in self.floors)

    def _install(self, row: Episode, rule: Rule) -> None:
        if not self._fits(rule):
            raise ValueError("Invalid repair program")
        self.programs.setdefault(self._condition(rule), {})[rule.shape] = row.seq, rule

    def _remove(self, version: int, rule: Rule):
        for key, members in list(self.programs.items()):
            if members.get(rule.shape) == (version, rule):
                del members[rule.shape]
                if not members:
                    del self.programs[key]
                return
        raise ValueError("Missing version")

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
        for previous, rule in reversed(self.skills):
            self._remove(previous, rule)
            self.anchors.pop(previous, None)
            self.floors[rule.shape] = seq
            self.unresolved.discard(rule.shape)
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
        fresh = row.session not in self._sessions
        self._sessions.add(row.session)
        self.archive.append(row)
        existing = self.lookup(row.fault)
        if existing and existing[1].edit != row.edit:
            self.retire(row.seq, existing[0], "counterexample")
            return
        if not existing and row.edit != DEFER:
            self.unresolved.add(row.fault.shape)
        # Different fault shapes cannot edit the same binding. Each has its own
        # frozen comparison so a rare fault never monopolizes the next probes.
        trial = self.trials.get(row.fault.shape)
        if trial:
            eligible = row.ticket == trial.ticket and fresh
            # Contradictions always veto a proposed generalization. In-flight
            # cards, duplicate sessions and training cases earn no credit.
            contradicts = trial.rule.matches(row.fault) and trial.rule.edit != row.edit
            if eligible:
                trial.probes += 1
                if not existing and any(draft.matches(row.fault) for draft in trial.alternatives):
                    for draft in trial.alternatives:
                        if not trial.parents and draft.matches(row.fault):
                            self._score(draft, 1 if draft.edit == row.edit else -3)
                    if trial.rule.matches(row.fault) and not contradicts:
                        trial.wins += 1
                        if row.fault != trial.anchor:
                            trial.anchor = None
            if contradicts or (trial.probes >= MAX_PROBES and trial.wins < MIN_WINS):
                self._log(row.seq, "rejected", trial.rule, wins=trial.wins,
                          reason="counterexample" if contradicts else "insufficient_transfer")
                if not contradicts:
                    if not trial.parents:
                        self._score(trial.rule, -1)
                    self.floors[trial.rule.shape] = row.seq
                del self.trials[row.fault.shape]
            elif trial.wins >= MIN_WINS:
                del self.trials[row.fault.shape]
                # Do not accept a mutation which contradicts any verified
                # example, including those observed with a stale ticket.
                if any(trial.rule.matches(r.fault) and trial.rule.edit != r.edit for r in self.archive):
                    self._log(row.seq, "rejected", trial.rule, wins=trial.wins, reason="regression")
                else:
                    parent = self.version
                    self._install(row, trial.rule)
                    ancestry = {"parents": list(trial.parents)} if trial.parents else {}
                    self._log(row.seq, "promoted", trial.rule, parent=parent, wins=trial.wins,
                              support=trial.support, **ancestry)
                    if self.transfer and trial.rule.edit == "details" and trial.anchor and not trial.parents:
                        self.anchors[row.seq] = trial.anchor
                        self._transfer(row.seq, trial.anchor)
                if len(self.programs) == self.program_limit:
                    self.trials = {k: t for k, t in self.trials.items() if self._fits(t.rule)}
            else:
                return
        self._propose(row.seq, row.fault.shape)

    def _propose(self, seq: int, shape: str):
        if shape not in self.unresolved or len(self.trials) >= MAX_TRIALS:
            return
        # Synthesize guards from failure/correction pairs. A counterexample
        # becomes training evidence for a more specific child, never its test.
        candidates: dict[Rule, list[Episode]] = {}
        uncovered = [row for row in self.archive
                     if row.edit != DEFER and row.fault.shape == shape and row.seq > self.floors.get(shape, 0)
                     and not self.lookup(row.fault)]
        if not uncovered:
            self.unresolved.discard(shape)
            return
        for row in uncovered:
            for guard in GUARDS:
                rule = Rule.induce(row.fault, row.edit, guard)
                candidates.setdefault(rule, []).append(row)
        safe = {}
        for rule, support in candidates.items():
            needed = self.support_required(rule.shape)
            if len({row.session for row in support}) < needed or not self._fits(rule):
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
        anchor = safe[winner][0].fault
        if not all(s.fault == anchor for s in safe[winner]):
            anchor = None
        self.trials[shape] = Trial(winner, rivals, ticket, support, anchor=anchor)
        self._log(seq, "proposed", winner, support=support, alternatives=len(rivals),
                  credit=self.credit.copy())

    def _transfer(self, seq: int, anchor: Fault) -> None:
        """Two separately verified receiver variants can suggest a third, never install it."""
        forms = receipt_fields(anchor.source, anchor.path)
        if (anchor.consumer != "planning" or anchor.field not in forms or len(forms) < 3
                or len(self.trials) >= MAX_TRIALS):
            return
        family = {fault.field: version for version, fault in self.anchors.items()
                  if fault.field in forms and replace(fault, field=anchor.field) == anchor}
        if len(family) != 2:
            return
        target = replace(anchor, field=next(name for name in forms if name not in family))
        # No overwrite of existing lessons, direct trials, negative feedback
        # or manual retirements. Only propose a previously unseen form.
        if (self.lookup(target) or target.shape in self.trials or target.shape in self.floors
                or any(row.fault.shape == target.shape for row in self.archive)):
            return
        rule = Rule.induce(target, "details", "source_cue")
        if not self._fits(rule):
            return
        parents = tuple(sorted(family.values()))
        sources = {self.anchors[p] for p in parents}
        support = len({r.session for r in self.archive if r.edit == "details" and r.fault in sources})
        identity = ("transfer", parents, rule, tuple(e.seq for e in self.archive))
        ticket = sha256(repr(identity).encode()).hexdigest()[:24]
        self.trials[target.shape] = Trial(rule, (rule,), ticket, support, parents=parents)
        self._log(seq, "proposed", rule, parents=list(parents), support=support, alternatives=1)

    def summary(self) -> dict:
        vetoes = sum(row.edit == DEFER for row in self.archive)
        return {"version": self.version, "verified_pairs": len(self.archive) - vetoes, "counterexamples": vetoes,
                "programs": len(self.programs), "program_limit": self.program_limit,
                "skills": [{"version": v, **rule.describe()} for v, rule in self.skills],
                "credit": self.credit.copy(), "changes": self.changes[-16:][::-1],
                "trials": [{**trial.rule.describe(), "wins": trial.wins, "required": MIN_WINS,
                            "support": trial.support, "probes": trial.probes, "limit": MAX_PROBES,
                            "parents": list(trial.parents)}
                           for trial in self.trials.values()]}
