"""Offline query-by-disagreement and version selection with a forgetting veto."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace

from .archive import STRATEGIES, TARGETS, Lesson, Request, Snapshot, clean, conflict_key, conflicts, similarity


@dataclass(frozen=True)
class Feedback:
    """Issued by the host only after both the scope and the resolved value were checked."""
    request: Request
    answer: str
    verified: bool


def changes(before, after):
    if not before or set(before) != set(after) or any(type(v) != bool for v in (*before.values(), *after.values())):
        raise ValueError("Need the same complete independent observations")
    gains = sum(after[k] and not before[k] for k in before)
    losses = sum(before[k] and not after[k] for k in before)
    return gains, losses


def protected_losses(before, after, rows):
    lost = 0
    for row in rows:
        previous = before.predict(row.request).target
        candidate = after.predict(row.request).target
        lost += previous == row.answer and candidate != row.answer
    return lost


class Search:
    """A round buys two teaching pairs. Validation and audit return only correctness bits."""

    rules = STRATEGIES
    snapshot = Snapshot
    include_risk = False

    def delta(self, before, after):
        return (*changes(before, after), 0)

    def __init__(self, *, active=True, meta=True, failures_only=False):
        self.active = active
        self.meta = meta
        self.failures_only = failures_only
        self.priority = dict.fromkeys(self.rules, 0)
        self.current = self.snapshot()
        self.versions = [self.current]
        self.lessons = ()
        self.trace = []
        self.spent = set()
        self.frozen = False
        self.selected = ()
        self.proposals = {}
        self.probe_count = 0
        self.rehearsal_count = 0

    @property
    def usable(self):
        return tuple(row for row in self.lessons if conflict_key(row.request) not in self.current.quarantine
                     and (row.errors or not self.failures_only))

    def choose(self, pool):
        if self.frozen or len(self.trace) >= 4 or self.proposals or self.selected or len(pool) < 2:
            raise ValueError("Unexpected selection")
        if any(len(pair) != 2 or any(not isinstance(q, Request) for q in pair) for pair in pool):
            raise ValueError("Only unlabeled request pairs are eligible")
        if len({q for pair in pool for q in pair}) != 2 * len(pool):
            raise ValueError("Duplicate query in pool")
        if any(q in self.spent for pair in pool for q in pair):
            raise ValueError("A used question was returned to the pool")
        candidates = tuple(self.snapshot(rule, self.usable, self.current.quarantine) for rule in self.rules)
        history = [clean(row.request) for row in self.usable]
        errors = [row for row in self.usable if row.errors]
        scored = {}
        if self.active:
            for pair in pool:
                gaps = disagreement = 0
                related = 0.
                for request in pair:
                    choices = [policy.predict(request) for policy in (self.current, *candidates)]
                    self.probe_count += len(choices)
                    gaps += int(not choices[0].source) + int(not choices[0].extent)
                    disagreement += len(set(choices)) - 1
                    related += max((similarity(clean(request), clean(x.request)) for x in errors), default=0)
                scored[pair] = (gaps, disagreement, related)
        selected, reasons = [], []
        for _ in range(2):
            def priority(pair):
                if not self.active:
                    return (0, 0, 0, 0)
                gaps, disagreement, related = scored[pair]
                overlap = max((similarity(clean(q), old) for q in pair for old in history), default=0.)
                return gaps, disagreement, round(related - overlap, 6), round(-overlap, 6)
            pair = max((p for p in pool if p not in selected), key=priority)
            reasons.append(priority(pair))
            selected.append(pair)
            history.extend(map(clean, pair))
        self.selection_reasons = reasons
        self.selected = tuple(q for p in selected for q in p)
        return tuple(selected)

    def teach(self, feedback):
        feedback = tuple(feedback)
        if self.frozen or not self.selected or self.proposals:
            raise ValueError("Unexpected teaching")
        if (tuple(f.request for f in feedback) != self.selected
                or any(f.verified is not True or f.answer not in TARGETS for f in feedback)):
            raise ValueError("Missing, unverified or off-policy label")
        new = tuple(Lesson(f.request, f.answer, self.current.predict(f.request).errors(f.answer),
                           (len(self.lessons) + i) // 2) for i, f in enumerate(feedback))
        self.lessons += new
        self.spent.update(self.selected)
        self.selected = ()
        blocked = conflicts(self.lessons)
        clean_versions = [s for s in self.versions if not any(conflict_key(r.request) in blocked for r in s.bank)]
        self.withdrawn = len(self.versions) - len(clean_versions)
        self.versions = clean_versions
        self.current = replace(clean_versions[-1], quarantine=blocked)
        self.errors = Counter("source" if axis == 0 else "extent" for row in new for axis in row.errors)
        i = len(self.trace)
        order = sorted(self.rules, key=lambda r: (-self.priority[r] if self.meta else 0,
                                                   (self.rules.index(r) - i) % len(self.rules)))
        self.proposals = {r: self.snapshot(r, self.usable, blocked) for r in order[:2]}

    def review(self, validate, audit):
        if self.frozen or not self.proposals:
            raise ValueError("No candidate")
        before = self.current
        start = validate(before)
        if len(start) != 6 or self.spent.intersection(start):
            raise ValueError("Validation must contain six unseen requests")
        trials = {}
        eligible = []
        for rule, policy in self.proposals.items():
            gained, lost, unsafe = self.delta(start, validate(policy))
            forgotten = protected_losses(before, policy, self.usable)
            self.rehearsal_count += 2 * len(self.usable)
            trials[rule] = dict(gained=gained, lost=lost, forgotten=forgotten)
            if self.include_risk:
                trials[rule]["new_wrong"] = unsafe
            if gained and not lost and not forgotten and not unsafe:
                eligible.append(rule)
        winner = max(eligible, key=lambda r: trials[r]["gained"], default=None)
        challenger = self.proposals[winner] if winner else before
        controls = audit(before)
        if len(controls) != 4 or (self.spent | set(start)).intersection(controls):
            raise ValueError("Audit cannot recycle teaching or validation")
        gained, lost, unsafe = self.delta(controls, audit(challenger))
        if not winner and (gained or lost or unsafe):
            raise ValueError("Inconsistent audit")
        # Commit only after all independent comparisons are complete.
        self.spent.update(start)
        self.spent.update(controls)
        for rule, trial in trials.items():
            self.priority[rule] += trial["gained"] - 3 * (trial["lost"] + trial["forgotten"] + trial.get("new_wrong", 0))
        if winner:
            self.priority[winner] += gained - 3 * (lost + unsafe)
            if not lost and not unsafe:
                self.current = challenger
                self.versions.append(challenger)
        self.trace.append(dict(selection=self.selection_reasons, errors=dict(self.errors), trials=trials,
                               order=list(trials), priority=self.priority.copy(), proposed=winner,
                               rolled_back=bool(lost or unsafe), audit_gained=gained, audit_lost=lost,
                               quarantined=len(before.quarantine), withdrawn=self.withdrawn,
                               current=self.current.rule, examples=len(self.current.bank)))
        if self.include_risk:
            self.trace[-1]["audit_new_wrong"] = unsafe
        self.proposals = {}

    def freeze(self):
        if self.proposals or self.selected or len(self.trace) != 4:
            raise ValueError("Four complete rounds required")
        self.frozen = True
        return self.current
