"""A finite, model-local prompt portfolio. No provider text is ever a demonstration."""
from dataclasses import dataclass

from .memory_policy import Example, similarity, system

ARMS = ("base", "check", "pair", "joint", "both")
GROUPS = ("lists", "routes", "save", "other")
REVIEW = ("\n输出前请在内部逐项复核：分清来源与保存目的地、整体与单项、名称与坐标、"
          "清单序号与数组下标、等待成功与独立执行。后续 query 写清对象、范围、方向和条件。"
          "逐一核对文字与依赖及绑定一致。不要输出检查过程。")


def route(text):
    """Only observable words, never the topic, gold, or the paired request."""
    if "提醒" in text and "行程" in text:
        return "lists"
    if "站" in text:
        return "routes"
    if "行程" in text:
        return "save"
    return "other"


@dataclass(frozen=True)
class Portfolio:
    bank: tuple[Example, ...]

    @classmethod
    def from_seed(cls, tasks, outcomes):
        tasks = tuple(tasks)
        if len(tasks) != 40 or {t.key for t in tasks} != set(outcomes):
            raise ValueError("Incomplete or extra teaching feedback")
        bank = []
        for task in tasks:
            if not task.key.startswith("seed/"):
                raise ValueError("Not a teaching request")
            if outcomes[task.key] in ("?", "-"):
                raise ValueError("Missing seed response")
            answer = task.gold.model_dump_json(exclude_defaults=True)
            if task.grade(answer) != "pass":
                raise ValueError("Demonstration does not pass the host grader")
            # Unknown is neither a confirmed failure nor a confirmed success.
            bank.append(Example(task.key, task.request, answer, outcomes[task.key] not in ("P", "U")))
        successful = frozenset(k for k, v in outcomes.items() if v == "P")
        return cls(tuple(bank), successful)

    successes: frozenset[str] = frozenset()

    def retrieve(self, arm, request):
        if arm not in ARMS:
            raise ValueError("No such prompt")
        if arm in ("base", "check"):
            return ()
        rows = sorted(self.bank, key=lambda e: (-similarity(request, e.request), e.key))
        if arm == "joint":
            failure = next((e for e in rows if e.failed), rows[0])
            options = [e for e in rows if e.pair != failure.pair]
            success = next((e for e in options if e.key in self.successes), options[0])
            return failure, success
        return rows[0], next(e for e in rows[1:] if e.pair == rows[0].pair)

    def messages(self, arm, request):
        header = system() + (REVIEW if arm in ("check", "both") else "")
        messages = [dict(role="system", content=header)]
        for example in self.retrieve(arm, request):
            messages += [dict(role="user", content=example.request), dict(role="assistant", content=example.answer)]
        return messages + [dict(role="user", content=request)]

    def uncertainty(self, requests):
        def highest(q, subset):
            return max((similarity(q, row.request) for row in subset), default=0.)
        failures = [e for e in self.bank if e.failed]
        successes = [e for e in self.bank if e.key in self.successes]
        return sum(highest(q, failures) - highest(q, successes) for q in requests)


@dataclass(frozen=True)
class Question:
    key: str
    text: str


def gains(before, after):
    if set(before) != set(after) or not before:
        raise ValueError("Unmatched feedback")
    if any(v in ("?", "-") for v in (*before.values(), *after.values())):
        raise ValueError("Missing response")
    return (sum(before[k] != "P" and after[k] == "P" for k in before),
            sum(before[k] == "P" and after[k] != "P" for k in before))


