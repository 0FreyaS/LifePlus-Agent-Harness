"""Deterministic, bounded evolution of a decision list. This module has no I/O.

The immutable control predicts the tool's first item. Only an earned rule can
display a hint. No rule sorts the tool output or supplies a user's answer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256

from .features import CATEGORIES, label
from .venue_evidence import VenueEvidence, competing_metrics

MIN_SUPPORT = 2
VALIDATION_WINS = 2
MAX_RULES = 6
MAX_TRIAL_CARDS = 12
TRAIN_WINDOW = 16
AUDIT_AFTER = 4
CHANGE_SUPPORT = 3


@dataclass(frozen=True)
class Choice:
    seq: int
    session: str
    signals: dict[str, int]
    picked: int
    trial_token: str = ""
    served_version: int = 0
    shown: int | None = None
    audit_from: int = 0
    change_from: int = 0


@dataclass(frozen=True)
class ChangePoint:
    """A measured withdrawal of one preference, never a general history reset."""
    old: str
    seq: int

    def contrast(self, row: Choice, rule: str) -> bool:
        return (row.seq > self.seq and row.change_from == self.seq and row.shown is None
                and self.old in row.signals and row.signals[self.old] != row.picked
                and row.signals.get(rule) == row.picked)


@dataclass(frozen=True)
class Version:
    seq: int = 0
    rules: tuple[str, ...] = ()


@dataclass
class Trial:
    rule: str
    rules: tuple[str, ...]
    token: str
    sessions: set[str]
    support: int
    wins: int = 0
    cards: int = 0
    change: ChangePoint | None = None
    contrasts: VenueEvidence | None = None


def predict(rules: tuple[str, ...], signals: dict[str, int]) -> tuple[int, str]:
    for rule in rules:
        if rule in signals:
            return signals[rule], rule
    return 1, ""


def regresses(previous: tuple[str, ...], proposed: tuple[str, ...], archive: list[Choice],
              change: ChangePoint | None = None) -> bool:
    for row in archive:
        before, incumbent = predict(previous, row.signals)
        after, winner = predict(proposed, row.signals)
        if before == row.picked != after:
            # Only the old preference's historical advantage over this
            # alternative may expire. Protect every other rule and choice.
            if (change and row.seq < change.seq and not incumbent and winner not in previous
                    and row.signals.get(change.old) == row.picked):
                continue
            return True
    return False


@dataclass
class Policy:
    """Fold the owner's journal in decision order, including rejection and rollback."""
    versions: list[Version] = field(default_factory=lambda: [Version()])
    archive: list[Choice] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    trial: Trial | None = None
    penalties: dict[str, int] = field(default_factory=dict)
    training_start: int = 0
    misses: dict[str, int] = field(default_factory=dict)
    shown: int = 0
    matched: int = 0
    uses: dict[str, int] = field(default_factory=dict)
    due: dict[str, int] = field(default_factory=dict)
    checks: dict[int, bool] = field(default_factory=dict)
    changes: dict[str, ChangePoint] = field(default_factory=dict)
    # Derived during replay. A withdrawn choice supplies no label, but a
    # conversation that saw it can no longer count as a new validation session.
    excluded_sessions: set[str] = field(default_factory=set, repr=False)
    # Single-phase and legacy modes exist solely for paired offline ablations.
    venue_check: str = "both"
    indistinguishable: tuple[str, ...] = ()
    venue_review: bool = False
    reviewed_metrics: dict[str, set[str]] = field(default_factory=dict, repr=False)
    partial_checks: set[int] = field(default_factory=set, repr=False)

    def __post_init__(self):
        if self.venue_check not in {"both", "training", "legacy"}:
            raise ValueError("Unknown venue evidence policy")

    def change_from(self, signals: dict[str, int]) -> int:
        """Stamp new cards at issue time. Older in-flight answers cannot start a shift."""
        return max((point.seq for point in self.changes.values() if point.old in signals), default=0)

    @property
    def active(self) -> Version:
        return self.versions[-1]

    def hint(self, signals: dict[str, int]) -> dict | None:
        index, rule = predict(self.active.rules, signals)
        if not rule or rule in self.due:
            return None
        return {"index": index, "reason": label(rule), "version": self.active.seq}

    def audit(self, signals: dict[str, int], session: str) -> tuple[int, str, int] | None:
        index, rule = predict(self.active.rules, signals)
        if (rule not in self.due or not session or session in self.excluded_sessions
                or any(c.session == session for c in self.archive)):
            return None
        return self.due[rule], rule, index

    def _finish(self, event: str, seq: int, rule: str, **details) -> None:
        if event in {"rejected", "reverted", "rollback"} and details.get("reason") != "indistinguishable":
            # The proposal process itself adapts. The independent acceptance gate never relaxes.
            self.penalties[rule] = min(2, self.penalties.get(rule, 0) + 1)
        self.history.append({"event": event, "seq": seq, "rule": label(rule),
                             "version": self.active.seq, "next_support": self.required(rule), **details})
        self.trial = None
        self.indistinguishable = ()
        self.training_start = len(self.archive)

    def required(self, rule: str) -> int:
        return MIN_SUPPORT + self.penalties.get(rule, 0)

    def rollback(self, seq: int, version: int, *, automatic: bool = False) -> bool:
        if not version or self.active.seq != version:
            return False
        removed = self.versions.pop()
        rule = next(rule for rule in removed.rules if rule not in self.active.rules)
        self.misses.pop(rule, None)
        self.uses.pop(rule, None)
        self.due.pop(rule, None)
        self.reviewed_metrics.pop(rule, None)
        self._finish("reverted" if automatic else "rollback", seq, rule, previous=version)
        return True

    def _measure(self, row: Choice, rule: str, current: int) -> bool:
        """Only a committed, previously unseen holdout can settle a due check."""
        if row.served_version != self.active.seq:
            return False
        matched = current == row.picked
        if row.shown == current and not row.audit_from:
            self.shown += 1
            self.matched += int(matched)
            self.uses[rule] = self.uses.get(rule, 0) + 1
            if self.uses[rule] >= AUDIT_AFTER:
                self.due.setdefault(rule, row.seq)
            # A late answer to a visible card cannot settle or cancel a blind miss.
            return rule not in self.due or self.due[rule] == row.seq
        if (row.shown is not None or not row.audit_from or self.due.get(rule) != row.audit_from
                or not row.session or row.session in self.excluded_sessions
                or any(c.session == row.session for c in self.archive[:-1])):
            return False
        if self.venue_review and matched:
            competitors = competing_metrics(rule, self.archive)
            if competitors:
                known = self.reviewed_metrics.setdefault(rule, set())
                known.update(k for k in competitors if k in row.signals and row.signals[k] != current)
                if competitors - known:
                    # A co-winner cannot settle a pending check or erase a miss.
                    # Rotate the ticket so two cards issued together cannot pool evidence.
                    self.partial_checks.add(row.seq)
                    self.due[rule] = row.seq
                    return False
        self.reviewed_metrics.pop(rule, None)
        self.checks[row.seq] = matched
        if matched:
            self.uses[rule] = 0
            del self.due[rule]
        else:
            # A second independent observation must be issued after the miss.
            self.due[rule] = row.seq
        return True

    def observe(self, row: Choice) -> None:
        if self.archive and row.seq <= self.archive[-1].seq:
            raise ValueError("Choice sequence must strictly increase")
        self.archive.append(row)
        active = self.active
        current, rule = predict(active.rules, row.signals)
        if rule and self._measure(row, rule, current):
            # Attribute drift to the matching rule, even if a later revision added an unrelated rule.
            self.misses[rule] = self.misses.get(rule, 0) + 1 if current != row.picked else 0
            if self.misses[rule] >= 2:
                while rule in self.active.rules:
                    self.rollback(row.seq, self.active.seq, automatic=True)
                # Only the rule responsible for the misses opens a comparison.
                # Place identities are not comparable preference dimensions.
                if not rule.startswith("poi/") and not rule.endswith("/together"):
                    self.changes[rule.rpartition("/")[0]] = ChangePoint(rule, row.seq)
                return

        if self.trial:
            trial = self.trial
            candidate = predict(trial.rules, row.signals)[0]
            if current == row.picked != candidate:
                self._finish("rejected", row.seq, trial.rule, reason="regression", wins=trial.wins)
                return
            # A duplicate session or an old card cannot earn a win, but it
            # can still disprove the prediction on a previously unseen list.
            if candidate != current and candidate != row.picked:
                self._finish("rejected", row.seq, trial.rule, reason="counterexample", wins=trial.wins)
                return
            # Every observed card exposes the conversation, even if it was
            # issued before the trial or cannot distinguish the two policies.
            fresh = bool(row.session) and row.session not in trial.sessions and row.session not in self.excluded_sessions
            trial.sessions.add(row.session)
            # Never score a card already in flight before the hypothesis was frozen.
            if row.trial_token != trial.token or row.served_version != active.seq:
                return
            trial.cards += 1
            fresh_contrast = not trial.change or trial.change.contrast(row, trial.rule)
            if fresh and row.shown is None and candidate != current and fresh_contrast:
                trial.wins = min(VALIDATION_WINS, trial.wins + 1)
                if trial.contrasts is not None:
                    trial.contrasts.observe(trial.rule, row.signals, row.picked)
                separated = trial.contrasts is None or not trial.contrasts.unresolved
                if trial.wins >= VALIDATION_WINS and separated:
                    if regresses(active.rules, trial.rules, self.archive, trial.change):
                        self._finish("rejected", row.seq, trial.rule, reason="regression", wins=trial.wins)
                        return
                    self.versions.append(Version(row.seq, trial.rules))
                    self.changes.pop(trial.rule.rpartition("/")[0], None)
                    self._finish("promoted", row.seq, trial.rule, previous=active.seq,
                                 wins=trial.wins, support=trial.support,
                                 replaces=label(trial.change.old) if trial.change else None)
                    return
            if trial.cards >= MAX_TRIAL_CARDS:
                ambiguous = trial.contrasts and trial.contrasts.unresolved
                self._finish("rejected", row.seq, trial.rule,
                             reason="indistinguishable" if ambiguous else "insufficient_transfer", wins=trial.wins)
            return

        if current != row.picked and len(active.rules) < MAX_RULES:
            self._propose(row)

    def _propose(self, row: Choice) -> None:
        active = self.active
        self.indistinguishable = ()
        training = self.archive[max(self.training_start, len(self.archive) - TRAIN_WINDOW):]
        # Try extending the previous program first. Only prepend if a fallback cannot fix the misses.
        for rule, index in sorted(row.signals.items()):
            if index != row.picked or rule in active.rules:
                continue
            for proposed in (active.rules + (rule,), (rule,) + active.rules):
                changed = [c for c in training
                           if predict(active.rules, c.signals)[0] != predict(proposed, c.signals)[0]]
                if len(changed) < self.required(rule):
                    continue
                if any(predict(proposed, c.signals)[0] != c.picked for c in changed):
                    continue
                change = self.changes.get(rule.rpartition("/")[0])
                if change and rule == change.old:
                    change = None
                if change and not change.contrast(row, rule):
                    continue
                support = len(changed)
                if change:
                    old_sessions = self.excluded_sessions | {c.session for c in self.archive if c.seq <= change.seq}
                    support = len({c.session for c in changed if c.session and c.session not in old_sessions
                                   and c.served_version == active.seq and change.contrast(c, rule)})
                    if support < max(CHANGE_SUPPORT, self.required(rule)):
                        continue
                if regresses(active.rules, proposed, self.archive, change):
                    continue
                contrasts = None
                if self.venue_check != "legacy" and rule.partition("/")[0] in CATEGORIES:
                    evidence = VenueEvidence()
                    blind = [c for c in changed if c.shown is None and c.session and
                             c.session not in self.excluded_sessions and c.served_version == active.seq
                             and (not change or change.contrast(c, rule))]
                    if len(blind) < self.required(rule):
                        continue
                    if not change:
                        support = len(blind)
                    for c in blind:
                        evidence.observe(rule, c.signals, c.picked)
                    if evidence.unresolved:
                        self.indistinguishable = tuple(sorted({rule, *evidence.unresolved}))
                        continue
                    if self.venue_check == "both":
                        contrasts = evidence.validation()
                # Bind the ticket to this lineage and its actual training observations.
                identity = (active.seq, proposed, tuple(c.seq for c in changed))
                if change:
                    identity += (change,)
                if contrasts and contrasts.together:
                    identity += ("separate", tuple(sorted(contrasts.together)))
                token = sha256(repr(identity).encode()).hexdigest()[:24]
                # Validation must hold out all retained conversations, including
                # those before the last policy change or outside the fit window.
                self.indistinguishable = ()
                self.trial = Trial(rule, proposed, token, {c.session for c in self.archive}, support, change=change,
                                   contrasts=contrasts)
                self.history.append({"event": "proposed", "seq": row.seq, "rule": label(rule),
                                     "version": active.seq, "support": support,
                                     "replaces": label(change.old) if change else None})
                return

    def summary(self) -> dict:
        trial = self.trial
        pending = None if not trial else {
            "rule": label(trial.rule), "support": trial.support, "wins": trial.wins,
            "replaces": label(trial.change.old) if trial.change else None,
            "required": VALIDATION_WINS, "cards": trial.cards, "limit": MAX_TRIAL_CARDS,
        }
        if trial and trial.contrasts and trial.contrasts.unresolved:
            pending["needs_contrast"] = sorted(label(r) for r in trial.contrasts.unresolved)
        audit = {"after": AUDIT_AFTER, "due": [label(rule) for rule in self.due],
                 "checked": len(self.checks), "matched": sum(self.checks.values())}
        if self.partial_checks:
            audit["partial"] = len(self.partial_checks)
        if self.reviewed_metrics:
            audit["outstanding"] = [
                {"rule": label(rule), "alternatives": sorted(label(k) for k in competing_metrics(rule, self.archive)-known)}
                for rule, known in self.reviewed_metrics.items()
            ]
        return {"version": self.active.seq, "rules": [label(rule) for rule in self.active.rules],
                **({"indistinguishable": [label(r) for r in self.indistinguishable]}
                   if self.indistinguishable else {}),
                "samples": len(self.archive), "shown": self.shown, "matched": self.matched,
                "audit": audit,
                "trial": pending, "history": self.history[-12:][::-1]}
