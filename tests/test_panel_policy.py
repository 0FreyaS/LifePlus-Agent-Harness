import json
from itertools import chain

import pytest

from evaluations.panel_cases import tasks
from evaluations.panel_policy import ARMS, Controller, Portfolio, round_inputs


def bank():
    items = list(chain(tasks(0), tasks(1)))
    return Portfolio.from_seed(items, {q.key: "P" if i%3 else "B" for i,q in enumerate(items)})


def test_no_test_answer_or_cross_label_leak_and_exact_feedback_budget():
    memory = bank()
    for i in (3, 8, 11, 14, 19):
        for q in tasks(i):
            bodies = [memory.messages(a, q.request) for a in ARMS]
            assert len({json.dumps(m) for m in bodies}) == 5
            for body in bodies:
                assert body[-1] == {"role": "user", "content": q.request}
                assert all(m["content"] != q.request for m in body[:-1])
                assert q.gold.model_dump_json(exclude_defaults=True) not in str(body)
            x, y = memory.retrieve("joint", q.request)
            assert x.pair != y.pair and x.failed and y.key in memory.successes
    for opts in ({}, {"meta": False}, {"active": False}, {"review": False}):
        agent = Controller(memory, **opts)
        with pytest.raises(ValueError):
            agent.freeze()
        accessed = set()
        def read(key, arm):
            assert (key, arm) not in accessed and key.startswith(("choose/", "audit/"))
            accessed.add((key, arm))
            return "P"
        for i in range(4):
            agent.update(*round_inputs(i), read)
            assert len(accessed) == 100 * (i + 1)
        assert set(agent.freeze().values()) == {"base"}
        with pytest.raises(ValueError):
            agent.update(*round_inputs(0), read)


def test_joint_decisions_veto_regression_and_wrong_keys_are_atomic():
    memory = bank()
    agent = Controller(memory)
    opts, audit = round_inputs(0)
    def respond(key, arm):
        if key.startswith("audit/"):
            return "P" if arm == "base" else "B"
        return "P" if arm == "check" else "B"
    agent.update(opts, audit, respond)
    assert all(d["rollback"] and d["selected"] == "base" for d in agent.history[0]["routes"].values())
    before = json.dumps(agent.history)
    with pytest.raises(ValueError):
        agent.update(opts, audit, respond)
    with pytest.raises(ValueError):
        agent.update(*round_inputs(1), lambda *_: "?")
    assert json.dumps(agent.history) == before and set(agent.version.values()) == {"base"}
