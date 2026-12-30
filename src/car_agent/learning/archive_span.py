"""Transfer a whole intervened phrase, never a loose substring of the change."""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
import re

from .archive import Choice, clean, conflict_key, hand
from .archive_evidence import Supported, SupportedSearch, ambiguous


def intervention(left, right):
    """Strip only the common context. Empty changes cannot support a positive rule."""
    start = 0
    while start < min(len(left), len(right)) and left[start] == right[start]:
        start += 1
    x, y = left[start:], right[start:]
    while x and y and x[-1] == y[-1]:
        x, y = x[:-1], y[:-1]
    return (x, y) if x and y else ("", "")


@lru_cache(maxsize=256)
def spans(bank):
    pairs = defaultdict(list)
    for row in bank:
        pairs[row.pair].append(row)
    phrases = [set(), set()]
    for rows in pairs.values():
        if len(rows) != 2:
            continue
        a, b = rows
        differences = [i for i in (0, 1) if a.answer[i] != b.answer[i]]
        if len(differences) != 1:
            continue
        for text in intervention(clean(a.request), clean(b.request)):
            if 2 <= len(text) <= 12:
                phrases[differences[0]].add(text)
    result = []
    for field in (0, 1):
        accepted = {}
        for phrase in phrases[field]:
            evidence = [r for r in bank if phrase in clean(r.request)]
            values = {r.answer[field] for r in evidence}
            if len(values) == 1:
                accepted[phrase] = (values.pop(), len({r.pair for r in evidence}))
        result.append(accepted)
    return tuple(result)


class SpanOnly(Supported):
    """Ablation that retains all original hand decisions, including mistakes."""
    def witnesses(self, request, field):
        if self.rule == "hand":
            return {}
        text = clean(request)
        return {span: value for span, (value, support) in spans(self.bank)[field].items()
                if span in text and (self.rule != "repeated" or support >= 2)}


class SpanSearch(SupportedSearch):
    snapshot = SpanOnly


class CheckedSpan(SpanOnly):
    """If an induced phrase and a rule give different answers, ask instead of guessing."""
    def predict(self, request):
        if conflict_key(request) in self.quarantine or ambiguous(request):
            return Choice("", "")
        query = clean(request)
        # One copy action cannot express ranges, pending consent or multiple copies.
        if re.search(r"从.+到.+(?:条|项|则)|各(?:取|存|自)|不要保?存|不用保?存|尚未决定|没决定", request.text):
            return Choice("", "")
        base = hand(request)
        fields = []
        for axis, known in enumerate(base):
            values = set(self.witnesses(request, axis).values())
            if known:
                values.add(known)
            fields.append(values.pop() if len(values) == 1 else "")
        if self.rule == "union":
            # Independent check: an incompatible, corroborated phrase invalidates
            # an otherwise confident prediction. It cannot fill a missing value.
            monitor = Supported("repeated", self.bank, self.quarantine)
            for axis, value in enumerate(fields):
                rivals = set(monitor.witnesses(request, axis).values())
                if any(other != value for other in rivals):
                    fields[axis] = ""
        if not query:
            return Choice("", "")
        return Choice(*fields)


class CheckedSearch(SupportedSearch):
    snapshot = CheckedSpan
