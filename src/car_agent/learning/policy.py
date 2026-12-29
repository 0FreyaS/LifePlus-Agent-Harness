"""Deterministic, bounded evolution of a decision list. This module has no I/O.

The immutable control predicts the tool's first item. Only an earned rule can
display a hint. No rule sorts the tool output or supplies a user's answer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256

from .features import label

MIN_SUPPORT = 2
VALIDATION_WINS = 2
MAX_RULES = 6
MAX_TRIAL_CARDS = 12
TRAIN_WINDOW = 16


@dataclass(frozen=True)
class Choice:
    seq: int
    session: str
    signals: dict[str, int]
    picked: int
    trial_token: str = ""
    served_version: int = 0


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


def predict(rules: tuple[str, ...], signals: dict[str, int]) -> tuple[int, str]:
    for rule in rules:
        if rule in signals:
            return signals[rule], rule
    return 1, ""


def regresses(previous: tuple[str, ...], proposed: tuple[str, ...], archive: list[Choice]) -> bool:
    return any(predict(previous, row.signals)[0] == row.picked != predict(proposed, row.signals)[0]
               for row in archive)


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

    @property
    def active(self) -> Version:
        return self.versions[-1]

    def hint(self, signals: dict[str, int]) -> dict | None:
        index, rule = predict(self.active.rules, signals)
        if not rule:
            return None
        return {"index": index, "reason": label(rule), "version": self.active.seq}

    def _finish(self, event: str, seq: int, rule: str, **details) -> None:
        if event in {"rejected", "reverted", "rollback"}:
            # The proposal process itself adapts. The independent acceptance gate never relaxes.
            self.penalties[rule] = min(2, self.penalties.get(rule, 0) + 1)
        self.history.append({"event": event, "seq": seq, "rule": label(rule),
                             "version": self.active.seq, "next_support": self.required(rule), **details})
        self.trial = None
        self.training_start = len(self.archive)

    def required(self, rule: str) -> int:
        return MIN_SUPPORT + self.penalties.get(rule, 0)

    def rollback(self, seq: int, version: int, *, automatic: bool = False) -> bool:
        if not version or self.active.seq != version:
            return False
        removed = self.versions.pop()
        rule = next(rule for rule in removed.rules if rule not in self.active.rules)
        self.misses.pop(rule, None)
        self._finish("reverted" if automatic else "rollback", seq, rule, previous=version)
        return True

    def observe(self, row: Choice) -> None:
        if self.archive and row.seq <= self.archive[-1].seq:
            raise ValueError("Choice sequence must strictly increase")
        self.archive.append(row)
        active = self.active
        current, rule = predict(active.rules, row.signals)
        if rule and row.served_version == active.seq:
            self.shown += 1
            self.matched += int(current == row.picked)
            # Attribute drift to the matching rule, even if a later revision added an unrelated rule.
            self.misses[rule] = self.misses.get(rule, 0) + 1 if current != row.picked else 0
            if self.misses[rule] >= 2:
                while rule in self.active.rules:
                    self.rollback(row.seq, self.active.seq, automatic=True)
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
            # Never score a card already in flight before the hypothesis was frozen.
            if row.trial_token != trial.token or row.served_version != active.seq:
                return
            trial.cards += 1
            if row.session not in trial.sessions and candidate != current:
                # A user can repeat a request within one conversation. That is
                # one transfer observation, however many tasks it generates.
                trial.sessions.add(row.session)
                trial.wins += 1
                if trial.wins >= VALIDATION_WINS:
                    if regresses(active.rules, trial.rules, self.archive):
                        self._finish("rejected", row.seq, trial.rule, reason="regression", wins=trial.wins)
                        return
                    self.versions.append(Version(row.seq, trial.rules))
                    self._finish("promoted", row.seq, trial.rule, previous=active.seq,
                                 wins=trial.wins, support=trial.support)
                    return
            if trial.cards >= MAX_TRIAL_CARDS:
                self._finish("rejected", row.seq, trial.rule, reason="insufficient_transfer", wins=trial.wins)
            return

        if current != row.picked and len(active.rules) < MAX_RULES:
            self._propose(row)

    def _propose(self, row: Choice) -> None:
        active = self.active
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
                if regresses(active.rules, proposed, self.archive):
                    continue
                # Bind the ticket to this lineage and its actual training observations.
                identity = (active.seq, proposed, tuple(c.seq for c in changed))
                token = sha256(repr(identity).encode()).hexdigest()[:24]
                # Validation must hold out all retained conversations, including
                # those before the last policy change or outside the fit window.
                self.trial = Trial(rule, proposed, token, {c.session for c in self.archive}, len(changed))
                self.history.append({"event": "proposed", "seq": row.seq, "rule": label(rule),
                                     "version": active.seq, "support": len(changed)})
                return

    def summary(self) -> dict:
        trial = self.trial
        pending = None if not trial else {
            "rule": label(trial.rule), "support": trial.support, "wins": trial.wins,
            "required": VALIDATION_WINS, "cards": trial.cards, "limit": MAX_TRIAL_CARDS,
        }
        return {"version": self.active.seq, "rules": [label(rule) for rule in self.active.rules],
                "samples": len(self.archive), "shown": self.shown, "matched": self.matched,
                "trial": pending, "history": self.history[-12:][::-1]}
