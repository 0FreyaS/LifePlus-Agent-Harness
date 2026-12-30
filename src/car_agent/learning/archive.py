"""Offline evidence selection for an explicit two-list archiving instruction.

No tools, model calls, storage, approvals or access to the evaluation corpus.
The caller supplies only the visible request, then verified teacher feedback.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
import re
from unicodedata import normalize

from ..task_planning import GoalPlan

SOURCES = {"r": "列出提醒", "i": "列出行程"}
TARGETS = frozenset(a + b for a in SOURCES for b in "012")
STRATEGIES = ("near", "contrast", "joint")


@dataclass(frozen=True)
class Request:
    order: str
    text: str

    def __post_init__(self):
        if self.order not in ("ri", "ir") or not self.text.strip() or len(self.text) > 240:
            raise ValueError("Expected two ordered lists and one short instruction")

    def plan(self, decision: str) -> GoalPlan:
        if decision not in TARGETS:
            raise ValueError("Unrecognized evidence selection")
        source, number = decision
        path = source + ".result" + (f".items.{int(number)-1}" if number != "0" else "")
        return GoalPlan(tasks=[
            *[dict(id=k, domain="planning", query=SOURCES[k]) for k in self.order],
            dict(id="copy", domain="planning", query="在行程中新建副本：" + self.text,
                 depends_on=[source], bind_slots={"details": path}),
        ])


@dataclass(frozen=True)
class Lesson:
    request: Request
    answer: str
    errors: frozenset[int]
    pair: int

    def __post_init__(self):
        if self.answer not in TARGETS or not self.errors <= {0, 1}:
            raise ValueError("Invalid teaching record")


@lru_cache(maxsize=1024)
def clean(request: Request) -> str:
    """Discard negated distractors, resolve list position, leave aliases to induction."""
    text = re.sub(r"\s+", "", normalize("NFKC", request.text))
    text = re.sub(r"(?:不要|不是|不选|别存|不用|排除)[^,。;]*", "", text)
    text = re.sub(r"(?:到|入|进)新?行程(?:里|中)?$", "", text)
    for index, position in enumerate("前后"):
        source = SOURCES[request.order[index]][2:]
        text = re.sub(position + "(?:者|一份)", source, text)
    return text


@lru_cache(maxsize=1024)
def hand(request: Request) -> tuple[str, str]:
    text = clean(request)

    def match(patterns):
        hits = [key for key, pattern in patterns.items() if re.search(pattern, text)]
        return hits[0] if len(hits) == 1 else ""

    return (match({"r": "提醒|闹铃|通知", "i": "行程|旅行|出行|出游"}),
            match({"0": "全部|所有|整份|完整|全量", "1": "第[一1]|首[项条个]|头一", "2": "第[二2]|次[项条]"}))


@lru_cache(maxsize=4096)
def features(text: str):
    return frozenset(text[i:i+n] for n in range(1, 4) for i in range(len(text)-n+1))


@lru_cache(maxsize=32768)
def similarity(a: str, b: str):
    left, right = features(a), features(b)
    return len(left & right) / max(1, len(left | right))


def conflict_key(request):
    return request.order, re.sub(r"[，,。.!！?？\s]", "", normalize("NFKC", request.text))


def conflicts(lessons):
    labels = defaultdict(set)
    for row in lessons:
        labels[conflict_key(row.request)].add(row.answer)
    return frozenset(k for k, v in labels.items() if len(v) > 1)


def induce(bank):
    """A changed phrase is evidence for an axis only if the other axis stayed fixed."""
    pairs = defaultdict(list)
    for row in bank:
        pairs[row.pair].append(row)
    cues = (defaultdict(Counter), defaultdict(Counter))
    for rows in pairs.values():
        if len(rows) != 2:
            continue
        a, b = rows
        for axis in (0, 1):
            if a.answer[axis] == b.answer[axis] or a.answer[1-axis] != b.answer[1-axis]:
                continue
            for positive, negative in ((a, b), (b, a)):
                delta = features(clean(positive.request)) - features(clean(negative.request))
                for word in delta:
                    cues[axis][word][positive.answer[axis]] += 1 + (axis in positive.errors)
    return tuple({word: tuple(weights.items())[0] for word, weights in group.items() if len(weights) == 1}
                 for group in cues)


@dataclass(frozen=True)
class Choice:
    source: str
    extent: str

    @property
    def target(self):
        return self.source + self.extent if self.source and self.extent else None

    def errors(self, answer: str):
        return frozenset(i for i, actual in enumerate((self.source, self.extent)) if actual != answer[i])


@lru_cache(maxsize=512)
def _cues(bank):
    return induce(bank)


@dataclass(frozen=True)
class Snapshot:
    rule: str = "hand"
    bank: tuple[Lesson, ...] = ()
    quarantine: frozenset = frozenset()

    def predict(self, request: Request) -> Choice:
        if conflict_key(request) in self.quarantine:
            return Choice("", "")
        if self.rule == "hand":
            return Choice(*hand(request))
        if self.rule not in (*STRATEGIES, "all"):
            raise ValueError("Unknown selection strategy")
        if self.rule == "all":
            # Plain nearest example, with all available labels. No hand-written fallback.
            if not self.bank:
                return Choice("", "")
            top = max(self.bank, key=lambda r: similarity(r.request.text, request.text))
            return Choice(*top.answer)
        result = list(hand(request))
        if all(result) or not self.bank:
            return Choice(*result)
        text = clean(request)
        for axis in (0, 1):
            if result[axis]:
                continue
            weights = Counter()
            if self.rule in ("joint", "contrast"):
                cues = _cues(self.bank)[axis]
                for word in sorted(features(text)):
                    if word in cues:
                        label, support = cues[word]
                        weights[label] += support * len(word)
            if self.rule == "near" or (not weights and self.rule == "joint"):
                # For a missing field, prefer successes matching the known one.
                other = result[1-axis]
                compatible = [r for r in self.bank if not other or r.answer[1-axis] == other]
                for row in compatible:
                    sim = similarity(text, clean(row.request))
                    label = row.answer[axis]
                    weights[label] = max(weights[label], sim * (1.25 if axis in row.errors else 1))
            leaders = weights.most_common(2)
            if leaders and leaders[0][1] > 0 and (len(leaders) == 1 or leaders[0][1] > leaders[1][1]):
                result[axis] = leaders[0][0]
        return Choice(*result)
