from random import Random

import pytest

from car_agent.learning.review import Features
from car_agent.learning.review_change import ChangeReviewer

A = Features("one", "plain", "save", "list", 0, False, False, True)
B = Features("two", "plain", "save", "list", 0, False, False, True)


def forecast(agent, item):
    return sum(w*p for w,p in zip(agent.weights(), agent.predict(item), strict=True))


@pytest.mark.parametrize("hazard", [0., .25, 1.])
def test_exact_one_batch_predictive_probability_with_and_without_reset(hazard):
    agent = ChangeReviewer((hazard,), budget=2, sentinels=1)
    agent.choose((A, A), Random(3))
    assert forecast(agent, A) == .25
    agent.observe({0: True, 1: False})
    assert forecast(agent, A) == pytest.approx((1-hazard)*2/6 + hazard/4)
    assert sum(agent.weights()) == pytest.approx(1.)


def test_joint_likelihood_accounts_for_shared_context_and_random_only_ablation():
    for probes_only in (True, False):
        agent = ChangeReviewer((0.,), budget=2, sentinels=1, probes_only=probes_only)
        agent.choose((A, B), Random(1))
        agent.observe({0: True, 1: True})
        # Each expert sharing the same context assigns 1/4 * 2/5;
        # separate contexts assign 1/4 * 1/4. One sentinel cannot distinguish.
        expected = .25 if probes_only else .0625/(.0625 + 3*.1)
        assert agent.distribution()["prompt"] == pytest.approx(expected)


def test_no_unissued_updates_and_bounded_branch_count():
    agent = ChangeReviewer()
    for i in range(12):
        selected = agent.choose((A, B)*10, Random(i))
        with pytest.raises(ValueError):
            agent.observe({k: False for k in selected[:-1]})
        agent.observe(dict.fromkeys(selected))
        assert forecast(agent, B) == pytest.approx(.25)
        assert len(agent.branches) <= 4*(1+2*(i+2))
    with pytest.raises(ValueError):
        agent.choose((A, B)*10, Random(42))
