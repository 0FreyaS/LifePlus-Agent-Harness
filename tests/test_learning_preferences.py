from copy import deepcopy

from car_agent.learning.policy import Policy
from evaluations.learning_preferences import AlwaysVisible, play, run, stream


def test_observer_models_see_the_same_unmodified_cards_but_never_the_unexposed_labels():
    original = stream(42, "remix", 0)
    before = deepcopy(original)
    always = AlwaysVisible()
    exposed = play(original, "remix", 1, always)
    assert original == before
    assert exposed["visible"] == exposed["followed"] == exposed["conflicting"] == 24
    assert not exposed["predicted"] and exposed["time_to_retire"] is None
    for row in always.archive[-24:]:
        assert row.picked == row.shown == row.signals["live"]
    checked = play(original, "remix", 1, Policy())
    assert checked["held"] and checked["time_to_retire"] is not None
    assert checked["silent"] >= 2 and checked["conflicting"] < exposed["conflicting"]
    assert checked["target"] and checked["retained_target"]


def test_paired_choice_simulator_keeps_the_unprompted_oracle_independent_of_compliance():
    results = run(seeds=8)
    assert results["model_calls"] == results["tool_calls"] == 0
    assert len(results["conditions"]) == 12
    baselines = {}
    for row in results["conditions"]:
        methods = row["methods"]
        key = row["condition"], row["noise"]
        assert baselines.setdefault(key, methods["first"]) == methods["first"]
        if key == ("stable", 0):
            assert methods["periodic_audit"]["predicted"] == 8 * 24
            assert not methods["periodic_audit"]["retired"]
        if row["condition"] == "stable":
            assert methods["periodic_audit"] == methods["relearn"]
        if key == ("switch", 0):
            assert methods["relearn"]["target"] == 8 and not methods["periodic_audit"]["target"]
        for stats in methods.values():
            assert stats["retired"] <= stats["held"] <= 8
            assert stats["confirmed"] <= stats["silent"]
            assert stats["followed"] <= stats["visible"]
