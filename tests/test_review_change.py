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


def test_hidden_variants_share_initial_observations_and_do_not_disclose_the_switch():
    from evaluations.review_transfer import DEFAULT, ENVIRONMENTS, hidden, load

    cohort = load(DEFAULT)
    variants = {k: hidden(cohort, k, 317) for k in ENVIRONMENTS}
    reference, change, first, second = variants["steady"]
    assert 3 <= change <= 9 and first != second
    for mode, (stream, at, a, b) in variants.items():
        assert (at, a, b) == (change, first, second)
        for time, wave in enumerate(stream):
            if time < change and mode in ("switch", "abrupt"):
                assert stream[wave] == reference[wave]
            for item, original in zip(stream[wave], reference[wave], strict=True):
                assert item[0] == original[0]
                assert (item[2] == "unknown") == (original[2] == "unknown")


def test_frozen_transfer_summaries_match_every_seed_and_replay_one_per_regime():
    import json
    from evaluations.review_transfer import DEFAULT, ENVIRONMENTS, METHODS, SEEDS, load, run_one

    cohort = load(DEFAULT)
    data = json.loads((DEFAULT.parent/"38-change-transfer.json").read_text())
    for mode in ENVIRONMENTS:
        section = data["environments"][mode]
        rows = [dict(zip(data["columns"], row, strict=True)) for row in section["by_seed"]]
        assert [r["seed"] for r in rows] == list(SEEDS)
        for name in METHODS:
            tally = section["scores"][name]
            assert tally["found"] == sum(r[name] for r in rows)
            assert tally["found"] + tally["missed"] == sum(r["issues"] for r in rows)
            assert tally["gained"] - tally["lost"] == sum(r["mixture"] - r[name] for r in rows)
            assert tally.get("wins", 0) == sum(r["mixture"] > r[name] for r in rows)
            assert tally.get("ties", 0) == sum(r["mixture"] == r[name] for r in rows)
            assert tally.get("losses", 0) == sum(r["mixture"] < r[name] for r in rows)
        checked = run_one(cohort, mode, SEEDS[0])
        assert all(checked["scores"][name]["found"] == rows[0][name] for name in METHODS)
