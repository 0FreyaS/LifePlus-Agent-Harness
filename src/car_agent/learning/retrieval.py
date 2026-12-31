"""Offline learning of narrow exceptions to a frozen retrieval policy.

The host provides one pair of judgements per revealed response. This module
has no access to hidden arms, query identifiers, model output or actions.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from .credit import Verdict
from .dual_credit import Evidence, review

# Observable capabilities, not benchmark topic or gold task labels.
_HINTS = {
    "weather": r"天气|气象|预报",
    "music": r"歌|音乐|单曲|曲目",
    "places": r"商家|商户|店|茶馆|面馆",
    "directions": r"路线|路径|导航|步行|驾车|骑行",
    "list": r"提醒|闹钟",
    "archive": r"行程|保存|归档|留档",
    "details": r"详情|详细信息|详细资料",
    "cancel": r"取消|撤销|移除|删掉",
}


def context(text: str) -> str:
    return "+".join(k for k, pattern in _HINTS.items() if re.search(pattern, text)) or "general"


@dataclass(frozen=True)
class State:
    current: str
    credit: dict[str, int] = field(default_factory=dict)
    vetoes: frozenset[str] = frozenset()


def compare(parent: dict[str, Evidence], candidate: dict[str, Evidence]):
    """An unknown becoming a confirmed answer is coverage, not a proven correction."""
    if not parent and not candidate:
        return dict(gained=0, lost=0, credit=0, veto=False, covered=0, supported=0)
    delta = review(parent, candidate)
    yes = Evidence(Verdict.PASS, Verdict.PASS)
    gap = Evidence(Verdict.UNCERTAIN, Verdict.UNCERTAIN)
    return dict(**delta.as_dict(), covered=sum(v == gap and candidate[k] == yes for k, v in parent.items()),
                supported=sum(v == yes for v in candidate.values()))


def step(previous: State, fallback, arms, turn, validation, audit, observe, *, meta=True, coverage=True):
    """A pure transition. A live exception must face its original alternative again."""
    if (fallback not in arms or previous.current not in arms or len(set(arms)) != len(arms) or len(arms) < 3
            or len(set(validation) | set(audit)) != len(validation)+len(audit) or not (validation or audit)):
        raise ValueError("Invalid alternatives or duplicate feedback")
    order = sorted((a for a in arms if a != fallback),
                   key=lambda a: (a in previous.vetoes, -previous.credit.get(a, 0) if meta else 0,
                                  (arms.index(a)-turn-1) % len(arms)))
    active = previous.current != fallback
    if active:
        order.remove(previous.current)
        order.insert(0, previous.current)
    candidates = order[:2]

    def compare_arms(keys, requested):
        baseline = {k: observe(k, fallback) for k in keys}
        return {arm: compare(baseline, {k: observe(k, arm) for k in keys}) for arm in requested}

    tested = compare_arms(validation, candidates)
    eligible = [arm for arm in candidates if arm not in previous.vetoes and not tested[arm]["veto"]
                and (tested[arm]["gained"] or coverage and tested[arm]["covered"])]
    # Nomination is complete before any audit label is unsealed.
    chosen = previous.current if active else max(eligible or candidates,
        key=lambda a: (tested[a]["credit"], tested[a]["covered"] if coverage else 0))
    checked = compare_arms(audit, [chosen])[chosen]
    blocked = previous.vetoes.union(a for a, value in tested.items() if value["veto"])
    if checked["veto"]:
        blocked = blocked.union([chosen])
    scores = previous.credit.copy()
    for arm, stats in tested.items():
        scores[arm] = scores.get(arm, 0) + stats["credit"]
    scores[chosen] += checked["credit"]

    after, cause = fallback, "retain_default"
    if active:
        if chosen in blocked:
            cause = "revert"
        else:
            after, cause = chosen, "retain_exception"
    elif chosen in eligible:
        if chosen in blocked:
            cause = "veto"
        elif tested[chosen]["gained"] and checked["supported"]:
            after, cause = chosen, "correction"
        elif coverage and tested[chosen]["covered"] and checked["covered"]:
            after, cause = chosen, "coverage"
        else:
            cause = "unconfirmed"
    following = State(after, scores, blocked)
    return following, dict(parent=previous.current, order=candidates, trials=tested, nominated=chosen,
                           audit=checked, cause=cause, selected=after, scores=scores.copy(), vetoes=sorted(blocked))
