"""Permit an inferred field only with localized, non-conflicting evidence."""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
import re

from .archive import Choice, Snapshot, clean, conflict_key, features, hand
from .archive_search import Search, changes


def ambiguous(request) -> bool:
    """These requests need clarification outside the six-action grammar."""
    if re.search(r"是否|还是|或者|不确定|没想好|暂缓|先别|先不|不要执行|不要存|不必存|自己挑|[?？]",
                 request.text):
        return True
    text = clean(request)
    if re.search(r"(?:第|编号|序号为?)(?:[三四五六七八九十零]|[3-9]|\d\d)|最后|倒数|末尾|末项", text):
        return True
    if re.search(r"(?:提醒|闹铃|通知).*(?:行程|旅行|出行|出游)|(?:行程|旅行|出行|出游).*(?:提醒|闹铃|通知)", text):
        return True
    return sum(bool(re.search(cue, text)) for cue in (
        "第一|第1|首项|首条|头一", "第二|第2|次项|次条", "全部|完整|全量|整份")) > 1


@lru_cache(maxsize=256)
def index(bank):
    """Build single-axis contrasts and independently corroborated phrase indexes.

    A phrase carrying different labels in the same field is never a witness.
    A positional phrase (e.g. 'first list') is resolved before indexing.
    """
    claims = [defaultdict(set), defaultdict(set)]
    sources = defaultdict(set)
    pairs = defaultdict(list)
    contrasts = [set(), set()]
    for row in bank:
        words = {w for w in features(clean(row.request)) if len(w) >= 2}
        pairs[row.pair].append((row.answer, words))
        for word in words:
            sources[word].add(row.pair)
            for field in (0, 1):
                claims[field][word].add(row.answer[field])
    for items in pairs.values():
        if len(items) != 2:
            continue
        (a, first), (b, second) = items
        for field in (0, 1):
            if a[field] != b[field] and a[1-field] == b[1-field]:
                contrasts[field].update(first ^ second)
    result = []
    for field in (0, 1):
        result.append({word: (next(iter(values)), word in contrasts[field], len(sources[word]) >= 2)
                       for word, values in claims[field].items() if len(values) == 1})
    return tuple(result)


class Supported(Snapshot):
    def witnesses(self, request, field):
        mapping = index(self.bank)[field]
        support = {}
        for word in features(clean(request)):
            if word not in mapping:
                continue
            label, paired, repeated = mapping[word]
            if ((self.rule in ("paired", "union") and paired)
                    or (self.rule in ("repeated", "union") and repeated)):
                support[word] = label
        return support

    def predict(self, request):
        if conflict_key(request) in self.quarantine or ambiguous(request):
            return Choice("", "")
        fields = list(hand(request))
        if self.rule != "hand":
            for field in (0, 1):
                if not fields[field]:
                    values = set(self.witnesses(request, field).values())
                    if len(values) == 1:
                        fields[field] = values.pop()
        return Choice(*fields)


class SupportedSearch(Search):
    rules = ("paired", "repeated", "union")
    snapshot = Supported
    include_risk = True

    def delta(self, before, after):
        if any(mark not in ("pass", "wrong", "defer") for mark in (*before.values(), *after.values())):
            raise ValueError("Expected host-verified decision states")
        gained, lost = changes({q: m == "pass" for q, m in before.items()}, {q: m == "pass" for q, m in after.items()})
        # A pass becoming an error already counts as a loss. Capture the extra
        # risk when a previously deferred choice becomes a wrong suggestion.
        return gained, lost, sum(before[q] == "defer" and after[q] == "wrong" for q in before)
