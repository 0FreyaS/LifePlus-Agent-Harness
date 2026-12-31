"""Bounded dual-grader learning on development feedback only. Never sends prompts."""
from functools import lru_cache

from car_agent.learning.dual_credit import Evidence, nominate, review
from .evidence_credit import bank_for, classify
from .memory_policy import similarity
from .panel_cases import tasks
from .panel_policy import ARMS, GROUPS, Controller, round_inputs, route


@lru_cache(maxsize=32768)
def _similarity(first, second):
    return similarity(first, second)


class DualController(Controller):
    def __init__(self, portfolio, *, meta=True, revisit=True, initial="base"):
        super().__init__(portfolio, meta=meta)
        if initial not in ARMS:
            raise ValueError("Unknown starting prompt")
        self.version = dict.fromkeys(GROUPS, initial)
        self.revisit = revisit
        self.disputes = {group: set() for group in GROUPS}

    def choose(self, options):
        baseline = super().choose(options)
        if not self.revisit:
            return baseline

        def proximity(pair):
            return sum(max((_similarity(q.text, text) for text in self.disputes[route(q.text)]),
                           default=0.0) for q in pair)

        chosen = []
        for index, (left, right) in enumerate(options):
            a, b = proximity(left), proximity(right)
            fallback = baseline[2*index:2*index+2]
            chosen.extend(fallback if a == b else left if a > b else right)
        return chosen

    def update(self, options, audit, read):
        chosen = self.choose(options)
        index = len(self.history)
        texts = {q.key: q.text for q in chosen + audit}
        if (len(chosen) != 20 or len(audit) != 20 or len(texts) != 40
                or any(not q.key.startswith("choose/") for q in chosen)
                or any(not q.key.startswith("audit/") for q in audit)
                or any(texts.keys() & set(past["used"]) for past in self.history)):
            raise ValueError("Invalid, reused or leaked feedback questions")

        # Complete all nominations, independent audits and comparisons before
        # any writes to memory. Only answers actually read can become disputes.
        changes = {}
        for group in GROUPS:
            parent = self.version[group]
            scores = self.priority[group].copy()
            order = sorted((a for a in ARMS if a != parent),
                           key=lambda a: (-scores[a] if self.meta else 0,
                                          (ARMS.index(a)-index-1) % len(ARMS)))[:2]
            valid = [q.key for q in chosen if route(q.text) == group]
            fresh = [q.key for q in audit if route(q.text) == group]
            panel = {a: {k: read(k, a) for k in valid} for a in (parent, *order)}
            best, eligible, trials = nominate(parent, order, panel, self.protected[group])
            observed = {k: {a: marks[k] for a, marks in panel.items()} for k in valid}
            a, b = ({k: read(k, arm) for k in fresh} for arm in (parent, best))
            check = review(a, b)
            for arm in order:
                scores[arm] += trials[arm]["credit"]
            scores[best] += check.credit
            rollback = eligible and (check.veto or not check.comparable)
            after = best if eligible and not rollback else parent
            observed.update({k: {parent: a[k], best: b[k]} for k in fresh})
            changes[group] = (dict(parent=parent, order=order, proposals=trials, tentative=best,
                                   eligible=eligible, audit=check.as_dict(), rollback=rollback,
                                   selected=after, credit=scores), observed)
        log = {}
        for group, (decision, rows) in changes.items():
            selected = decision["selected"]
            self.version[group] = selected
            self.priority[group] = decision["credit"].copy()
            self.protected[group].extend(r for r in rows.values() if r[selected].supported)
            self.disputes[group].update(texts[k] for k, r in rows.items() if any(v.disputed for v in r.values()))
            log[group] = {**decision, "disputes": len(self.disputes[group])}
        self.history.append(dict(used=sorted(texts), routes=log))


def fit(rows, changed, *, judge="dual", order=(0, 1, 2, 3), controller=DualController, **flags):
    """The subscriber sees just 400 unique answers, each read once through this gate."""
    if judge not in ("dual", "v2", "scoped") or sorted(order) != list(range(4)):
        raise ValueError("Invalid judge or wave order")
    if set(rows) != {c.key for i in range(14) for c in tasks(i)}:
        raise ValueError("Only teaching and development inputs are admissible")
    if any(k not in rows or k.startswith("seed/") or arm not in ARMS for k, arm in changed):
        raise ValueError("Only development marks may change")
    agent = controller(bank_for(rows), **flags)
    accessed = set()

    def read(key, arm):
        if (key, arm) in accessed or not key.startswith(("choose/", "audit/")):
            raise ValueError("Invalid exposure")
        accessed.add((key, arm))
        before = rows[key][arm]
        after = changed.get((key, arm), before)
        if judge == "v2":
            after = before
        if judge == "scoped":
            before = after
        return Evidence(classify(before, "neutral"), classify(after, "neutral"))

    for wave in order:
        agent.update(*round_inputs(wave), read)
    if len(accessed) != 400:
        raise ValueError("Feedback budget changed")
    return agent.freeze(), agent.history, accessed
