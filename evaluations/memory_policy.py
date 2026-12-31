"""Immutable retrieval snapshots and per-model proposal feedback."""
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache

from car_agent.task_planning import planning_prompt
from .memory_cases import FAMILIES, contrast

STRATEGIES = ("nearest", "pair", "diverse")


@lru_cache(maxsize=4096)
def grams(request):
    return frozenset(zip(request, request[1:]))


def similarity(a, b):
    x, y = grams(a), grams(b)
    return len(x & y) / max(1, len(x | y))


@lru_cache(maxsize=1)
def system():
    return planning_prompt(now=datetime.fromisoformat("2026-12-29T09:00:00+08:00"))


@dataclass(frozen=True)
class Example:
    key: str
    request: str
    answer: str
    failed: bool

    @property
    def pair(self):
        return self.key.rsplit("/", 1)[0]


@dataclass(frozen=True)
class Policy:
    rule: str = "empty"
    bank: tuple[Example, ...] = ()

    def retrieve(self, request):
        if self.rule == "empty":
            return ()
        ranked = sorted((e for e in self.bank if e.failed or self.rule == "all"),
                        key=lambda e: (-similarity(request, e.request), e.key))
        if not ranked:
            return ()
        best = ranked[0]
        if self.rule == "nearest":
            return (best,)
        if self.rule == "diverse":
            return (best,) + tuple(e for e in ranked if e.pair != best.pair)[:1]
        return (best,) + tuple(e for e in self.bank if e.pair == best.pair and e != best)

    def messages(self, request):
        messages = [dict(role="system", content=system())]
        for sample in self.retrieve(request):
            messages.extend([dict(role="user", content=sample.request),
                             dict(role="assistant", content=sample.answer)])
        return messages + [dict(role="user", content=request)]


def cases(split, index):
    for family in FAMILIES if split == "final" else FAMILIES[:6]:
        yield from contrast(split, index, family)


def checked(scores, split, index):
    if set(scores) != {c.key for c in cases(split, index)} or any(type(v) != bool for v in scores.values()):
        raise ValueError("Incomplete or foreign feedback")
    return {k for k, v in scores.items() if v}


class Learner:
    def __init__(self):
        self.current = Policy()
        self.all_examples = ()
        self.priority = dict.fromkeys(STRATEGIES, 0)
        self.history = []
        self.proposals = {}

    def teach(self, scores):
        index = len(self.history)
        if self.proposals or index >= 3:
            raise ValueError("Unexpected teaching round")
        passed = checked(scores, "teach", index)
        examples = []
        for case in cases("teach", index):
            answer = case.gold.model_dump_json(exclude_defaults=True)
            if case.grade(answer) != "pass":
                raise ValueError("Invalid demonstration")
            examples.append(Example(case.key, case.request, answer, case.key not in passed))
        self.all_examples += tuple(examples)
        eligible = {e.pair for e in self.all_examples if e.failed}
        bank = tuple(e for e in self.all_examples if e.pair in eligible)
        order = sorted(STRATEGIES, key=lambda s: (-self.priority[s], (STRATEGIES.index(s) - index) % 3))
        self.proposals = {s: Policy(s, bank) for s in order[:2]}
        self.unchecked = self.proposals[order[0]]

    def validate(self, scores):
        index = len(self.history)
        if not self.proposals or set(scores) != {"current", *self.proposals}:
            raise ValueError("Validation requires both proposals and current")
        outcomes = {s: checked(v, "check", index) for s, v in scores.items()}
        baseline = outcomes["current"]
        changes = {}
        eligible = []
        for name, policy in self.proposals.items():
            gains, losses = len(outcomes[name] - baseline), len(baseline - outcomes[name])
            count = sum(len(policy.retrieve(c.request)) for c in cases("check", index))
            changes[name] = dict(gained=gains, lost=losses, examples=count)
            self.priority[name] += gains - 3 * losses
            if gains and not losses:
                eligible.append(name)
        winner = max(eligible, key=lambda s: (changes[s]["gained"], -changes[s]["examples"]), default=None)
        if winner:
            self.current = self.proposals[winner]
        self.history.append(dict(round=index, proposals=changes, priority=self.priority.copy(),
                                 accepted=winner, current=self.current.rule, bank=len(self.current.bank)))
        self.proposals = {}

    def freeze(self):
        if len(self.history) != 3:
            raise ValueError("Incomplete validation")
        return dict(empty=Policy(), all=Policy("all", self.all_examples),
                    unchecked=self.unchecked, validated=self.current)
