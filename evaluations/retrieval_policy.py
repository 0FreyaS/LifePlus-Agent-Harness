"""Allocate the same 100 development observations per round to contextual prompt exceptions."""
from car_agent.learning.retrieval import State, context, step

from .panel_policy import ARMS, Controller


class LocalController(Controller):
    def __init__(self, portfolio, *, initial, meta=True, coverage=True):
        super().__init__(portfolio, meta=meta)
        if initial not in ARMS:
            raise ValueError("Unknown fallback")
        self.initial, self.coverage = initial, coverage
        self.contexts = {}

    def update(self, options, audit, read):
        chosen = self.choose(options)
        keys = [q.key for q in chosen+audit]
        if (len(set(keys)) != 40 or len(audit) != 20 or len(chosen) != 20
                or any(not q.key.startswith("choose/") for q in chosen)
                or any(not q.key.startswith("audit/") for q in audit)
                or any(set(keys).intersection(h["used"]) for h in self.history)):
            raise ValueError("Unknown curriculum or repeated questions")
        # The lookup key stays with the host. The learner sees opaque numbers
        # and the text-derived condition, not a topic or the question's label.
        labels = [context(q.text) for q in chosen + audit]
        updated, decisions = self.contexts.copy(), {}
        for name in sorted(set(labels)):
            train = [i for i in range(20) if labels[i] == name]
            checks = [i for i in range(20, 40) if labels[i] == name]
            updated[name], decisions[name] = step(
                self.contexts.get(name, State(self.initial)), self.initial, ARMS, len(self.history),
                train, checks, lambda i, a: read(keys[i], a), meta=self.meta, coverage=self.coverage)
        self.contexts = updated
        self.history.append(dict(used=sorted(keys), routes=decisions))

    def freeze(self):
        if len(self.history) != 4:
            raise ValueError("Incomplete curriculum")
        return {k: state.current for k, state in self.contexts.items() if state.current != self.initial}
