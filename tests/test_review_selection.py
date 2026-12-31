from random import Random

import pytest

from car_agent.learning.review import Features, METHODS, Reviewer


def batch():
    return tuple(Features("A", str(i % 3), "save", "whole", i % 2, i % 5 == 0, False, True) for i in range(20))


def test_common_sentinels_and_fixed_budget_with_no_label_leak():
    observers = [Reviewer(m) for m in METHODS]
    for n in range(4):
        samples = set()
        for observer in observers:
            blocked = [i == 19 for i in range(20)] if observer.method == "preflight" else None
            picked = observer.choose(batch(), Random(n), blocked=blocked)
            assert len(set(picked)) == 8
            samples.add(picked[:2])
            if blocked:
                assert 19 in picked
            with pytest.raises(ValueError):
                observer.choose(batch(), Random(n), blocked=blocked)
            with pytest.raises(ValueError):
                observer.observe(dict.fromkeys(range(20), True))
            observer.observe({i: i % 2 == 0 for i in picked})
            with pytest.raises(ValueError):
                observer.observe(dict.fromkeys(picked, True))
        assert len(samples) == 1
    assert len(set(observers[-1].weights())) > 1
    assert len(set(observers[-2].weights())) == 1


def test_only_independent_probes_update_weights_and_unknowns_do_not_train():
    first, other = Reviewer("adaptive"), Reviewer("adaptive")
    before = first.predict(batch()[0])
    for i in range(3):
        for agent, value in ((first, False), (other, True)):
            chosen = agent.choose(batch(), Random(i))
            agent.observe({k: None if k in chosen[:2] else value for k in chosen})
    assert first.weights() == other.weights()
    assert first.predict(batch()[0]) != other.predict(batch()[0])
    cold = Reviewer("adaptive")
    with pytest.raises(ValueError):
        cold.choose(batch(), Random(0), blocked=[True]*20)
    chosen = cold.choose(batch(), Random(0))
    cold.observe(dict.fromkeys(chosen))
    assert cold.predict(batch()[0]) == before
    assert all(not table for table in cold.observations)


def test_frozen_clean_cohort_cannot_establish_a_ranking_improvement():
    import json
    from evaluations.review_budget import DEFAULT, experiment

    result = experiment()
    runs = result.pop("runs")
    assert result == json.loads((DEFAULT.parent / "35-review-budget.json").read_text())
    assert result["population"] == {"verified": 487}
    assert result["verified_local_operations"] == {"save": 281, "cancel": 206}
    assert len(runs) == 32
    for row in result["aggregate"].values():
        assert row["inspected"] == 96 * 32
        assert row["found"] == row["missed"] == 0