class Controller:
    """Independent, bounded proposals. Only the scoring host can read the panel."""
    def __init__(self, portfolio, *, meta=True, active=True, review=True):
        self.portfolio = portfolio
        self.meta, self.active, self.review = meta, active, review
        self.version = dict.fromkeys(GROUPS, "base")
        self.priority = {k: dict.fromkeys(ARMS, 0) for k in GROUPS}
        self.protected = {k: [] for k in GROUPS}
        self.history = []

    def choose(self, options):
        index = len(self.history)
        if index >= 4 or len(options) != 10:
            raise ValueError("Unexpected round or altered pool")
        chosen = []
        for i, pair in enumerate(options):
            if len(pair) != 2 or any(len(qs) != 2 for qs in pair):
                raise ValueError("Expected two pairs")
            default = (index+i) % 2
            selected = default
            if self.active:
                utility = [self.portfolio.uncertainty([q.text for q in qs]) for qs in pair]
                if utility[1-default] > utility[default]:
                    selected = 1-default
            chosen.extend(pair[selected])
        return chosen

    def update(self, options, audit, read):
        chosen = self.choose(options)
        index = len(self.history)
        keys = {q.key for q in chosen + audit}
        if (len(keys) != 40 or any(not q.key.startswith("choose/") for q in chosen)
                or any(not q.key.startswith("audit/") for q in audit)
                or any(keys.intersection(r["used"]) for r in self.history)):
            raise ValueError("Overlapping feedback or leaked test inputs")
        # Compute a full transition before changing any policy.
        changes = {}
        for group in GROUPS:
            current = self.version[group]
            scores = self.priority[group].copy()
            order = sorted((a for a in ARMS if a != current),
                           key=lambda a: (-scores[a] if self.meta else 0,
                                          (ARMS.index(a) - index - 1) % len(ARMS)))[:2]
            valid = [q.key for q in chosen if route(q.text) == group]
            review = [q.key for q in audit if route(q.text) == group]
            if not valid or not review:
                raise ValueError("Empty route")
            panel = {a: {k: read(k, a) for k in valid} for a in (current, *order)}
            trials = {}
            eligible = []
            for arm in order:
                win, loss = gains(panel[current], panel[arm])
                # Only previous jointly observed evidence can veto a change.
                forgotten = sum(row.get(current) == "P" and arm in row and row[arm] != "P"
                                for row in self.protected[group])
                trials[arm] = dict(gained=win, lost=loss, forgotten=forgotten)
                scores[arm] += win - 3*loss
                if win and not loss and not forgotten:
                    eligible.append(arm)
            def net(a):
                return trials[a]["gained"] - 3 * trials[a]["lost"]
            best = max(eligible or order, key=net)
            a, b = ({k: read(k, arm) for k in review} for arm in (current, best))
            added, dropped = gains(a, b)
            if self.review:
                scores[best] += added - 3*dropped
            rollback = bool(eligible and self.review and dropped)
            after = best if eligible and not rollback else current
            observed = [{arm: marks[k] for arm, marks in panel.items()} for k in valid]
            if self.review:
                observed.extend({current: a[k], best: b[k]} for k in review)
            changes[group] = (dict(parent=current, order=order, proposals=trials, tentative=best,
                                   eligible=bool(eligible), audit_gained=added, audit_lost=dropped,
                                   rollback=rollback, selected=after, credit=scores), observed)
        log = {}
        for group, (decision, rows) in changes.items():
            log[group] = decision
            self.version[group] = decision["selected"]
            self.priority[group] = decision["credit"].copy()
            self.protected[group].extend(r for r in rows if r[decision["selected"]] == "P")
        self.history.append(dict(used=sorted(keys), routes=log))

    def freeze(self):
        if len(self.history) != 4:
            raise ValueError("Incomplete policy")
        return self.version.copy()


def round_inputs(index):
    from .panel_cases import tasks
    if not 0 <= index < 4:
        raise ValueError("Outside development split")

    def prompts(wave):
        return [Question(c.key, c.request) for c in tasks(wave)]

    start = 2 + 3 * index
    left, right = prompts(start), prompts(start + 1)
    return [(left[i:i+2], right[i:i+2]) for i in range(0, len(left), 2)], prompts(start + 2)


def develop(portfolio, grades):
    """Rebuild all routes using development rows only, before unsealing the test."""
    if any(k.startswith("test/") for k in grades):
        raise ValueError("Do not expose test labels to development")
    learned = {}
    for name, options in (("full", {}), ("fixed_order", {"meta": False}),
                          ("passive", {"active": False}), ("no_audit", {"review": False})):
        controller = Controller(portfolio, **options)
        for i in range(4):
            controller.update(*round_inputs(i), lambda k, a: grades[k][a])
        learned[name] = dict(policy=controller.freeze(), history=controller.history)
    trace = learned["full"]["history"][-1]["routes"]
    learned["first"] = dict(policy={g: trace[g]["order"][0] for g in GROUPS})
    learned["tentative"] = dict(policy={g: trace[g]["tentative"] for g in GROUPS})
    aggregate = {a: sum(r[a] == "P" for k, r in grades.items() if k.startswith("choose/")) for a in ARMS}
    learned["pooled"] = dict(policy=dict.fromkeys(GROUPS, max(aggregate, key=aggregate.get)))
    return learned
